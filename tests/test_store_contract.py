"""The rules that every state store keeps. The tests use only the interface Store.

Only the preparation knows that the store is SQLite: it creates it with a clock that
the test moves, opens the same data again and makes a save fail.
"""

import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest

from commiteam.orchestrator.__main__ import _retry
from commiteam.orchestrator.store import (
    BaseMove,
    OwnerFeedback,
    Resolution,
    SqliteStore,
    Store,
)
from commiteam.runner.artifact import Artifact, Usage
from commiteam.runner.config import load_config

START = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
CONFIG = Path(__file__).parent / "fixtures/config/config.yaml"
WORKFLOW = load_config(CONFIG).workflow
# The part of a save that fails: the change of the task or the entry of the timeline.
Place = Literal["task", "timeline"]
CRASHES: dict[Place, str] = {
    "task": (
        "CREATE TRIGGER crash BEFORE UPDATE ON tasks "
        "BEGIN SELECT RAISE(ABORT, 'crash'); END"
    ),
    "timeline": (
        "CREATE TRIGGER crash BEFORE INSERT ON timeline WHEN NEW.cause = 'done' "
        "BEGIN SELECT RAISE(ABORT, 'crash'); END"
    ),
}


class Clock:
    def __init__(self) -> None:
        self.time = START

    def __call__(self) -> datetime:
        return self.time


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def reopen(tmp_path: Path, clock: Clock) -> Callable[[], Store]:
    """Open the same data again, as another process does."""
    return lambda: SqliteStore(tmp_path / "queue.db", clock)


@pytest.fixture
def store(reopen: Callable[[], Store]) -> Store:
    return reopen()


@pytest.fixture
def failing(tmp_path: Path) -> Callable[[Place], AbstractContextManager[object]]:
    """Make each later save fail at this place, and expect the error."""

    def fail(place: Place) -> AbstractContextManager[object]:
        path = tmp_path / "queue.db"
        with closing(sqlite3.connect(path, autocommit=True)) as connection:
            connection.execute(CRASHES[place])
        return pytest.raises(sqlite3.IntegrityError, match="crash")

    return fail


def artifact(run_id: str, started_at: datetime = START) -> Artifact:
    return Artifact(
        task_id=run_id,
        role="worker",
        base_ref="main",
        status="ok",
        branch=None,
        commits=[],
        changed_paths=[],
        summary="Done.",
        started_at=started_at,
        duration_s=1.5,
        peak_memory_mb=None,
    )


# Rule: A task, its feedback and its runs are the same after the store is opened again.


@pytest.mark.parametrize("issue", [9, 2**63 - 1])
def test_issue_survives_reopening(
    store: Store, reopen: Callable[[], Store], issue: int
) -> None:
    id = store.add("Title", "Text", issue=issue)
    assert store.get(id).issue == issue
    assert reopen().get(id).issue == issue


def test_permission_survives_reopening(
    store: Store, reopen: Callable[[], Store]
) -> None:
    id = store.add("Title", "Text", allow_protected=True)
    assert store.update(store.get(id), state="check")
    assert reopen().get(id).allow_protected is True


def test_feedback_is_append_only(store: Store, reopen: Callable[[], Store]) -> None:
    id = store.add("Title", "Text")
    assert store.update(store.get(id), state="waits_merge")
    task = store.get(id)
    first = OwnerFeedback(text="Use zero.\n\nAllow negatives.", note="Which numbers?")
    second = OwnerFeedback(text="Use zero.", pull=7)
    assert store.update(task, add_feedback=first)
    assert store.update(task, add_feedback=first)
    assert store.send_back(task, second, state="implement")
    assert not store.update(task, add_feedback=first, state="analyze")
    assert not store.send_back(task, second, state="implement")
    saved = store.get(id)
    assert saved.owner_history == (first, first, second)
    with pytest.raises(TypeError, match="owner_history"):
        store.update(saved, owner_history=())
    assert reopen().get(id) == saved


