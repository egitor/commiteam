"""run(role, task): the only way to start an agent."""

import fcntl
import logging
import re
import secrets
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from commiteam.runner.agents import (
    AGENTS,
    VARIABLES,
    Agent,
    Outcome,
    finished_outcome,
    read_result,
)
from commiteam.runner.artifact import Artifact
from commiteam.runner.changes import check_changes
from commiteam.runner.config import Config, load_config
from commiteam.runner.decisions import (
    Findings,
    RunResult,
    all_problems,
    broken,
    config_refusal,
    judge,
    reuse_note,
    without_branch,
)
from commiteam.runner.process import RunError, call
from commiteam.runner.roles import Role, load_role, overlaps
from commiteam.runner.sandbox import ExecFailed, Sandbox
from commiteam.runner.sbx import Sbx
from commiteam.runner.zones import zones_text

# The name of a sandbox is this and the task id.
PREFIX = "commiteam-"
# src/commiteam/runner/run.py is in the repository of the platform.
PLATFORM = Path(__file__).resolve().parents[3]
log = logging.getLogger(__name__)

# The task ids that run() makes: the time and four random digits.
TASK_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}")


@dataclass(frozen=True)
class _Order:
    """What a run has to do. It has only inputs, nothing changes on the way."""

    role_name: str
    role: Role
    config: Config
    root: Path
    prompt: str
    task: str
    base_ref: str
    allow_protected: bool


def run(
    role_name: str,
    task: str,
    *,
    config_file: Path,
    base_ref: str = "main",
    allow_protected: bool = False,
) -> Artifact:
    """Run one agent in a new sandbox and collect its result.

    config_file names the repository, the roles are next to it. base_ref is the branch
    the agent starts from. allow_protected is the permission of the maintainer for this
    task to change protected files.
    A wrong role or config and another active run raise an exception. After that point
    a run leaves an artifact, also if sbx or git fails. Only the status "ok" can have a
    branch. A task folder without artifact.json means that the host process died, was
    interrupted, had an unexpected error or could not write the file. The branch can
    exist already.
    """
    config = load_config(config_file)
    roles = config_file.parent / "roles"
    role = load_role(roles, role_name)
    prompt = ""
    if role.prompt:
        prompt = (roles / role.prompt).read_text().rstrip()
        prompt += f"\n\n{zones_text(config.zones, allow_protected)}"
    root = Path(config.repo).expanduser()
    state_dir = Path(config.state_dir).expanduser()
    # An agent sees a clean clone, never these folders: a wrong path in a role file
    # must not open them, neither for reading nor for writing.
    protected = (root, state_dir, config_file.parent, PLATFORM)
    refusal = config_refusal(
        role.agent,
        config.sandboxes,
        config_file.resolve().is_relative_to(root.resolve()),
        _overlapping(role, protected),
    )
    if refusal:
        raise ValueError(refusal)
    sandbox: Sandbox = Sbx(config.sandboxes[role.agent])
    order = _Order(
        role_name, role, config, root, prompt, task, base_ref, allow_protected
    )

    with _only_one_run(state_dir), tempfile.TemporaryDirectory() as tmp:
        started_at = datetime.now(UTC)
        clock = time.monotonic()
        task_id = f"{started_at:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        folder = state_dir / "tasks" / task_id
        folder.mkdir(parents=True)
        (folder / "task.md").write_text(task)
        llm = f", model {role.model}, effort {role.effort}" if role.model else ""
        log.info(
            "run %s: role %s, agent %s%s, branch %s",
            *(task_id, role_name, role.agent, llm, base_ref),
        )

        # The sandbox shows the agent every file of this folder, so it gets a clean
        # clone.
        repo = Path(tmp).resolve() / "repo"
        result = _work(order, sandbox, task_id, folder, repo)

        artifact = Artifact(
            task_id=task_id,
            role=role_name,
            base_ref=base_ref,
            status=result.status,
            branch=result.branch,
            commits=list(result.commits),
            changed_paths=list(result.changed_paths),
            summary=result.summary,
            started_at=started_at,
            duration_s=round(time.monotonic() - clock, 1),
            peak_memory_mb=result.peak_memory_mb,
            cpu_time_us=result.cpu_time_us,
            cpu_wait_us=result.cpu_wait_us,
            resets_at=result.resets_at,
            usage=result.usage,
            cleanup_error=result.cleanup_error,
            agent=role.agent,
            model=role.model,
            effort=role.effort,
            command=task if role.agent == "shell" else None,
            input_sha=result.input_sha,
            output_sha=result.commits[-1] if result.branch else None,
        )
        artifact.save(folder)
        log.log(
            logging.INFO if result.status == "ok" else logging.WARNING,
            "run %s finished: %s in %.0f s, branch %s, %d commits",
            *(task_id, result.status, artifact.duration_s),
            *(result.branch, len(result.commits)),
        )
        return artifact


def _overlapping(role: Role, places: Sequence[Path]) -> list[tuple[str, str]]:
    """The pairs of a host folder of the role and a place that overlap."""
    return [
        (folder, str(place))
        for folder in (*role.mounts, *role.write_mounts)
        for place in places
        if overlaps(folder, str(place))
    ]


