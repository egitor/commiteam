"""The commands of the maintainer.

commiteam --config FILE COMMAND

python -m commiteam.orchestrator does the same.
"""

import argparse
import contextlib
import logging
import re
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from commiteam.orchestrator import conflicts, limit_pause
from commiteam.orchestrator.approval import (
    approval_changes,
    approval_refusal,
    approval_text,
)
from commiteam.orchestrator.configuration import (
    ConfigError,
    RolesError,
    load_roles,
    read_config,
)
from commiteam.orchestrator.correction import can_correct, comment_mark
from commiteam.orchestrator.digest import (
    SENT_BACK,
    Present,
    WaitText,
    base_move_text,
    merged_timelines,
    week_digest,
    week_start,
)
from commiteam.orchestrator.evidence import (
    configuration_warnings,
    passed_check,
    work_warnings,
)
from commiteam.orchestrator.git_host import GitHost
from commiteam.orchestrator.github import GitHub
from commiteam.orchestrator.gitlab import GitLab
from commiteam.orchestrator.issue import (
    arguments_refusal,
    comments_note,
    host_refusal,
    issue_refusal,
)
from commiteam.orchestrator.limits import limit_lines
from commiteam.orchestrator.machine import (
    AnotherLoop,
    Orchestrator,
    present_role,
    without_ended_pause,
)
from commiteam.orchestrator.notify import Channel, tell
from commiteam.orchestrator.notify_command import NotifyCommand
from commiteam.orchestrator.reserve import (
    Hold,
    hold_text,
    may_hold,
    task_hold,
    to_tell,
)
from commiteam.orchestrator.restart import (
    REVALIDATE,
    Command,
    Facts,
    can_review_again,
    choices,
    chosen_start,
    earlier_steps,
    has_commit,
    next_step,
    plan_refusal,
    reads_answer,
    refusal,
    restart_text,
)
from commiteam.orchestrator.revision import command_refusal
from commiteam.orchestrator.secret_store import SecretSource
from commiteam.orchestrator.show import (
    MAY_CHANGE_PROTECTED,
    _value,
    queue_mark,
    task_text,
)
from commiteam.orchestrator.stats import chosen_period, stats_text
from commiteam.orchestrator.store import (
    FINISHED,
    ORDER,
    WAITS_OWNER,
    Event,
    OwnerFeedback,
    QueueError,
    SqliteStore,
    State,
    Store,
    Task,
    UpgradeBlocked,
    check_issue_number,
    read_saved_task,
    utc_now,
    whose_turn,
)
from commiteam.orchestrator.task_time import merged_tasks, time_section
from commiteam.orchestrator.text import _one_line, paused_until
from commiteam.orchestrator.token_command import TokenCommand
from commiteam.runner.artifact import Artifact
from commiteam.runner.config import Config, Workflow, load_config
from commiteam.runner.process import RunError
from commiteam.runner.roles import Role

RESULTS: dict[State, dict[str, Any]] = {
    "analyze": {"spec": None},
    "design": {"design": None},
    "implement": {
        "branch": None,
        "head_sha": None,
        "base_sha": None,
        "base_moves": (),
        "platform_commits": (),
    },
}


class UserError(Exception):
    """The command cannot be done. The message is for the maintainer."""


# A handler does one command. It returns a loop that main must still run, or None.
Handler = Callable[[argparse.Namespace, Config, Store], Orchestrator | None]