@pytest.mark.parametrize("kind", ["queue", "questions"])
def test_return_of_a_task_that_changed_is_refused(
    store: Store, reopen: Callable[[], Store], clock: Clock, kind: str
) -> None:
    id = store.add("Title", "Text")
    assert store.update(store.get(id), state="needs_owner", design="d")
    read = store.get(id)
    if kind == "questions":
        # Another process saves, and the state and the PR are the same again.
        assert reopen().update(store.get(id), design=None)
    saved = store.get(id)

    done = store.send_back(
        read,
        OwnerFeedback(text="Go on.", corrects="design"),
        only_unchanged=True,
        state="design",
    )

    assert done == (kind == "queue")
    if not done:
        assert store.get(id) == saved


def test_everything_survives_reopening(
    store: Store, reopen: Callable[[], Store]
) -> None:
    task = store.add("a", "a")
    assert store.update(
        store.get(task), state="check", branch="agent/1", spec="a\nb", design="c"
    )
    assert store.update_with_run(store.get(task), artifact("run-1"), attempt=1)
    again = reopen()
    assert again.tasks() == store.tasks()
    assert again.runs(START, START + timedelta(days=1)) == store.runs(
        START, START + timedelta(days=1)
    )


def test_base_warning_survives_reopening(
    store: Store, reopen: Callable[[], Store]
) -> None:
    id = store.add("Title", "Text")
    warning = "Warning: main moved."
    assert store.update(store.get(id), state="waits_merge", base_warning=warning)
    again = reopen()
    task = again.get(id)
    assert task.base_warning == task.merge_warning == warning
    assert again.update(task, state="implement")
    task = again.get(id)
    assert task.base_warning == warning
    assert task.merge_warning is None


def test_base_moves_survive_reopening_and_clear_on_retry(
    store: Store, reopen: Callable[[], Store]
) -> None:
    id = store.add("Title", "Text")
    move = BaseMove(
        base="main",
        old_base="a",
        new_base="b",
        old_head="c",
        commit="d",
        conflicts=("src/x.py",),
        pull=None,
        messages=("CONFLICT (modify/delete): src/x.py",),
        resolution=Resolution(run_id="run-1", commit="d", reasons=("It is used.",)),
    )
    assert store.update(store.get(id), state="needs_owner", base_moves=(move,))
    again = reopen()
    assert again.get(id).base_moves == (move,)
    _retry(CONFIG, again, WORKFLOW, id, "analyze")
    assert reopen().get(id).base_moves == ()


def test_resume_survives_reopening(store: Store, reopen: Callable[[], Store]) -> None:
    id = store.add("Title", "Text")
    assert store.update(store.get(id), state="needs_owner", resume="design")
    assert reopen().get(id).resume == "design"


def test_reopen_keeps_saved_notes(store: Store, reopen: Callable[[], Store]) -> None:
    id = store.add("Title", "Text")
    note = "\u0421\u0431\u043e\u0439: fetch: no network"
    assert store.update(store.get(id), state="check", branch="agent/1", note=note)

    task = reopen().get(id)
    assert (task.state, task.note) == ("check", note)


# Rule: The order of the queue: a started task, then returned ones, then new ones.


def test_queue_goes_from_old_to_new(store: Store) -> None:
    assert store.current() is None
    first, second = store.get(store.add("a", "a")), store.get(store.add("b", "b"))
    assert store.current() == first
    assert store.update(first, state="waits_merge")
    assert store.current() == second
    assert store.update(second, state="cancelled")
    assert store.current() is None


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "design"},
        {"state": "implement"},
        {"state": "review"},
        {"attempt": 1},
        {"not_before": START + timedelta(days=3)},
        {"base_sha": "abc"},
    ],
)
def test_started_task_comes_before_older_new_one(
    store: Store, changes: dict[str, Any]
) -> None:
    store.add("new", "text")
    started = store.add("started", "text")
    assert store.update(store.get(started), add_feedback=None, **changes)
    current = store.current()
    assert current is not None and current.id == started


def test_sent_back_tasks_wait_in_order(
    store: Store, reopen: Callable[[], Store]
) -> None:
    first, second, running, new = [store.add(title, "Text") for title in "ABCD"]
    for id in (first, second):
        assert store.update(store.get(id), state="waits_merge")
    assert store.update(
        store.get(running), state="implement", not_before=START + timedelta(hours=1)
    )
    a, b = store.get(first), store.get(second)
    entry = OwnerFeedback(text="Revise.")

    assert store.send_back(b, entry, state="implement")
    assert store.send_back(a, entry, state="implement")
    assert not store.send_back(b, entry, state="implement")
    with pytest.raises(TypeError, match="return_order"):
        store.send_back(a, entry, state="implement", return_order=3)

    store = reopen()
    for id, place in [(second, 1), (first, 2)]:
        task = store.get(id)
        assert task.waits_turn and task.return_order == place
        assert task.updated_at == START
    assert store.current() == store.get(running)
    assert store.update(store.get(running), state="waits_merge")
    for id in (second, first):
        task = store.get(id)
        assert store.current() == task
        assert store.update(task, return_order=None)
        task = store.get(id)
        assert store.current() == task and not task.waits_turn
        assert store.update(task, state="waits_merge")
    assert store.current() == store.get(new)