def _work(
    order: _Order, sandbox: Sandbox, task_id: str, folder: Path, repo: Path
) -> RunResult:
    """Run the agent and check its commits. An error of sbx or git ends the work.

    `result` gets every fact as soon as it is known, so such an error loses none.
    """
    role = order.role
    name = f"{PREFIX}{task_id}"
    result = RunResult()
    try:
        _remove_leftovers(sandbox, folder.parent)
        _clone(order.root, order.base_ref, repo)
        base = head = _git(repo, "rev-parse", "HEAD")
        result = replace(result, input_sha=base)
        try:
            outcome, exec_failure = _run_agent(
                order, sandbox, name, repo, folder / "agent.log"
            )
            result = replace(
                result,
                status=outcome.status,
                summary=outcome.summary,
                resets_at=outcome.resets_at,
                usage=outcome.usage,
                exec_failure=exec_failure,
            )
            result = replace(
                result,
                peak_memory_mb=sandbox.peak_memory_mb(name),
                cpu_time_us=sandbox.cpu_time_us(name),
                cpu_wait_us=sandbox.cpu_wait_us(name),
            )
            result = _commit_job(order, sandbox, name, result)
            result, head = _fetch_branch(order, sandbox, name, repo, base, result)
        finally:
            result = replace(result, cleanup_error=_remove(sandbox, name))

        findings = Findings()
        if head != base:
            commits = _git(repo, "rev-list", "--reverse", f"{base}..{head}").split()
            result = replace(result, commits=tuple(commits))
            paths, problems = check_changes(
                repo, commits, role, order.config.zones, order.allow_protected
            )
            result = replace(result, changed_paths=tuple(paths))
            findings = _findings(repo, base, head, problems)
        if rejected := all_problems(findings):
            log.warning(
                "run %s: changes rejected: %s",
                *(task_id, _one_line("; ".join(rejected))),
            )
        result = judge(
            result,
            findings,
            task_id=task_id,
            writes_repo=role.writes_repo,
            is_job=role.is_job,
        )
        if result.branch:
            _publish(order.root, repo, result.branch, head)
        if note := reuse_note(result):
            log.warning("run %s: %s", task_id, note)
    except RunError as error:
        log.error("run %s failed: %s", task_id, _one_line(str(error)))
        result = broken(result, str(error))
    return result


def _clone(root: Path, base_ref: str, repo: Path) -> None:
    # --no-local: a plain copy of the objects fails when git repacks them at the
    # same time, and it would show the agent the commits of other branches.
    call(
        *("git", "clone", "--quiet", "--no-local", "--no-tags"),
        *("--single-branch", "--branch", base_ref, str(root), str(repo)),
    )


def _run_agent(
    order: _Order, sandbox: Sandbox, name: str, repo: Path, agent_log: Path
) -> tuple[Outcome, str | None]:
    """Create the sandbox, run the agent in it to its end and read its result. The
    second value tells how the sandbox system failed after a finished answer."""
    role = order.role
    agent = AGENTS[role.agent]
    variables = {**VARIABLES, **order.config.author.variables}
    sandbox.create(name, repo, role, variables)
    command, stdin = agent.command(
        model=role.model,
        effort=role.effort,
        writes_repo=role.writes_repo,
        prompt=order.prompt,
        task=order.task,
    )
    end = sandbox.run(
        name,
        command,
        stdin=stdin,
        minutes=role.limits.timeout_minutes,
        log_file=agent_log,
    )
    ended_at = datetime.now(UTC)
    if isinstance(end, Outcome):
        return end, None
    text = agent_log.read_text(errors="replace")
    if isinstance(end, ExecFailed):
        outcome, exec_failure = _after_failed_exec(agent, end, text, ended_at)
    else:
        outcome, exec_failure = read_result(agent, end, text, ended_at), None
    return _with_shares(agent, sandbox, name, outcome, ended_at), exec_failure


def _after_failed_exec(
    agent: Agent, failure: ExecFailed, text: str, ended_at: datetime
) -> tuple[Outcome, str | None]:
    """The outcome of a command when the sandbox system failed, from its log."""
    if outcome := finished_outcome(agent, text, ended_at):
        return outcome, f"{failure.error} with code {failure.code}"
    return Outcome("error", f"{failure.error}\n{text[-2000:]}".strip()), None


def _with_shares(
    agent: Agent, sandbox: Sandbox, name: str, outcome: Outcome, ended_at: datetime
) -> Outcome:
    """Add the used shares that the agent keeps outside its log. This works only
    while the sandbox is running. Without them the result stays."""
    source = agent.share_source
    if source is None or outcome.usage is None:
        return outcome
    try:
        text = sandbox.call(name, *source.command)
    except RunError:
        # Not the text of the error: it can have data of the sandbox.
        log.warning("sandbox %s: the used shares could not be read", name)
        return outcome
    shares, resets = source.read(text, ended_at)
    usage = outcome.usage.model_copy(update={"limits": shares, "limit_resets": resets})
    return replace(outcome, usage=usage)


