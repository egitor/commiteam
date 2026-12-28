"""The decisions of a run, with plain values."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from commiteam.runner.artifact import Status, Usage
from commiteam.runner.decisions import (
    Findings,
    RunResult,
    broken,
    config_refusal,
    judge,
    reuse_note,
    without_branch,
)

TASK_ID = "20260101-120000-0a1b"
GOOD = RunResult(status="ok", summary="Done.", commits=("c1",))
CHANGED = Findings(tree_changed=True)
FORBIDDEN = "packages/core/a.py: outside the write zone of the role"
HISTORY = "the agent changed the history of the base branch"


def decide(
    result: RunResult,
    findings: Findings,
    *,
    writes_repo: bool = True,
    is_job: bool = False,
) -> RunResult:
    return judge(
        result, findings, task_id=TASK_ID, writes_repo=writes_repo, is_job=is_job
    )


def test_good_result_has_a_branch() -> None:
    assert decide(GOOD, CHANGED) == replace(GOOD, branch=f"agent/{TASK_ID}")


def test_forbidden_change_is_rejected() -> None:
    result = decide(GOOD, Findings(problems=(FORBIDDEN,), tree_changed=True))

    assert result.status == "rejected"
    assert result.summary == f"Rejected:\n{FORBIDDEN}\n\nDone."
    assert result.branch is None


def test_forbidden_change_that_is_taken_back_is_rejected() -> None:
    two = replace(GOOD, commits=("c1", "c2"))
    result = decide(two, Findings(problems=(FORBIDDEN,)))

    assert result.status == "rejected"
    assert result.summary == f"Rejected:\n{FORBIDDEN}\n\nDone."
    assert result.branch is None


@pytest.mark.parametrize(
    ("commits", "reason"),
    [(("c1",), "commits change nothing"), ((), "agent made no commits")],
)
def test_writer_without_a_change_failed(commits: tuple[str, ...], reason: str) -> None:
    result = decide(replace(GOOD, commits=commits), Findings())

    assert result.status == "failed"
    assert result.summary == f"The {reason}.\nDone."
    assert result.branch is None


def test_job_without_a_change_is_ok() -> None:
    nothing = replace(GOOD, commits=())
    assert decide(nothing, Findings(), is_job=True) == nothing


def test_role_that_does_not_write_needs_no_commits() -> None:
    nothing = replace(GOOD, commits=())
    assert decide(nothing, Findings(), writes_repo=False) == nothing


@pytest.mark.parametrize(
    ("commits", "problems", "tree_changed"),
    [((), (), True), (("c1",), (FORBIDDEN,), True)],
    ids=["without commits", "with commits and another problem"],
)
def test_changed_history_is_rejected(
    commits: tuple[str, ...], problems: tuple[str, ...], tree_changed: bool
) -> None:
    findings = Findings(problems, history_changed=True, tree_changed=tree_changed)
    result = decide(replace(GOOD, commits=commits), findings)

    assert result.status == "rejected"
    lines = [*problems, HISTORY]
    assert result.summary == "\n".join(["Rejected:", *lines, "", "Done."])
    assert result.branch is None


@pytest.mark.parametrize("status", ["failed", "timeout", "limit", "error"])
def test_agent_that_did_not_succeed_keeps_its_result(status: Status) -> None:
    failed = RunResult(status=status, summary="No.")
    assert decide(failed, Findings()) == failed


def test_broken_run_keeps_the_facts() -> None:
    found = RunResult(
        status="ok",
        summary="Done.",
        branch=f"agent/{TASK_ID}",
        commits=("c1",),
        changed_paths=("a.py",),
        peak_memory_mb=700,
        cpu_time_us=1_356_368,
        cpu_wait_us=29_764,
        resets_at=datetime(2026, 1, 1, tzinfo=UTC),
        usage=Usage(cost_usd=None, input_tokens=1, output_tokens=2, limits={}),
        input_sha="c0",
        cleanup_error="no rm",
    )

    assert broken(found, "git is broken") == replace(
        found,
        status="error",
        summary="git is broken",
        branch=None,
        resets_at=None,
    )


USED = Usage(cost_usd=None, input_tokens=1, output_tokens=2, limits={})
ANSWERED = replace(GOOD, commits=(), usage=USED)
ASLEEP = "sbx exec failed with code 125"


def test_run_without_a_branch_is_a_failure_of_the_agent() -> None:
    assert without_branch(ANSWERED, "no ref") == replace(
        ANSWERED,
        status="failed",
        summary="No usable branch in the sandbox.\nno ref\nDone.",
    )


def test_run_without_a_branch_after_a_failed_exec_is_an_error() -> None:
    answered = replace(ANSWERED, exec_failure=ASLEEP)

    assert without_branch(answered, "no ref") == replace(
        answered,
        status="error",
        summary=(
            f"{ASLEEP} after the last message of the agent, and its branch could "
            "not be read.\nno ref"
        ),
    )


@pytest.mark.parametrize(
    ("status", "used"),
    [("ok", True), ("failed", True), ("rejected", False), ("error", False)],
)
def test_note_only_for_a_used_answer(status: Status, used: bool) -> None:
    note = reuse_note(replace(ANSWERED, status=status, exec_failure=ASLEEP))

    assert note == (
        f"{ASLEEP} after the last message of the agent, the finished result is used "
        "as after a normal end"
        if used
        else None
    )


def test_normal_end_has_no_note() -> None:
    assert reuse_note(ANSWERED) is None


def refusal(
    *,
    sandboxes: tuple[str, ...] = ("shell",),
    config_in_repo: bool = False,
    overlapping: tuple[tuple[str, str], ...] = (),
) -> str | None:
    return config_refusal("shell", sandboxes, config_in_repo, overlapping)


def test_good_configuration_is_allowed() -> None:
    assert refusal() is None


def test_configuration_inside_the_repository_is_refused() -> None:
    assert refusal(config_in_repo=True) == (
        "the configuration must be outside the repository"
    )


def test_configuration_without_the_sandbox_is_refused() -> None:
    assert refusal(sandboxes=("claude",)) == (
        "the configuration has no sandbox for 'shell'"
    )


def test_overlapping_host_folder_is_refused() -> None:
    assert refusal(overlapping=(("/data", "/data/repo"),)) == (
        "the host folder /data overlaps /data/repo"
    )


def test_refusal_names_the_first_mistake() -> None:
    two = (("/data", "/data/repo"), ("/data", "/data/state"))

    assert refusal(overlapping=two) == "the host folder /data overlaps /data/repo"
    assert refusal(sandboxes=(), overlapping=two) == (
        "the configuration has no sandbox for 'shell'"
    )
    assert refusal(config_in_repo=True, sandboxes=(), overlapping=two) == (
        "the configuration must be outside the repository"
    )