# Rule: A task that comes after another one has no turn until that one is merged.


def test_task_after_a_merged_one_is_a_normal_one(store: Store) -> None:
    first = store.add("First", "Text")
    assert store.update(store.get(first), state="merged")
    second = store.add("Second", "Text", after=first)
    assert store.get(second).waits_for is None
    assert store.current() == store.get(second)


def test_waiting_task_has_no_turn_until_the_merge(
    store: Store, reopen: Callable[[], Store]
) -> None:
    first = store.add("First", "Text")
    later = store.add("Later", "Text", after=first)
    other = store.add("Other", "Text")
    assert reopen().get(later).waits_for == first
    assert store.update(store.get(first), state="waits_merge")
    assert store.current() == store.get(other)
    assert store.update(store.get(other), state="implement")
    assert store.update(store.get(first), cause="merged", state="merged")
    assert store.get(later).waits_for is None
    # The task in work keeps its turn, then the freed task goes by its number.
    assert store.current() == store.get(other)
    new = store.add("New", "Text")
    assert store.update(store.get(other), state="merged")
    assert store.current() == store.get(later)
    assert new > later


# Rule: A cancel from another process wins over a later update of the loop.


def test_cancel_from_another_process_wins(
    store: Store, reopen: Callable[[], Store]
) -> None:
    """The loop holds an old copy of the task while the maintainer cancels it."""
    running = store.get(store.add("a", "a"))
    owner = reopen()
    assert owner.update(owner.get(running.id), state="cancelled")
    assert not store.update(running, state="check", branch="agent/1")
    task = store.get(running.id)
    assert (task.state, task.branch) == ("cancelled", None)


# Rule: The result of a run and the run itself are saved together.


def test_run_is_saved_with_its_result(store: Store) -> None:
    task = store.get(store.add("a", "a"))
    assert store.update_with_run(task, artifact("run-1"), state="design", spec="b")
    [run] = store.runs(START, START + timedelta(days=1))
    assert (run.task_id, run.step, run.artifact) == (
        task.id,
        "analyze",
        artifact("run-1"),
    )
    assert store.get(task.id).state == "design"


def test_text_is_saved_with_its_rounds_and_not_after_a_cancel(
    store: Store, reopen: Callable[[], Store]
) -> None:
    running = store.get(store.add("a", "a"))
    assert store.update_with_run(
        running, artifact("run-1"), state="design", spec="b", spec_rounds=2
    )
    saved = reopen().get(running.id)
    assert (saved.spec, saved.spec_rounds) == ("b", 2)

    assert reopen().update(saved, state="cancelled")
    assert not store.update_with_run(
        saved, artifact("run-2"), state="implement", design="c", design_rounds=3
    )
    task = reopen().get(running.id)
    assert (task.spec_rounds, task.design, task.design_rounds) == (2, None, 0)


def test_reset_times_survive_reopening(
    store: Store, reopen: Callable[[], Store]
) -> None:
    used = Usage(
        cost_usd=None,
        input_tokens=None,
        output_tokens=None,
        limits={"five_hour": 0.48},
        limit_resets={"five_hour": START + timedelta(hours=5)},
    )
    run = artifact("run-1").model_copy(update={"usage": used})
    assert store.update_with_run(store.get(store.add("a", "a")), run)
    [saved] = reopen().all_runs()
    assert saved.artifact == run


def test_all_runs_are_in_the_saved_order_with_the_discarded_ones(
    store: Store,
) -> None:
    first, second = store.get(store.add("a", "a")), store.get(store.add("b", "b"))
    assert store.update_with_run(first, artifact("run-b"), discard_run=True)
    assert store.update(first, cause="cancelled", state="cancelled")
    # The clock of the host went back.
    earlier = artifact("run-a", START - timedelta(hours=1))
    assert store.update_with_run(second, earlier)
    assert [run.artifact.task_id for run in store.all_runs()] == ["run-b", "run-a"]


