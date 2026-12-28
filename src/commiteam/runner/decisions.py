"""The decisions of a run, without input and output (ADR 0026)."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from commiteam.runner.artifact import Status, Usage


@dataclass(frozen=True)
class RunResult:
    """What is known about a run so far. A later step makes a new one with more."""

    # Until the agent has an outcome.
    status: Status = "error"
    summary: str = ""
    branch: str | None = None
    commits: tuple[str, ...] = ()
    changed_paths: tuple[str, ...] = ()
    peak_memory_mb: int | None = None
    cpu_time_us: int | None = None
    cpu_wait_us: int | None = None
    resets_at: datetime | None = None
    usage: Usage | None = None
    input_sha: str | None = None
    cleanup_error: str | None = None
    # How the sandbox system failed after a finished answer. It is not saved.
    exec_failure: str | None = None


@dataclass(frozen=True)
class Findings:
    """What the host found in the commits. The defaults mean: no new head."""

    problems: tuple[str, ...] = ()
    history_changed: bool = False
    tree_changed: bool = False


def config_refusal(
    agent: str,
    sandboxes: Collection[str],
    config_in_repo: bool,
    overlapping: Sequence[tuple[str, str]],
) -> str | None:
    """Why this configuration is refused for the role, or None if it is allowed.

    overlapping has the pairs of a host folder of the role and a protected place
    that overlap. A configuration with two mistakes names the first one.
    """
    if config_in_repo:
        return "the configuration must be outside the repository"
    if agent not in sandboxes:
        return f"the configuration has no sandbox for {agent!r}"
    if overlapping:
        folder, place = overlapping[0]
        return f"the host folder {folder} overlaps {place}"
    return None


def all_problems(findings: Findings) -> list[str]:
    """Every reason to reject the commits."""
    problems = list(findings.problems)
    if findings.history_changed:
        problems.append("the agent changed the history of the base branch")
    return problems


def judge(
    result: RunResult,
    findings: Findings,
    *,
    task_id: str,
    writes_repo: bool,
    is_job: bool,
) -> RunResult:
    """The status, the summary and the branch after the commits were checked."""
    if problems := all_problems(findings):
        summary = "\n".join(["Rejected:", *problems, "", result.summary])
        return replace(result, status="rejected", summary=summary, branch=None)
    if result.status != "ok":
        return result
    if findings.tree_changed:
        return replace(result, branch=f"agent/{task_id}")
    # A job that found nothing new is no failure, an LLM that wrote nothing is.
    if writes_repo and not is_job:
        reason = "commits change nothing" if result.commits else "agent made no commits"
        summary = f"The {reason}.\n{result.summary}"
        return replace(result, status="failed", summary=summary)
    return result


def without_branch(result: RunResult, error: str) -> RunResult:
    """The result when the branch of a good run cannot be read."""
    if result.exec_failure:
        # The sandbox can be gone, and this is no fault of the agent: a repeat.
        summary = (
            f"{result.exec_failure} after the last message of the agent, and its "
            f"branch could not be read.\n{error}"
        )
        return replace(result, status="error", summary=summary)
    # Usually the agent broke its branch, so a repeat as after an "error" would
    # only burn the limit.
    summary = f"No usable branch in the sandbox.\n{error}\n{result.summary}"
    return replace(result, status="failed", summary=summary)


def reuse_note(result: RunResult) -> str | None:
    """What the output says about a finished answer that was used although the sandbox
    system failed. None if there is no such answer or it was not used."""
    # A "failed" run is judged by its answer too: it can keep a merge result.
    if result.exec_failure is None or result.status not in ("ok", "failed"):
        return None
    return (
        f"{result.exec_failure} after the last message of the agent, the finished "
        "result is used as after a normal end"
    )


def broken(result: RunResult, error: str) -> RunResult:
    """The result when the infrastructure failed. The facts of the run stay."""
    return replace(result, status="error", summary=error, branch=None, resets_at=None)
