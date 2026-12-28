"""The decisions about a moved base branch, without input and output."""

from datetime import UTC, datetime
from typing import Any

import pytest

from commiteam.orchestrator.base_move import (
    MergeResult,
    history_refusal,
    merge_changes,
    merge_message,
    merge_record,
    merge_report,
    nothing_left_refusal,
    rules_refusal,
    step_after_merge,
    unsaved_work_refusal,
)
from commiteam.orchestrator.store import BaseMove, Task

OLD_BASE, OLD_HEAD, LIVE, COMMIT = "a" * 40, "b" * 40, "c" * 40, "d" * 40
TREE, BASE_TREE = "e" * 40, "f" * 40
SYNC = f"agent/sync-{COMMIT}"
WHERE = f"main moved from {OLD_BASE[:12]} to {LIVE[:12]}"
NOW = datetime(2026, 1, 1, tzinfo=UTC)
EARLIER = BaseMove(
    base="main",
    old_base="1" * 40,
    new_base=OLD_BASE,
    old_head="2" * 40,
    commit=OLD_HEAD,
    conflicts=(),
    pull=None,
)


def task(**values: Any) -> Task:
    fields: dict[str, Any] = {
        "id": 7,
        "title": "Title",
        "text": "Text",
        "issue": None,
        "allow_protected": False,
        "waits_for": None,
        "state": "publish",
        "resume": None,
        "attempt": 1,
        "spec": None,
        "design": None,
        "branch": "agent/work",
        "head_sha": OLD_HEAD,
        "base_sha": OLD_BASE,
        "base_moves": (),
        "platform_commits": (),
        "plan_ready": False,
        "feedback": "Earlier.",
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


def merged(
    paths: tuple[str, ...] = (),
    places: tuple[str, ...] = (),
    messages: tuple[str, ...] = (),
    tree: str = TREE,
) -> MergeResult:
    return MergeResult(tree, paths, places, messages)


def record(current: Task, merge: MergeResult) -> BaseMove:
    return merge_record(current, "main", LIVE, OLD_HEAD, COMMIT, merge)


def saved(move: BaseMove, state: str, *earlier: BaseMove) -> dict[str, Any]:
    """What every merge saves."""
    return {
        "state": state,
        "branch": SYNC,
        "head_sha": COMMIT,
        "base_sha": LIVE,
        "base_moves": (*earlier, move),
    }


def test_merge_without_conflicts() -> None:
    current = task(base_moves=(EARLIER,))
    merge = merged(messages=())

    assert unsaved_work_refusal(current, WHERE) is None
    assert history_refusal(WHERE, "main", False) is None
    assert nothing_left_refusal(WHERE, "main", merge, BASE_TREE, None) is None
    assert rules_refusal(WHERE, []) is None
    move = record(current, merge)
    assert move == BaseMove(
        base="main",
        old_base=OLD_BASE,
        new_base=LIVE,
        old_head=OLD_HEAD,
        commit=COMMIT,
        conflicts=(),
        pull=None,
        messages=(),
    )
    assert merge_changes(current, move, SYNC, WHERE, None) == saved(
        move, "check", EARLIER
    )
    assert merge_message("main", LIVE, 7, ()) == (
        f"Merge main {LIVE} into the work of task 7"
    )
    assert merge_report(WHERE, ()) == f"{WHERE}. The platform carried the work forward."


def test_merge_with_conflicts() -> None:
    current = task()
    messages = ("CONFLICT (content): a.py", "CONFLICT (rename):\nsrc/old")
    merge = merged(("a.py", "b.py"), ("src/old",), messages)
    conflicts = ("a.py", "b.py", "src/old")

    assert merge.conflicts == conflicts
    assert step_after_merge(conflicts) == "implement"
    move = record(current, merge)
    assert (move.conflicts, move.messages) == (conflicts, messages)
    assert merge_changes(current, move, SYNC, WHERE, "Resolve.") == saved(
        move, "implement"
    ) | {
        "feedback": "Resolve.",
        "note": f"{WHERE}. Git reports:\n- CONFLICT (content): a.py\n"
        "- CONFLICT (rename): src/old",
    }
    assert merge_message("main", LIVE, 7, conflicts) == (
        f"Merge main {LIVE} into the work of task 7\n\nConflicts:\na.py\nb.py\nsrc/old"
    )
    assert merge_report(WHERE, conflicts) == (
        f"{WHERE}. The platform sent the conflicts to the engineer."
    )


@pytest.mark.parametrize(
    "merge",
    [merged(("a.py",), tree=BASE_TREE), merged(places=("src",), tree=BASE_TREE)],
    ids=["path", "place"],
)
def test_conflicts_with_the_tree_of_the_base_are_work(merge: MergeResult) -> None:
    assert nothing_left_refusal(WHERE, "main", merge, BASE_TREE, 3) is None


@pytest.mark.parametrize(
    ("pull", "end"),
    [(None, ""), (3, " Merge or close PR #3 on GitHub.")],
    ids=["no PR", "PR"],
)
def test_base_has_all_changes(pull: int | None, end: str) -> None:
    merge = merged(tree=BASE_TREE)

    assert nothing_left_refusal(WHERE, "main", merge, BASE_TREE, pull) == (
        f"{WHERE}. main already has all the changes of the task.{end}"
    )


def test_rewritten_history() -> None:
    assert history_refusal(WHERE, "main", True) == (
        f"{WHERE}. The history of main was rewritten."
    )


def test_rules_are_broken() -> None:
    reason = "With it, the work of the task would break the rules for its changes: "
    start = f"{WHERE}. {reason}"

    assert rules_refusal(WHERE, ["a: protected", "b: closed"]) == (
        f"{start}a: protected; b: closed"
    )
    assert rules_refusal(WHERE, ["x" * 600]) == f"{start}{'x' * 500}…"


@pytest.mark.parametrize(
    ("saved_pull", "pull_branch", "pull_head"),
    [
        ({}, "agent/work", OLD_HEAD),
        ({"pull_branch": "agent/pull", "pull_head": TREE}, "agent/pull", TREE),
    ],
    ids=["first move", "saved PR"],
)
def test_waiting_task_still_waits_for_the_owner(
    saved_pull: dict[str, Any], pull_branch: str, pull_head: str
) -> None:
    current = task(state="waits_merge", pull=3, **saved_pull)
    move = record(current, merged())

    assert move.pull == 3
    assert merge_changes(current, move, SYNC, WHERE, None) == saved(move, "check") | {
        "pull_branch": pull_branch,
        "pull_head": pull_head,
        "manual_merge": True,
    }


def test_open_pull_of_a_task_that_does_not_wait() -> None:
    current = task(pull=3)
    move = record(current, merged())

    assert merge_changes(current, move, SYNC, WHERE, None) == saved(move, "check") | {
        "pull_branch": "agent/work",
        "pull_head": OLD_HEAD,
    }


@pytest.mark.parametrize("missing", ["base_sha", "head_sha"])
def test_saved_work_without_a_commit(missing: str) -> None:
    assert unsaved_work_refusal(task(**{missing: None}), WHERE) == (
        f"{WHERE}. The saved work has no base or head commit."
    )


def test_merge_of_the_work_without_its_folder() -> None:
    """The conflicts name the merged commit, but a PR never has it."""
    current = task(pull=3)
    bare = "3" * 40
    move = merge_record(current, "main", LIVE, bare, COMMIT, merged(("a.py",)))

    assert move.old_head == bare
    changes = merge_changes(current, move, SYNC, WHERE, "Resolve.")
    assert changes["pull_head"] == OLD_HEAD
