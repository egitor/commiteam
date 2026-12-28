"""Whole loop: a task that comes after another one (after.py)."""

import io
from collections.abc import Callable
from typing import Any

import pytest

from commiteam.orchestrator import (
    restart,
)
from commiteam.orchestrator.__main__ import _retry
from commiteam.orchestrator.after import owner_note
from commiteam.runner.config import load_config

from .world import (
    QUESTIONS,
    SPEC,
    Crash,
    World,
    check_forward,
    open_waiting_pull,
    plain_task,
    say,
)

# A task that comes after another one

Command = Callable[..., tuple[int, str]]


STARTS_ANYWAY = (
    "`retry` or `answer` starts it without waiting for task 1, `cancel` ends it."
)


CANCELLED_EARLIER = (
    "Task 1 was cancelled, and this task was added to come after it, so it did not "
    f"start by itself. {STARTS_ANYWAY}"
)


def add_after(world: World, earlier: int = 1) -> int:
    return world.store.add("Add one", "Support one.", after=earlier)


def assert_not_started(world: World, id: int) -> None:
    task = world.task(id)
    assert (task.attempt, task.base_sha, task.not_before) == (0, None, None)
    assert world.store.task_runs(id, "analyze") == []


def start_from_analysis(world: World, id: int) -> str:
    """Run the first step and return what the analyst read."""
    world.agents.add("analyst", summary=SPEC)
    world.steps(1)
    task = world.task(id)
    assert (task.state, task.base_sha) == ("design", world.github.base)
    return world.agents.calls[-1][1]


@pytest.mark.parametrize(
    ("closed_pull", "merged_into", "expected"),
    [
        (None, None, CANCELLED_EARLIER),
        (
            5,
            None,
            "Task 1 was cancelled, and this task was added to come after it, so it "
            "did not start by itself. PR #5 of task 1 was closed without a merge. "
            f"{STARTS_ANYWAY}",
        ),
        (
            None,
            "other",
            "The PR of task 1 was merged into other, not into the configured base "
            "branch, and this task was added to come after it, so it did not start "
            f"by itself. {STARTS_ANYWAY}",
        ),
    ],
)
def test_note_of_a_task_that_cannot_start(
    closed_pull: int | None, merged_into: str | None, expected: str
) -> None:
    assert owner_note(1, closed_pull, merged_into) == expected


def test_next_step_of_a_waiting_task() -> None:
    task = plain_task(state="analyze", pull=None, waits_for=2)
    text = restart.next_step(task)
    assert text.startswith("The task waits for task 2 and has not started.")
    assert "in work" not in text


def test_other_tasks_run_while_one_waits(world: World) -> None:
    world.add()
    add_after(world)
    world.add()
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)
    assert world.task(1).state == "needs_owner"

    world.agents.plan()
    world.agents.good()
    world.steps(6)

    assert world.task(3).state == "merged"
    assert not world.loop.step()
    assert (world.task(2).state, world.task(2).waits_for) == ("analyze", 1)
    assert_not_started(world, 2)


@pytest.mark.parametrize("restarted", [False, True])
def test_waiting_task_starts_after_a_merge_by_hand(
    world: World, restarted: bool
) -> None:
    """The waiting task does not hold back the update of the PR when main moves."""
    world.save_config(reviewer=None)
    world.restart()
    open_waiting_pull(world)
    add_after(world)
    if restarted:
        world.restart()
    world.github.move_base()
    world.loop.refresh()
    check_forward(world, reviewer=False)
    world.steps(1)
    assert (world.task(1).state, world.task(1).base_sha) == (
        "waits_merge",
        world.github.base,
    )
    assert not world.loop.step()
    assert_not_started(world, 2)

    world.github.pulls[1]["state"] = "merged"
    world.github.move_base()
    world.loop.refresh()
    if restarted:
        world.restart()

    assert world.task(2).waits_for is None
    start_from_analysis(world, 2)


def test_crash_after_the_merge_frees_the_waiting_task(world: World) -> None:
    world.planned()
    add_after(world)
    world.agents.good()
    world.steps(3)
    world.github.crash_after = "merge"
    with pytest.raises(Crash):
        world.loop.step()
    world.restart()
    assert world.task(2).waits_for == 1

    world.steps(1)

    assert world.task(1).state == "merged"
    assert world.task(2).waits_for is None
    start_from_analysis(world, 2)


