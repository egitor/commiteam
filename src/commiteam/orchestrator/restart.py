"""Where `retry` and `answer` can start a task again, what they say about it, and what
the maintainer can do next with a task. No input and no output."""

import re
from collections.abc import Collection
from typing import Literal, NamedTuple

from commiteam.orchestrator.correction import correction_note, lost_note, lost_text
from commiteam.orchestrator.store import ACTIVE, FINISHED, ORDER, State, Task
from commiteam.runner.config import Workflow

Command = Literal["retry", "answer"]
# These steps judge the saved commit again, without a run of the engineer.
REVALIDATE: tuple[State, ...] = ("check", "review")
# Only the close of a PR writes this sentence, and it puts it first. The timeline is
# no proof: an upgraded queue does not say why the task waits.
CLOSED_PULL = re.compile(r"PR #[0-9]+ was closed without a merge\.")


class Facts(NamedTuple):
    """What the start of a check or a review depends on, outside the task."""

    passed: bool  # The current check command passed on the saved commit.
    open_conflict: bool
    reviewer: bool  # A reviewer is configured.
    # The command passed on the saved commit, also if the run does not count any more.
    passed_before: bool = False


def has_commit(task: Task) -> bool:
    return bool(task.branch and task.head_sha and task.base_sha)


def from_closed_pull(task: Task) -> bool:
    """The saved commit is left from a PR that was closed without a merge."""
    return (
        task.state == "needs_owner"
        and task.pull is None
        and has_commit(task)
        and CLOSED_PULL.match(task.note or "") is not None
    )


def earlier_steps(task: Task) -> tuple[State, ...]:
    """The steps up to where the task stopped, as far as the saved results allow."""
    if task.resume in ORDER:
        steps = ORDER[: ORDER.index(task.resume) + 1]
    elif not task.spec:
        return ("analyze",)
    elif not task.design:
        return ("analyze", "design")
    else:
        steps = ORDER
    if not has_commit(task):
        return steps[: ORDER.index("check")]
    return steps


def validation_steps(task: Task, facts: Facts) -> tuple[State, ...]:
    """The steps that can judge the saved commit of a task without a PR again."""
    if not has_commit(task) or task.pull is not None:
        return ()
    if from_closed_pull(task) or facts.open_conflict:
        return ()
    return REVALIDATE if facts.passed else ("check",)


def choices(task: Task, facts: Facts) -> tuple[State, ...]:
    """All steps that `retry --from` accepts."""
    earlier = set(earlier_steps(task)) - set(REVALIDATE)
    allowed = earlier | set(validation_steps(task, facts))
    return tuple(step for step in ORDER if step in allowed)


def chosen_start(task: Task, start: State | None) -> State | None:
    """The step that `--from` means. A plain command for a waiting plan must not
    approve it, so it goes back to the design."""
    if start is None and task.waits_approval:
        return "design"
    return start


def plan_refusal(task: Task, start: State | None, command: Command) -> str | None:
    """Why the command cannot pass a plan that waits for approval, or None."""
    if not task.waits_approval or start is None:
        return None
    if ORDER.index(start) <= ORDER.index("design"):
        return None
    return (
        f"the plan of task {task.id} waits for approval, so `{command}` cannot start "
        f"from {start}. `approve {task.id}` starts the engineer with this plan."
    )


def reads_answer(workflow: Workflow, step: State) -> bool:
    """Is there a model role at this step, so that somebody reads the answer?"""
    # The loop skips unconfigured planners and carries the maintainer's answer forward.
    design_role = workflow.architect or workflow.author
    roles = {
        "analyze": workflow.analyst or design_role,
        "design": design_role,
        "implement": workflow.author,
        "review": workflow.reviewer,
    }
    return roles.get(step) is not None