def _commit_job(
    order: _Order, sandbox: Sandbox, name: str, result: RunResult
) -> RunResult:
    """Commit the working copy of a good job. The command does not need to know git.
    Its result stays."""
    if result.status != "ok" or not order.role.is_job:
        return result
    try:
        message = f"{order.role_name}: {_one_line(order.task)[:100]}"
        _commit_all(sandbox, name, message, order.base_ref)
    except RunError as error:
        summary = f"Cannot commit the working copy.\n{error}\n{result.summary}"
        return replace(result, status="failed", summary=summary)
    return result


def _fetch_branch(
    order: _Order,
    sandbox: Sandbox,
    name: str,
    repo: Path,
    base: str,
    result: RunResult,
) -> tuple[RunResult, str]:
    """Fetch the branch of a good run into `repo`. Return the result and the head of
    the branch, which is `base` if nothing was fetched.

    This works only while the sandbox is running.
    """
    if result.status != "ok":
        return result, base
    try:
        source = sandbox.branch_source(name)
        _fetch(repo, source, f"refs/heads/{order.base_ref}")
        return result, _git(repo, "rev-parse", "FETCH_HEAD")
    except RunError as error:
        return without_branch(result, str(error)), base


def _remove(sandbox: Sandbox, name: str) -> str | None:
    """Remove the sandbox. Return why it is still there, or None if it is gone."""
    # The result of the agent stays. The next run tries to remove it again.
    try:
        sandbox.remove(name)
    except RunError as error:
        log.warning("sandbox %s is not removed: %s", name, _one_line(str(error)))
        return str(error)
    return None


def _findings(repo: Path, base: str, head: str, problems: list[str]) -> Findings:
    # Commits can be empty, or the last one can take everything back.
    tree_changed = _tree(repo, head) != _tree(repo, base)
    # Commits of the base that the agent's branch does not have.
    history_changed = bool(_git(repo, "rev-list", f"{head}..{base}"))
    return Findings(tuple(problems), history_changed, tree_changed)


def _publish(root: Path, repo: Path, branch: str, head: str) -> None:
    """Give the maintainer's repository the checked commits as a new branch."""
    ref = f"refs/heads/{branch}"
    _git(repo, "update-ref", ref, head)
    # FETCH_HEAD in this repository belongs to the maintainer.
    _fetch(root, str(repo), f"{ref}:{ref}", "--no-write-fetch-head")


def _commit_all(sandbox: Sandbox, name: str, message: str, branch: str) -> None:
    """Commit every change of the working copy except ignored files. No change, no
    commit. The host takes only `branch`, so a command that left it fails here: its
    result would be lost without a word. The command could have left hooks or a file
    system monitor that change what git sees, so git runs without them."""
    script = (
        'test "$(git symbolic-ref -q HEAD)" = "refs/heads/$2" '
        '|| { echo "the command left the branch $2" >&2; exit 1; }\n'
        'g() { git -c core.hooksPath=/dev/null -c core.fsmonitor=false "$@"; }\n'
        'g add -A && { g diff --cached --quiet || g commit -q -m "$1"; }'
    )
    sandbox.call(name, "bash", "-c", script, "commit-all", message, branch)


def _remove_leftovers(sandbox: Sandbox, tasks: Path) -> None:
    """A crash or a failed cleanup leaves a sandbox that keeps its memory.

    The lock is ours, so no earlier run of this state_dir is active. If a sandbox
    cannot be removed, the new run stops here. Other things in this folder are not
    tasks, so a sandbox with such a name is not ours.
    """
    ids = [
        folder.name
        for folder in tasks.iterdir()
        if TASK_ID.fullmatch(folder.name) and folder.is_dir()
    ]
    names = [PREFIX + id for id in ids]
    removed = sandbox.remove(*names)
    if removed:
        log.warning("removed sandboxes of earlier runs: %s", ", ".join(removed))


def _one_line(text: str) -> str:
    """Paths and errors can come from a sandbox: no new lines or control characters."""
    line = " ".join(text.split())
    return "".join(char for char in line if char.isprintable())


def _git(repo: Path, *args: str) -> str:
    return call("git", "-C", str(repo), *args).strip()


def _tree(repo: Path, commit: str) -> str:
    return _git(repo, "rev-parse", f"{commit}^{{tree}}")


def _fetch(repo: Path, source: str, refspec: str, *extra: str) -> None:
    # fsck refuses broken objects and paths like ".git" or ".." from the sandbox.
    # A cleanup of git in the background could write into the temporary clone while
    # it is removed, and then the loop does not get the result of the run.
    options = (
        *("--quiet", "--no-tags", "--no-recurse-submodules"),
        *("--no-auto-maintenance", *extra),
    )
    _git(repo, "-c", "fetch.fsckObjects=true", "fetch", *options, source, refspec)


@contextmanager
def _only_one_run(state_dir: Path) -> Iterator[None]:
    """The Mac has memory for one sandbox. The system frees the lock after a crash.

    The lock covers one state_dir, not the whole Mac.
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / "run.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RunError("another run is active") from error
        yield