_FROM_END = (
    "check and review keep the saved commit, do not run the engineer and leave one "
    "attempt. publish keeps the commit. By default, continue from the step where the "
    "task stopped. While a plan waits for approval, the default is design, and the "
    "later steps need approve"
)
RETRY_FROM = (
    "start again from this step. analyze, design and implement drop the results of "
    f"this step and of later steps. {_FROM_END}"
)
ANSWER_FROM = (
    "start again from this step. analyze and design give the role its saved "
    "specification or design together with your answer, and the corrected text "
    "replaces it. Without a saved text the role starts from zero. analyze also drops "
    "the design. Both drop the results of later steps. implement drops the results of "
    f"this step and of later steps. {_FROM_END}"
)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # The log goes to stderr. The answers of the commands go to stdout.
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%d.%m %H:%M:%S",
    )
    try:
        config = read_config(args.config)
    except ConfigError as error:
        return _failed(error)
    # An error of another command needs no message: the maintainer has just run it.
    channel = _channel(config) if args.command == "run" else None
    try:
        loop = _execute(args, config)
    except (
        UserError,
        RunError,
        QueueError,
        ValueError,
        OSError,
        yaml.YAMLError,
    ) as error:
        code = _failed(error)
        _tell_loop_error(channel, error)
        return code
    except Exception as error:
        _tell_loop_error(channel, error)
        raise
    if loop is not None:
        return _work(loop)
    return 0


def _execute(args: argparse.Namespace, config: Config) -> Orchestrator | None:
    """Do the command. Return a loop that main must still run, or None."""
    state_dir = Path(config.state_dir).expanduser()
    if args.command == "show":
        # Before the folder and the store: both can create or change something.
        _show(args, config, state_dir)
        return None
    state_dir.mkdir(parents=True, exist_ok=True)
    store = SqliteStore(state_dir / "queue.db")
    handler: Handler = args.handler
    return handler(args, config, store)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="commiteam")
    parser.add_argument("--config", type=Path, required=True, help="config.yaml")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser(
        "add",
        help="add a task with a title and a text from stdin, or from an issue",
    )
    add.add_argument("title", nargs="?", help="its text comes from stdin")
    add.add_argument(
        "--issue",
        type=_issue,
        # As for --after: a second value must be refused.
        action="append",
        metavar="NUMBER",
        help="take the title and the text from this issue, not from a title "
        "and stdin, and close it as with --closes",
    )
    add.add_argument(
        "--closes",
        type=_issue,
        metavar="ISSUE",
        help="close this issue when the PR merges into the default branch",
    )
    add.add_argument(
        "--allow-protected",
        action="store_true",
        help="let this task change the protected files of the configuration, "
        "you merge the PR yourself if one of them changes",
    )
    add.add_argument(
        "--after",
        type=int,
        # A second value must not replace the first one in silence.
        action="append",
        metavar="ID",
        help="start this task only after the task ID is merged, one task only",
    )
    add.set_defaults(handler=_add_task)
    run = commands.add_parser("run", help="work on the queue until Ctrl-C")
    run.set_defaults(handler=_start_loop)
    status = commands.add_parser(
        "status", help="show the unfinished tasks and the used subscription"
    )
    status.set_defaults(handler=_show_status)
    show = commands.add_parser("show", help="show everything about one task")
    show.add_argument("id", type=int)
    show.add_argument(
        "--full",
        action="store_true",
        help="print the specification and the design too",
    )
    timeline = commands.add_parser(
        "timeline", help="show the recorded history of a task, times in UTC"
    )
    timeline.add_argument("id", type=int)
    timeline.set_defaults(handler=_show_timeline)
    digest = commands.add_parser("digest", help="show the digest of this week so far")
    digest.set_defaults(handler=_show_digest)
    stats = commands.add_parser(
        "stats",
        help="compare the models in each role and show where the time of tasks went",
        description="How the models did in each role and how much memory and CPU "
        "their runs used, from the saved runs of this project, and where the time of "
        "its merged tasks went. Without dates, all "
        "saved runs and merged tasks count. Give both --from and --until, "
        "or none. A run counts if it started from local midnight of --from up to, "
        "but not including, local midnight of --until. A task counts for its time "
        "if it was merged in this period, however early its runs started. Example: "
        "--from 2026-10-01 --until 2026-12-01 is October and November.",
    )
    stats.add_argument(
        "--from",
        dest="first",
        type=_date,
        metavar="YYYY-MM-DD",
        help="the first date of the period, included",
    )
    stats.add_argument(
        "--until",
        type=_date,
        metavar="YYYY-MM-DD",
        help="the date after the period, not included",
    )
    stats.set_defaults(handler=_show_stats)
    cancel = commands.add_parser("cancel", help="stop an unfinished task")
    cancel.add_argument("id", type=int)
    cancel.set_defaults(handler=_cancel_task)
    retry = commands.add_parser(
        "retry", help="continue a task that needs the maintainer"
    )
    answer = commands.add_parser(
        "answer",
        help="continue a task that needs the maintainer with an answer from stdin",
    )
    for command, start_help in ((retry, RETRY_FROM), (answer, ANSWER_FROM)):
        command.add_argument("id", type=int)
        command.add_argument("--from", dest="start", choices=ORDER, help=start_help)
    retry.set_defaults(handler=_retry_task)
    answer.set_defaults(handler=_answer_task)
    approve = commands.add_parser(
        "approve",
        help="approve the plan of a task that waits for it",
        description="Approve the plan that waits. The engineer starts with it. The "
        "command takes no text: use answer to send a comment.",
    )
    approve.add_argument("id", type=int)
    approve.set_defaults(handler=_approve_plan)
    send_back = commands.add_parser(
        "send-back",
        help="send a task with an open PR that waits for a merge or for the maintainer "
        "back to the engineer, the feedback comes from stdin",
    )
    send_back.add_argument("id", type=int)
    send_back.set_defaults(handler=_send_task_back)
    return parser