@pytest.mark.parametrize("name", ["retry", "answer"])
def test_cancelled_earlier_task_and_a_new_start(
    world: World, command: Command, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    world.add()
    add_after(world)
    out = command("status")[1]
    assert "2 | analyze | failed attempts 0 | Add one | waits for task 1\n" in out

    assert command("cancel", "1")[0] == 0

    task = world.task(2)
    assert (task.state, task.note) == ("needs_owner", CANCELLED_EARLIER)
    assert world.store.timeline(2)[-1].note == CANCELLED_EARLIER
    assert not world.loop.step()
    out = command("status")[1]
    assert CANCELLED_EARLIER in out and "waits for task" not in out

    monkeypatch.setattr("sys.stdin", io.StringIO("Start it anyway."))
    assert command(name, "2")[0] == 0

    assert (world.task(2).state, world.task(2).waits_for) == ("analyze", None)
    assert "waits for task" not in command("status")[1]
    prompt = start_from_analysis(world, 2)
    assert ("Start it anyway." in prompt) == (name == "answer")


def test_cancel_of_a_waiting_task_moves_the_next_one(
    world: World, command: Command
) -> None:
    world.add()
    add_after(world)
    add_after(world, 2)
    assert command("cancel", "1")[0] == 0
    assert (world.task(3).state, world.task(3).waits_for) == ("analyze", 2)

    assert command("cancel", "2")[0] == 0

    assert world.task(2).state == "cancelled"
    assert world.task(3).state == "needs_owner"
    assert "Task 2 was cancelled" in str(world.task(3).note)


@pytest.mark.parametrize("name", ["retry", "answer", "send-back"])
def test_command_on_a_waiting_task_is_refused(
    world: World, command: Command, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    world.add()
    add_after(world)
    tasks, timeline = world.store.tasks(), world.store.timeline(2)
    monkeypatch.setattr("sys.stdin", io.StringIO("Go."))

    code, out = command(name, "2")

    assert code == 1
    assert "waits for task 1 and has not started" in out
    assert "in work" not in out
    assert (world.store.tasks(), world.store.timeline(2)) == (tasks, timeline)


def test_add_after_a_task(
    world: World, command: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add()
    monkeypatch.setattr("sys.stdin", io.StringIO("Support one."))
    args = ("add", "Add one", "--after", "1", "--closes", "4", "--allow-protected")
    assert command(*args) == (0, "2\n")
    task = world.task(2)
    assert (task.waits_for, task.issue, task.allow_protected) == (1, 4, True)


@pytest.mark.parametrize(
    "after",
    [["9"], ["0"], ["-1"], ["2"], [str(10**30)], ["1"], ["abc"], ["#3"], ["1", "1"]],
)
def test_add_after_a_refused_value(
    world: World,
    command: Command,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    after: list[str],
) -> None:
    """Task 1 is cancelled, and 2 is the number that the new task would get."""
    world.add()
    world.cancel()
    tasks = world.store.tasks()
    monkeypatch.setattr("sys.stdin", io.StringIO("Support one."))
    args = [part for value in after for part in ("--after", value)]

    try:
        code, out = command("add", "Add one", *args)
    except SystemExit as error:  # The parser refuses a value that is no number.
        code, out = int(str(error.code)), capsys.readouterr().err

    assert code != 0 and ("Error: " in out or "error: " in out)
    assert world.store.tasks() == tasks


def test_add_after_two_tasks_is_refused(
    world: World, command: Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each of the two values alone would be accepted."""
    world.add()
    world.add()
    tasks = world.store.tasks()
    say(monkeypatch, "Support one.")

    code, out = command("add", "Add one", "--after", "1", "--after", "2")

    assert code != 0 and "a task can come after only one task" in out
    assert world.store.tasks() == tasks


def test_closed_pull_of_the_earlier_task(world: World) -> None:
    world.save_config(reviewer=None)
    world.restart()
    open_waiting_pull(world)
    add_after(world)
    world.github.pulls[1]["state"] = "closed"

    world.loop.refresh()

    assert world.task(1).state == "cancelled"
    task = world.task(2)
    assert task.state == "needs_owner"
    assert task.note is not None and task.note.startswith("Task 1 was cancelled")
    assert "PR #1 of task 1 was closed without a merge." in task.note
    timeline = world.store.timeline(2)
    world.loop.refresh()
    assert (world.task(2), world.store.timeline(2)) == (task, timeline)


def test_earlier_task_merged_into_another_branch(world: World) -> None:
    world.save_config(reviewer=None)
    world.restart()
    open_waiting_pull(world)
    add_after(world)
    world.github.pulls[1].update(state="merged", base="other")

    world.loop.refresh()

    assert world.task(1).state == "merged"
    task = world.task(2)
    assert task.state == "needs_owner"
    assert task.note == owner_note(1, None, "other")
    assert not world.loop.step()
    assert_not_started(world, 2)


def test_cancel_while_the_earlier_task_is_merged(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.planned()
    add_after(world)
    world.agents.good()
    world.steps(3)
    merge = world.github.merge

    def merge_then_cancel(*args: Any, **kwargs: Any) -> Any:
        result = merge(*args, **kwargs)
        world.cancel()
        return result

    monkeypatch.setattr(world.github, "merge", merge_then_cancel)
    world.steps(1)

    assert world.task(1).state == "merged"
    task = world.task(2)
    assert (task.state, task.note) == ("needs_owner", CANCELLED_EARLIER)
    _retry(world.config_file, world.store, load_config(world.config_file).workflow, 2)
    start_from_analysis(world, 2)