def test_run_of_a_cancelled_task_is_saved(
    store: Store, reopen: Callable[[], Store]
) -> None:
    task = store.get(store.add("a", "a"))
    assert store.start(task)
    assert reopen().update(task, cause="cancelled", state="cancelled")
    before = store.timeline(task.id)
    assert not store.update_with_run(
        task, artifact("run-1"), cause="done", result=True, state="design"
    )
    assert store.timeline(task.id) == before
    assert len(store.runs(START, START + timedelta(days=1))) == 1
    assert store.get(task.id).state == "cancelled"


def test_failed_update_saves_no_run(
    store: Store, failing: Callable[[Place], AbstractContextManager[object]]
) -> None:
    """The run and the change of the task are one transaction."""
    task = store.get(store.add("a", "a"))
    assert store.start(task)
    before = store.timeline(task.id)
    # The run is saved first, then the change of the task fails.
    with failing("task"):
        store.update_with_run(task, artifact("run-1"), cause="done", state="design")
    assert store.runs(START, START + timedelta(days=1)) == []
    assert store.get(task.id) == task
    assert store.timeline(task.id) == before


def test_failed_timeline_insert_takes_back_the_result(
    store: Store, failing: Callable[[Place], AbstractContextManager[object]]
) -> None:
    task = store.get(store.add("a", "a"))
    assert store.start(task)
    before = store.timeline(task.id)
    with failing("timeline"):
        store.update_with_run(task, artifact("run-1"), cause="done", state="design")
    assert store.get(task.id) == task
    assert store.runs(START, START + timedelta(days=1)) == []
    assert store.timeline(task.id) == before


# Rule: An update with no new state and no cause writes no event to the timeline.


def test_metadata_update_saves_no_event(store: Store) -> None:
    task = store.get(store.add("a", "a"))
    assert store.start(task)
    before = store.timeline(task.id)
    assert store.update(task, base_sha="a")
    assert store.get(task.id).base_sha == "a"
    assert store.timeline(task.id) == before


# Rule: The history of a task has its timeline and runs, and no other task's.


def test_history_of_a_task(store: Store) -> None:
    first, second = store.get(store.add("a", "a")), store.get(store.add("b", "b"))
    assert store.update_with_run(first, artifact("run-1"), discard_run=True)
    assert store.update_with_run(second, artifact("run-2"))

    found = store.history(first.id)

    assert found.task == store.get(first.id)
    assert found.events == store.timeline(first.id)
    assert [run.artifact.task_id for run in found.runs] == ["run-1"]


# Rule: An unknown task number is an error.


def test_unknown_id(store: Store) -> None:
    with pytest.raises(KeyError):
        store.get(1)
    with pytest.raises(KeyError):
        store.timeline(1)
    with pytest.raises(KeyError):
        store.history(1)


@pytest.mark.parametrize("after", [9, 0, -1, 3, 2**63, 1])
def test_number_that_no_task_can_come_after(store: Store, after: int) -> None:
    """Task 1 is cancelled, and 3 is the number that the new task would get."""
    store.add("Cancelled", "Text")
    store.add("Other", "Text")
    assert store.update(store.get(1), cause="cancelled", state="cancelled")
    tasks = store.tasks()
    timelines = [store.timeline(task.id) for task in tasks]
    reason = "is cancelled" if after == 1 else "there is no task"
    with pytest.raises(ValueError, match=reason):
        store.add("New", "Text", after=after)
    assert store.tasks() == tasks
    assert [store.timeline(task.id) for task in tasks] == timelines


# Rule: On request, an issue gets no second unfinished task.


@pytest.mark.parametrize("state", ["analyze", "needs_owner", "waits_merge"])
def test_no_second_unfinished_task_for_an_issue(
    store: Store, reopen: Callable[[], Store], state: str
) -> None:
    other = reopen()
    id = other.add("First", "Text", issue=9)
    assert other.update(other.get(id), state=state)
    tasks, timeline = store.tasks(), store.timeline(id)
    with pytest.raises(ValueError, match=f"task {id} is not finished .* #9 already"):
        store.add("Second", "Text", issue=9, refuse_same_issue=True)
    assert (store.tasks(), store.timeline(id)) == (tasks, timeline)
    assert store.add("Another", "Text", issue=8, refuse_same_issue=True) == id + 1