def _date(value: str) -> date:
    # fromisoformat() alone also takes other forms, for example 20261001.
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        with contextlib.suppress(ValueError):
            return date.fromisoformat(value)
    raise argparse.ArgumentTypeError(f"not a date YYYY-MM-DD: {value!r}")


def _issue(value: str) -> int:
    if not re.fullmatch(r"[0-9]+", value):
        raise argparse.ArgumentTypeError(f"not an issue number: {value!r}")
    return int(value)


def _add_task(args: argparse.Namespace, config: Config, store: Store) -> None:
    after: list[int] = args.after or []
    if len(after) > 1:
        raise UserError("a task can come after only one task. Give --after once.")
    earlier = after[0] if after else None
    issues: list[int] = args.issue or []
    if reason := arguments_refusal(args.title, issues, args.closes):
        raise UserError(reason)
    if issues:
        _add_issue(config, store, issues[0], args.allow_protected, earlier)
        return
    id = store.add(
        args.title,
        sys.stdin.read(),
        args.closes,
        allow_protected=args.allow_protected,
        after=earlier,
    )
    print(id)


def _add_issue(
    config: Config,
    store: Store,
    number: int,
    allow_protected: bool,
    after: int | None,
) -> None:
    # A number that no issue can have must not reach the git host.
    check_issue_number(number)
    if reason := host_refusal(gitlab=config.gitlab is not None):
        raise UserError(reason)
    issue = _git_host(config).issue(number)
    if reason := issue_refusal(number, issue):
        raise UserError(reason)
    id = store.add(
        issue.title,
        issue.text,
        number,
        allow_protected=allow_protected,
        after=after,
        refuse_same_issue=True,
    )
    print(id)
    if note := comments_note(number, issue.comments):
        print(note, file=sys.stderr)


def _secret_source(command: list[str]) -> SecretSource:
    return TokenCommand(command)


def _git_host(config: Config) -> GitHost:
    """The adapter for the host that the configuration names."""
    if gitlab := config.gitlab:
        token = _secret_source(gitlab.token_command).read()
        ca_file = None if gitlab.ca_file is None else Path(gitlab.ca_file).expanduser()
        return GitLab(gitlab.url, gitlab.project, token, ca_file)
    github = config.github
    assert github is not None  # Config has one of the two.
    return GitHub(github.repo, _secret_source(github.token_command).read())


def _channel(config: Config) -> Channel | None:
    command = config.notify_command
    return None if command is None else NotifyCommand(command)


def _start_loop(args: argparse.Namespace, config: Config, store: Store) -> Orchestrator:
    host = _git_host(config)
    return Orchestrator(args.config, store, host, _channel, loaded=config)


def _show_status(args: argparse.Namespace, config: Config, store: Store) -> None:
    _status(store, config, args.config)