def refusal(task: Task, start: State, facts: Facts, command: Command) -> str | None:
    """Why the command cannot check or review the saved commit, or None if it can.

    The order matters: a message must not name a command that would be refused too.
    """
    if from_closed_pull(task):
        return (
            "the PR of this task was closed without a merge, so its commit cannot be "
            f"checked or reviewed again. Use `retry {task.id} --from analyze`: it "
            "starts again and does not keep the branch."
        )
    if facts.open_conflict:
        return (
            "the last merge of the base has a conflict without a decision, and the "
            f"engineer must decide about it first. Use `{command} {task.id}` without "
            "`--from`."
        )
    if command == "answer" and not facts.reviewer:
        step = start if start in validation_steps(task, facts) else "check"
        return (
            "no reviewer is configured, so no role would read the answer. "
            f"Use `retry {task.id} --from {step}`."
        )
    if start == "review" and not facts.passed:
        why = "this commit has no passed run of the current check command."
        if facts.passed_before:
            why = (
                "this commit has a passed run of the current check command, but it "
                "does not count any more, because the task was started again after it."
            )
        return f"{why} Use `{command} {task.id} --from check`."
    return None


def kept_text(task: Task, gone: Collection[str]) -> str:
    """The earlier results that the task keeps. gone: the fields that it loses."""
    kept = []
    if task.spec and "spec" not in gone:
        kept.append("the specification")
    if task.design and "design" not in gone:
        kept.append("the design")
    if task.branch and task.head_sha and "branch" not in gone:
        kept.append(f"the branch {task.branch} at {task.head_sha[:12]}")
    if len(kept) > 1:
        kept[-2:] = [" and ".join(kept[-2:])]
    return ", ".join(kept) or "no earlier results"


def attempts_text(last_attempt: bool) -> str:
    """What the maintainer reads about the failed attempts after a new start."""
    if not last_attempt:
        return "Failed attempts start from zero."
    return (
        "Only one attempt is left, the others count as used. So a failed check or a "
        "refusal of the reviewer brings the task back to you, as long as "
        "`max_attempts` is not raised."
    )


def restart_text(
    task: Task,
    step: State,
    workflow: Workflow,
    changed: Collection[str],
    *,
    explicit: bool,
    correct: bool,
    last_attempt: bool,
) -> str:
    """What `retry` and `answer` print after a restart. task: before the restart.
    changed: the fields that the restart has set."""
    lost = lost_text(task, step, workflow)
    gone = set(changed) | ({lost.field} if lost else set())
    action = "starts again" if explicit else "goes on"
    says = [
        f"Task {task.id} {action} from the step {step}.",
        f"It keeps {kept_text(task, gone)}.",
    ]
    if correct:
        says.append(correction_note(task, step))
    if lost and lost.field not in changed:
        says.append(lost_note(lost))
    says.append(attempts_text(last_attempt))
    return " ".join(says)


def next_step(task: Task) -> str:
    if task.state in FINISHED:
        return "The task is finished. Add a new task with `add`."
    if task.waits_for is not None:
        return (
            f"The task waits for task {task.waits_for} and has not started. It can "
            f"start when task {task.waits_for} is merged into the base branch. To drop "
            "this order, cancel it and add it again without --after."
        )
    if task.state in ACTIVE:
        return "The task is in work. See `status` for its state."
    if task.pull is not None:
        if not has_commit(task):
            return f"Merge or close PR #{task.pull} on GitHub, then see `status`."
        if task.state == "waits_merge":
            return (
                f"Merge or close PR #{task.pull} on GitHub, or send it back with "
                f"`send-back {task.id}` and the feedback on stdin."
            )
        again = ""
        if can_review_again(task):
            again = f"Continue from the review with `retry {task.id}`. Or: "
        return (
            f"{again}Revise PR #{task.pull} with `send-back {task.id}` and the "
            "feedback on stdin, or close the PR on GitHub to start from zero."
        )
    if task.waits_approval:
        return (
            f"Its plan waits for approval: approve it with `approve {task.id}`, or "
            f"send a comment to the architect with `answer {task.id}` and the comment "
            f"on stdin. `show {task.id}` lists all commands."
        )
    if task.state == "needs_owner":
        return (
            f"Continue it with `retry {task.id}`, or with `answer {task.id}` "
            "and the answer on stdin. Add `--from STEP` to start from another "
            "step, see `retry --help`."
        )
    return "See `status` for the queue state."


def can_review_again(task: Task) -> bool:
    """The task stopped at the review of a new commit for its open PR."""
    return (
        task.pull is not None
        and (task.state, task.resume) == ("needs_owner", "review")
        and has_commit(task)
        and all((task.pull_branch, task.pull_head))
    )
