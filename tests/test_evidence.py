"""The decisions about who may check whose work, without input and output."""

from datetime import UTC, datetime
from typing import Any

import pytest

from commiteam.orchestrator.evidence import (
    Member,
    _authors_in,
    _pair_problem,
    earlier_reviews,
    may_review,
    pair_warning,
    reviewed_commit,
    work_commit,
)
from commiteam.orchestrator.store import BaseMove, PlatformCommit, Resolution, Task
from commiteam.runner.artifact import Artifact, Status

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def task(**values: Any) -> Task:
    fields: dict[str, Any] = {
        "id": 7,
        "title": "Title",
        "text": "Text",
        "issue": None,
        "allow_protected": False,
        "waits_for": None,
        "state": "review",
        "resume": None,
        "attempt": 0,
        "spec": None,
        "design": None,
        "branch": "agent/work",
        "head_sha": "b" * 40,
        "base_sha": "a" * 40,
        "base_moves": (),
        "platform_commits": (),
        "plan_ready": False,
        "feedback": None,
        "pull": None,
        "owner_feedback": None,
        "owner_history": (),
        "pull_branch": None,
        "pull_head": None,
        "manual_merge": False,
        "return_order": None,
        "note": None,
        "base_warning": None,
        "not_before": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    return Task(**fields | values)


def test_plan_warning_names_the_models() -> None:
    analyst = Member("analyst", "claude", "claude-a")
    architect = Member("architect", "claude", "claude-b")
    text = pair_warning("plan", [analyst], architect, "main")
    assert text is not None and text.startswith(
        "The analyst `analyst` (model `claude-a`) and the architect `architect` "
        "(model `claude-b`) have one vendor: claude."
    )
    assert "Both roles have the same model." not in text


@pytest.mark.parametrize("pull", [None, 1])
def test_unknown_model_stops_the_review(pull: int | None) -> None:
    engineer = Member("engineer", "claude", None)
    reviewer = Member("reviewer", "claude", "claude-b")
    assert not may_review(reviewer, [engineer])
    note = _pair_problem(task(pull=pull), "code", [engineer], reviewer)
    assert note is not None and "unknown if their models differ" in note
    assert "Choose a reviewer of another vendor and run `retry 7`." in note
    assert ("`retry 7 --from implement`" in note) == (pull is None)


BASE, FIRST, MERGED, SECOND = "a" * 40, "1" * 40, "2" * 40, "3" * 40
APPROVE = '{"verdict": "approve", "findings": [], "summary": "Good."}'


def run(
    input_sha: str | None,
    output_sha: str | None = None,
    summary: str = APPROVE,
    status: Status = "ok",
) -> Artifact:
    return Artifact(
        task_id=f"run-{input_sha}",
        role="role",
        base_ref="agent/work",
        status=status,
        branch=None,
        commits=[],
        changed_paths=[],
        summary=summary,
        started_at=NOW,
        duration_s=1,
        peak_memory_mb=None,
        resets_at=None,
        agent="claude",
        model="claude-model",
        effort="high",
        command=None,
        input_sha=input_sha,
        output_sha=output_sha,
    )


def commits_of(reviews: list[Artifact], **values: Any) -> list[str]:
    """The reviewed commits that are shown for the branch base, FIRST, SECOND."""
    work = [run(BASE, FIRST), run(FIRST, SECOND)]
    branch = task(**{"head_sha": SECOND, "base_sha": BASE} | values)
    return [review.commit for review in earlier_reviews(branch, work, reviews)]


def test_earlier_reviews_start_with_the_newest() -> None:
    assert commits_of([run(FIRST), run(SECOND)]) == [SECOND, FIRST]


def test_review_from_before_a_moved_base_is_shown() -> None:
    move = BaseMove(
        base="main",
        old_base=BASE,
        new_base="b" * 40,
        old_head=SECOND,
        commit=MERGED,
        conflicts=(),
        pull=None,
    )
    moved = {"head_sha": MERGED, "base_sha": move.new_base, "base_moves": (move,)}
    assert commits_of([run(FIRST), run(SECOND)], **moved) == [SECOND, FIRST]


def test_review_of_a_commit_outside_the_branch_is_left_out() -> None:
    assert commits_of([run("d" * 40), run(FIRST), run(BASE)]) == [FIRST]


@pytest.mark.parametrize(
    "unclear",
    [
        run(FIRST, status="limit"),
        run(FIRST, status="error"),
        run(FIRST, summary="I approve."),
        run(FIRST, summary=APPROVE.replace("approve", "request_changes")),
        run(None),
    ],
)
def test_run_without_a_valid_review_is_left_out(unclear: Artifact) -> None:
    assert commits_of([unclear]) == []


def test_commits_of_the_platform_are_nobodys_work() -> None:
    """FIRST got the folder (F), lost it for a merge (S) and was merged."""
    with_folder, bare, new_base = "f" * 40, "9" * 40, "8" * 40
    move = BaseMove(
        base="main",
        old_base=BASE,
        new_base=new_base,
        old_head=bare,
        commit=MERGED,
        conflicts=(),
        pull=None,
    )
    platform = (
        PlatformCommit(commit=with_folder, parent=FIRST),
        PlatformCommit(commit=bare, parent=with_folder),
    )
    branch = task(
        head_sha=MERGED,
        base_sha=new_base,
        base_moves=(move,),
        platform_commits=platform,
    )
    work = [run(BASE, FIRST)]

    for commit in (MERGED, bare, with_folder, FIRST):
        assert _authors_in(branch, work, commit) == work
    reviews = [run(with_folder)]
    shown = earlier_reviews(branch, work, reviews)
    assert [review.commit for review in shown] == [with_folder]
    assert work_commit(branch, bare) == FIRST
    assert work_commit(branch, MERGED) == MERGED
    # Without its record, nothing says who made a commit.
    unrecorded = branch.model_copy(update={"platform_commits": platform[1:]})
    assert _authors_in(unrecorded, work, MERGED) is None


# The work got the folder (ADDED) and was reviewed. Before each merge the platform
# takes the folder out (BARE, BARE_AGAIN).
ADDED, BARE, BARE_AGAIN, AGAIN = "f" * 40, "9" * 40, "7" * 40, "4" * 40
KEPT = Resolution(run_id="run-1", commit="6" * 40, reasons=("Keep it.",))


def merged_twice(
    conflicts: tuple[str, ...] = (), resolution: Resolution | None = None
) -> Task:
    moves = tuple(
        BaseMove(
            base="main",
            old_base=BASE,
            new_base="b" * 40,
            old_head=old_head,
            commit=commit,
            conflicts=conflicts,
            pull=None,
            resolution=resolution,
        )
        for old_head, commit in ((BARE, MERGED), (BARE_AGAIN, AGAIN))
    )
    platform = tuple(
        PlatformCommit(commit=commit, parent=parent)
        for commit, parent in ((ADDED, FIRST), (BARE, ADDED), (BARE_AGAIN, MERGED))
    )
    return task(base_moves=moves, platform_commits=platform)


@pytest.mark.parametrize(
    ("commit", "reviewed", "found"),
    [
        (ADDED, {ADDED}, ADDED),
        (MERGED, {ADDED}, ADDED),
        (AGAIN, {ADDED}, ADDED),
        (AGAIN, {ADDED, MERGED}, MERGED),
        # A commit of an engineer after the merges.
        (SECOND, {ADDED}, None),
        # The platform wrote the folder after the review, without a merge.
        (ADDED, {FIRST}, None),
    ],
    ids=["itself", "one merge", "two merges", "newest", "engineer", "folder"],
)
def test_review_counts_over_clean_merges(
    commit: str, reviewed: set[str], found: str | None
) -> None:
    assert reviewed_commit(merged_twice(), commit, reviewed) == found


@pytest.mark.parametrize("resolution", [None, KEPT], ids=["conflict", "kept result"])
def test_review_does_not_count_over_a_conflict(resolution: Resolution | None) -> None:
    moved = merged_twice(("a.py",), resolution)
    assert reviewed_commit(moved, MERGED, {ADDED}) is None