def _show(args: argparse.Namespace, config: Config, state_dir: Path) -> None:
    try:
        saved = read_saved_task(state_dir / "queue.db", args.id)
    except KeyError:
        raise _no_task(args.id) from None
    now = utc_now()
    roles = args.config.parent / "roles"
    role = present_role(config, roles, saved.task.state)
    ended = limit_pause.ended(saved.task, saved.events, saved.runs, role, now)
    if ended:
        saved = saved._replace(task=limit_pause.released(saved.task, now))
    wait = None
    if saved.has_turn:
        wait = _reserve_wait(config, args.config, saved.task, saved.all_runs, now)
    unusable = _usable_roles(config, args.config) is None
    text = task_text(
        saved,
        config.workflow,
        state_dir,
        now,
        full=args.full,
        wait=wait,
        roles_unusable=unusable,
    )
    print(text)


def _show_timeline(args: argparse.Namespace, config: Config, store: Store) -> None:
    try:
        events = store.timeline(args.id)
    except KeyError:
        raise _no_task(args.id) from None
    print("\n".join(_timeline(store.get(args.id), events)))


def _show_digest(args: argparse.Namespace, config: Config, store: Store) -> None:
    roles = args.config.parent / "roles"

    def wait_text(task: Task) -> str | None:
        runs = [run.artifact for run in store.all_runs()]
        held = _reserve_wait(config, args.config, task, runs, store.now())
        return hold_text(held) if held else None

    def present(task: Task) -> Task:
        return without_ended_pause(store, config, roles, task)

    _digest(store, wait_text, present)


def _show_stats(args: argparse.Namespace, config: Config, store: Store) -> None:
    period = chosen_period(args.first, args.until)
    print(stats_text(store.all_runs(), period))
    merged = merged_tasks(merged_timelines(store.tasks(), store), period)
    print(time_section(merged, period), end="")


def _cancel_task(args: argparse.Namespace, config: Config, store: Store) -> None:
    _cancel(store, args.id)


def _retry_task(args: argparse.Namespace, config: Config, store: Store) -> None:
    _retry(args.config, store, config.workflow, args.id, args.start)


def _answer_task(args: argparse.Namespace, config: Config, store: Store) -> None:
    _answer(
        args.config,
        store,
        config.workflow,
        args.id,
        sys.stdin.read(),
        args.start,
    )


def _approve_plan(args: argparse.Namespace, config: Config, store: Store) -> None:
    _approve(store, args.id)


def _send_task_back(args: argparse.Namespace, config: Config, store: Store) -> None:
    feedback = sys.stdin.read()
    _send_back(args.config, store, args.id, feedback)


def _work(loop: Orchestrator) -> int:
    # Any other error here is a bug, so its traceback must stay visible.
    try:
        loop.work()
    except (RunError, QueueError) as error:
        code = _failed(error)
        # loop.config is the last configuration that was read well.
        _tell_loop_error(_channel(loop.config), error)
        return code
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("loop stopped")
    except Exception as error:
        _tell_loop_error(_channel(loop.config), error)
        raise
    return 0


def _tell_loop_error(channel: Channel | None, error: Exception) -> None:
    """Tell the maintainer that this error ends the loop."""
    # A refused second `run`: the loop of the maintainer did not end.
    if isinstance(error, AnotherLoop | UpgradeBlocked):
        return
    # The error can be on the screen already, so Ctrl-C is likely now. The error
    # and its exit code must stay.
    with contextlib.suppress(KeyboardInterrupt):
        tell(channel, "loop_error")


def _failed(error: Exception) -> int:
    # A message can have words from a sandbox, so it gets no control characters.
    print(f"Error: {_one_line(str(error))}", file=sys.stderr)
    return 1