def test_refusal_names_all_unfinished_tasks_of_the_issue(store: Store) -> None:
    for title in ("First", "Second"):
        store.add(title, "Text", issue=9)
    with pytest.raises(ValueError, match="tasks 1, 2 are not finished and close"):
        store.add("Third", "Text", issue=9, refuse_same_issue=True)


@pytest.mark.parametrize("state", ["merged", "cancelled"])
def test_finished_task_does_not_block_its_issue(store: Store, state: str) -> None:
    first = store.add("First", "Text", issue=9)
    assert store.update(store.get(first), state=state)
    second = store.add("Second", "Text", issue=9, refuse_same_issue=True)
    assert store.get(second).issue == 9


def test_second_task_for_an_issue_is_added_without_the_request(store: Store) -> None:
    store.add("First", "Text", issue=9)
    assert store.add("Second", "Text", issue=9) == 2


# Rule: A task that waits before a step with an agent keeps its turn, and one wait is
# one event.


def test_new_task_that_waits_keeps_its_turn(
    store: Store, reopen: Callable[[], Store], clock: Clock
) -> None:
    returned = store.add("Returned", "Text")
    assert store.update(store.get(returned), state="needs_owner")
    new = store.add("New", "Text")

    assert store.hold(store.get(new), "It waits.")
    assert store.send_back(store.get(returned), None, state="implement")

    store = reopen()
    task = store.get(new)
    assert store.current() == task
    assert (task.state, task.attempt, task.note) == ("analyze", 0, None)
    assert task.not_before == START and not task.fresh
    row = store.timeline(new)[-1]
    assert (row.kind, row.cause, row.step) == ("limit", "limit", "analyze")
    assert (row.note, row.retry_at) == ("It waits.", None)


def test_one_wait_is_one_event(
    store: Store, reopen: Callable[[], Store], clock: Clock
) -> None:
    id = store.add("Task", "Text")
    assert store.update(store.get(id), state="needs_owner", note="Before.")
    assert store.send_back(store.get(id), None, state="implement")
    assert store.hold(store.get(id), "First.")
    held = store.get(id)
    assert held.return_order is None and held.note == "Before."
    events = store.timeline(id)

    clock.time += timedelta(hours=1)
    store = reopen()
    assert store.hold(held, "Again.")
    assert store.get(id) == held and store.timeline(id) == events

    # After a step with its result, another wait is a new one.
    assert store.start(held)
    assert store.update(store.get(id), cause="done", result=True, state="review")
    assert store.hold(store.get(id), "Second.")
    notes = [e.note for e in store.timeline(id)[-4:]]
    assert notes == ["First.", None, None, "Second."]
    assert all(e.cause != "interrupted" for e in store.timeline(id))


def test_wait_after_a_real_pause_is_a_new_event(store: Store) -> None:
    id = store.add("Task", "Text")
    until = START + timedelta(hours=1)
    assert store.update(store.get(id), cause="limit", not_before=until)
    assert store.hold(store.get(id), "It waits.")
    assert store.get(id).not_before == until
    real, wait = store.timeline(id)[-2:]
    assert (real.retry_at, wait.retry_at) == (until, None)


def test_cancelled_task_does_not_wait(store: Store) -> None:
    id = store.add("Task", "Text")
    task = store.get(id)
    assert store.update(task, cause="cancelled", state="cancelled")
    events = store.timeline(id)
    assert not store.hold(task, "It waits.")
    assert store.timeline(id) == events and store.get(id).not_before is None


def test_crash_leaves_no_half_of_a_wait(
    store: Store, reopen: Callable[[], Store], tmp_path: Path
) -> None:
    id = store.add("Task", "Text")
    before = store.get(id)
    with closing(sqlite3.connect(tmp_path / "queue.db", autocommit=True)) as raw:
        raw.execute(
            "CREATE TRIGGER crash BEFORE INSERT ON timeline WHEN NEW.cause = 'limit' "
            "BEGIN SELECT RAISE(ABORT, 'crash'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="crash"):
        store.hold(before, "It waits.")
    assert reopen().get(id) == before