def _status(store: Store, config: Config, config_file: Path) -> None:
    roles = config_file.parent / "roles"
    agents: set[str] = set()
    try:
        loaded = load_roles(config, config_file)
        warnings = configuration_warnings(loaded, config.workflow)
        agents = {role.agent for role in loaded.values()}
    except RolesError as error:
        warnings = [
            "the roles cannot be used, so no step that needs them starts: "
            f"{error.problem}"
        ]
    for warning in warnings:
        print(f"Configuration: {' '.join(warning.split())}")
    runs = [run.artifact for run in store.all_runs()]
    for line in limit_lines(agents, runs, store.now()):
        print(line)
    seen = (without_ended_pause(store, config, roles, task) for task in store.tasks())
    # After the second read of a paused task: it can be finished by then.
    tasks = [task for task in seen if task.state not in FINISHED]
    current = whose_turn(tasks)
    held = _reserve_wait(config, config_file, current, runs, store.now())
    tasks.sort(key=lambda task: task.state not in WAITS_OWNER)
    for task in tasks:
        work = work_warnings(store, task)
        wait = hold_text(held) if held and current and task.id == current.id else None
        line = _line(task, store.now(), wait)
        parts = [line, *(f"work of this task: {w}" for w in work)]
        print(" | ".join(parts))
    if not tasks:
        print("No unfinished tasks.")


def _reserve_wait(
    config: Config,
    config_file: Path,
    task: Task | None,
    runs: Sequence[Artifact],
    now: datetime,
) -> Hold | None:
    """What to say about the wait of the task whose turn it is. None also if the
    roles cannot be used: then nobody can claim a wait."""
    if task is None or not may_hold(task, config.workflow, config.reserve):
        return None
    roles = _usable_roles(config, config_file)
    if roles is None:
        return None
    found = task_hold(task, config.workflow, roles, config.reserve, runs, now)
    return to_tell(found, task.not_before)


def _usable_roles(config: Config, config_file: Path) -> dict[str, Role] | None:
    try:
        return load_roles(config, config_file)
    except RolesError:
        return None


def _line(task: Task, now: datetime, wait: str | None) -> str:
    attempts = f"failed attempts {task.attempt}"
    parts = [f"{task.id}", task.state, attempts, _value(task.title)]
    if task.issue is not None:
        parts.append(f"Issue #{task.issue}")
    if task.allow_protected:
        parts.append(MAY_CHANGE_PROTECTED)
    if task.pull is not None:
        parts.append(f"PR #{task.pull}")
    if task.owner_feedback is not None:
        parts.append(SENT_BACK)
    if mark := queue_mark(task):
        parts.append(mark)
    parts += _wait_parts(task, now, wait)
    if task.note:
        parts.append(task.note)
    if warning := task.merge_warning:
        parts.append(warning)
    if move := base_move_text(task):
        parts.append(move)
    return " | ".join(parts)


def _wait_parts(task: Task, now: datetime, wait: str | None) -> list[str]:
    """The pause of the task and its wait for the subscription."""
    parts = []
    if task.not_before and task.not_before > now:
        parts.append(paused_until(task.not_before))
    if wait:
        parts.append(wait)
    return parts


def _digest(
    store: Store,
    wait_text: WaitText = lambda _: None,
    present: Present = lambda task: task,
) -> None:
    now = store.now()
    start = week_start(now.astimezone().date())
    print(week_digest(store, start, now, wait_text, present), end="")


def _timeline(task: Task, events: list[Event]) -> list[str]:
    lines = [f"Task {task.id}: {_value(task.title)}"]
    for index, event in enumerate(events, start=1):
        after = events[index] if index < len(events) else None
        if after is None:
            duration = "-" if event.kind == "finished" else "open"
        elif event.at is None or after.at is None:
            duration = "unknown"
        else:
            seconds = round((after.at - event.at).total_seconds())
            duration = str(timedelta(seconds=seconds))
        parts = [_utc(event.at), event.kind, event.step, event.cause, duration]
        if event.retry_at is not None:
            parts.append(f"retry at {_utc(event.retry_at)}")
        if event.note:
            printable = "".join(
                char for char in event.note if char.isprintable() or char.isspace()
            )
            parts.append(" ".join(printable.split()))
        lines.append(" | ".join(parts))
    return lines


def _utc(at: datetime | None) -> str:
    return "unknown" if at is None else f"{at.astimezone(UTC):%Y-%m-%d %H:%M:%S}"


def _get(store: Store, id: int) -> Task:
    try:
        return store.get(id)
    except KeyError:
        raise _no_task(id) from None


def _no_task(id: int) -> UserError:
    return UserError(f"no task {id}. `status` shows the unfinished tasks.")


def _cancel(store: Store, id: int) -> None:
    while True:
        task = _get(store, id)
        if task.state in FINISHED:
            raise UserError(f"task {id} is already finished: {task.state}")
        # False means that the loop has just moved the task to another state.
        if store.update(task, cause="cancelled", state="cancelled"):
            break
    print(f"Task {id} is cancelled.")
    if task.pull is not None:
        print(f"PR #{task.pull} stays open.")
    if task.state == "publish":
        print(
            "If the loop has already sent the PR or the merge, "
            "it will write it to the task."
        )


def _approve(store: Store, id: int) -> None:
    task = _get(store, id)
    if reason := approval_refusal(task):
        raise UserError(reason)
    if not store.send_back(
        task,
        None,
        # A comment can have brought a new plan since the check above.
        only_unchanged=True,
        cause="approve",
        **approval_changes(),
    ):
        raise _changed(id)
    print(approval_text(task))


def _answer(
    config: Path,
    store: Store,
    workflow: Workflow,
    id: int,
    answer: str,
    start: State | None,
) -> None:
    answer = answer.strip()
    if not answer:
        raise UserError(f"the answer is empty. Give it on stdin of `answer {id}`.")
    task, _ = _settle(config, store, id)
    _require_waiting(task)
    start = chosen_start(task, start)
    step = _target(config, store, workflow, task, start, "answer")
    # For a check or a review from `--from`, _target has asked for a reviewer.
    if start not in REVALIDATE and not reads_answer(workflow, step):
        raise UserError(
            f"the step {step} has no model role to read the answer. Use `retry {id}`, "
            f"or use `answer {id} --from STEP` with a step that has a role."
        )
    _restart(
        store,
        workflow,
        task,
        step,
        explicit=start is not None,
        answer=answer,
        correct=start is not None and can_correct(task, step, workflow),
        **_attempts(workflow, start),
    )


def _settle(config: Path, store: Store, id: int) -> tuple[Task, bool]:
    """The maintainer could merge or close the PR, and the loop does not know it yet.

    Return the task that the command decides about, and True only if the host has just
    said that the PR is open.
    """
    task = _get(store, id)
    if task.pull is None or task.state != "needs_owner":
        return task, False
    if _orchestrator(config, store).open_pull.settle(task) is not None:
        return task, True
    # The PR can have ended, so read what was saved. If the host could not be read, the
    # task still has its PR, and then both commands refuse it.
    return _get(store, id), False


def _orchestrator(config: Path, store: Store) -> Orchestrator:
    loaded = load_config(config)
    return Orchestrator(config, store, _git_host(loaded), loaded=loaded)


def _send_back(config: Path, store: Store, id: int, feedback: str) -> None:
    feedback = feedback.strip()
    if not feedback:
        raise UserError(f"the feedback is empty. Give it on stdin of `send-back {id}`.")
    task = _get(store, id)
    if reason := command_refusal(task):
        raise UserError(reason)
    _orchestrator(config, store).send_back(task, feedback)
    print(
        f"Task {id} goes back to the engineer. "
        f"The new commits will go to PR #{task.pull}."
    )


def _require_waiting(task: Task, *, same_pull: bool = False) -> None:
    if task.state != "needs_owner":
        raise UserError(
            f"task {task.id} does not wait for a decision of the maintainer: "
            f"{task.state}. {next_step(task)}"
        )
    if task.pull is not None and not (same_pull and can_review_again(task)):
        raise UserError(
            f"task {task.id} has an open PR #{task.pull}. A new start would make a "
            f"second PR. {next_step(task)}"
        )


def _changed(id: int) -> UserError:
    return UserError(f"task {id} changed meanwhile. See `status`.")


def _facts(config: Path, store: Store, workflow: Workflow, task: Task) -> Facts:
    passed = passed_check(store, task, workflow.check_command) is not None
    passed_before = (
        passed_check(store, task, workflow.check_command, current_only=False)
        is not None
    )
    # Only a merge with conflicts needs git.
    conflicted = bool(task.base_moves and task.base_moves[-1].conflicts)
    open_conflict = (
        conflicted
        and conflicts.open_conflict(Path(load_config(config).repo).expanduser(), task)
        is not None
    )
    return Facts(passed, open_conflict, workflow.reviewer is not None, passed_before)


def _target(
    config: Path,
    store: Store,
    workflow: Workflow,
    task: Task,
    start: State | None,
    command: Command,
) -> State:
    if reason := plan_refusal(task, start, command):
        raise UserError(reason)
    earlier = earlier_steps(task)
    if start is None:
        if task.resume in earlier:
            return task.resume
    elif start not in REVALIDATE and start in earlier:
        return start
    facts = _facts(config, store, workflow, task)
    if start in REVALIDATE and has_commit(task):
        if reason := refusal(task, start, facts, command):
            raise UserError(reason)
        return start
    if task.resume not in ORDER:
        reason = "the task does not record where it stopped"
    elif start is None:
        reason = f"the saved step {task.resume} is missing results it needs"
    else:
        reason = f"cannot start from {start} when the task stopped at {task.resume}"
    steps = choices(task, facts)
    commands = ", ".join(f"`retry {task.id} --from {step}`" for step in steps)
    raise UserError(
        f"{reason}. Choose {commands}. `--from analyze` starts from the beginning."
    )


def _retry(
    config: Path,
    store: Store,
    workflow: Workflow,
    id: int,
    start: State | None = None,
) -> None:
    task, pull_is_open = _settle(config, store, id)
    # Only the plain command goes on with an open PR: it drops no saved result.
    _require_waiting(task, same_pull=start is None)
    if task.pull is not None and not pull_is_open:
        # If the PR is closed, the loop would cancel the queued task.
        raise UserError(
            f"cannot confirm that PR #{task.pull} is open, so task {id} is unchanged. "
            f"Restore access to the git host and run `retry {id}` again."
        )
    start = chosen_start(task, start)
    step = _target(config, store, workflow, task, start, "retry")
    _restart(
        store,
        workflow,
        task,
        step,
        explicit=start is not None,
        **_attempts(workflow, start),
    )


def _attempts(workflow: Workflow, start: State | None) -> dict[str, Any]:
    """A check or a review that the maintainer asks for gets one attempt, so that the
    rule for the last attempt brings a failure back to the maintainer."""
    if start not in REVALIDATE:
        return {}
    return {"attempt": workflow.max_attempts - 1, "last_attempt": True}


def _restart(
    store: Store,
    workflow: Workflow,
    task: Task,
    step: State,
    *,
    explicit: bool,
    answer: str | None = None,
    correct: bool = False,
    attempt: int = 0,
    last_attempt: bool = False,
) -> None:
    changes: dict[str, Any] = {
        "state": step,
        "attempt": attempt,
        "note": None,
        "not_before": None,
        "resume": None,
        "plan_ready": False,
    }
    if task.pull is None:
        changes |= {
            "owner_feedback": None,
            "pull_branch": None,
            "pull_head": None,
            "manual_merge": False,
        }
    # A correction needs the earlier text, so it keeps the result of its own step.
    keeps_own = correct or not explicit
    dropped = ORDER[ORDER.index(step) + (1 if keeps_own else 0) :]
    for later in dropped:
        changes.update(RESULTS.get(later, {}))
    if explicit:
        changes["feedback"] = None
    entry = None
    if answer is not None:
        corrects = comment_mark(task, step) if explicit else None
        entry = OwnerFeedback(text=answer, note=task.note, corrects=corrects)
    if not store.send_back(
        task,
        add_feedback=entry,
        # A command or a run can have changed the task since it was checked.
        only_unchanged=True,
        cause="answer" if answer is not None else "retry",
        discard_steps=tuple(later for later in dropped if later in ("check", "review")),
        **changes,
    ):
        raise _changed(task.id)
    print(
        restart_text(
            task,
            step,
            workflow,
            changes,
            explicit=explicit,
            correct=correct,
            last_attempt=last_attempt,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
