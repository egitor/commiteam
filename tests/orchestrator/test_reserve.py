"""Whole loop: the part of the subscription that is kept for the maintainer
(reserve.py). Plain values are in tests/test_reserve.py."""

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from commiteam.orchestrator import (
    spec_folder,
)
from commiteam.orchestrator.__main__ import _cancel, _retry
from commiteam.orchestrator.digest import week_digest
from commiteam.orchestrator.reserve import start_text
from commiteam.orchestrator.store import (
    SqliteStore,
    Task,
)

from .world import (
    HELD_RESET,
    HELD_UNTIL,
    QUESTIONS,
    START,
    World,
    commit_change,
    git,
    limit_rows,
    save_reserve,
    save_role,
    week_usage,
)


def held_engineer(world: World) -> None:
    """A planned task. The architect reports the share, then the engineer is due."""
    world.agents.usage = week_usage()
    save_reserve(world)
    world.planned()


def to_review_by_claude(world: World) -> None:
    """A task in review with a reviewer of Claude, whose share is over the value.
    The reserve is not set yet."""
    save_role(world.roles, "reviewer", "claude", [], model="other-model")
    world.agents.usage = week_usage()
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(2)
    assert world.task().state == "review"


def wait_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [text for text in caplog.messages if "waits, no new claude run" in text]


def test_step_waits_for_the_reserve_and_goes_on_by_itself(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    held_engineer(world)
    assert world.store.update(world.task(), feedback="Keep this.")
    before = world.task()

    assert not world.loop.step()
    held = world.task()
    world.clock.time = HELD_UNTIL - timedelta(seconds=1)
    assert not world.loop.step()
    assert not world.loop.step()
    assert len(wait_lines(caplog)) == 1
    world.restart()
    assert not world.loop.step()

    assert world.task() == held
    changed = {"not_before", "updated_at"}
    assert held.model_dump(exclude=changed) == before.model_dump(exclude=changed)
    assert world.runs() == 2
    [row] = limit_rows(world)
    assert (row.step, row.cause, row.retry_at) == ("implement", "limit", None)
    assert row.note is not None and "week 85% used" in row.note
    assert world.store.timeline(1)[-1] == row
    assert len(wait_lines(caplog)) == 2
    assert start_text(HELD_UNTIL) in wait_lines(caplog)[0]

    world.clock.time = HELD_UNTIL
    world.agents.add("engineer")
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.not_before) == ("check", 0, None)
    assert all(event.cause != "interrupted" for event in world.store.timeline(1))


def test_step_goes_on_after_the_reset(world: World) -> None:
    held_engineer(world)
    assert not world.loop.step()
    world.clock.time = HELD_RESET + timedelta(hours=1)
    world.agents.add("engineer")
    world.steps(1)
    assert world.task().state == "check"


@pytest.mark.parametrize(
    "reserve",
    [None, {"seven_day": {"used_percent": 90, "hours_before_reset": 24}}],
    ids=["removed", "raised"],
)
def test_changed_values_end_the_wait(world: World, reserve: object) -> None:
    held_engineer(world)
    assert not world.loop.step()
    save_reserve(world, reserve)
    world.agents.add("engineer")
    world.steps(1)
    assert world.task().state == "check"


def test_new_time_of_a_wait_is_told_without_a_new_row(
    world: World, clocked: Callable[..., str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    held_engineer(world)
    assert not world.loop.step()
    save_reserve(world, {"seven_day": {"used_percent": 80, "hours_before_reset": 12}})
    assert not world.loop.step()

    later = start_text(HELD_RESET - timedelta(hours=12))
    assert later in wait_lines(caplog)[-1] and len(wait_lines(caplog)) == 2
    assert later in clocked("status") and later in clocked("show", "1")
    assert len(limit_rows(world)) == 1
    history = clocked("timeline", "1")
    assert "retry at" not in history and later not in history


def test_reports_tell_the_wait(world: World, clocked: Callable[..., str]) -> None:
    held_engineer(world)
    # Before the first look of the loop and after it, they say the same.
    for _ in range(2):
        status, digest = clocked("status"), clocked("digest")
        show = clocked("show", "1")
        for text in (status, digest, show):
            assert "no new claude run starts before " + start_text(HELD_UNTIL) in text
            assert "week 85% used" in text and "paused until" not in text
        assert "The loop goes on by itself while `run` runs and starts" in show
        assert not world.loop.step()
    assert "## In progress" in digest and "New tasks" not in digest


def test_check_runs_and_the_review_waits(world: World) -> None:
    save_role(world.roles, "reviewer", "claude", [], model="other-model")
    world.agents.usage = week_usage()
    world.planned()
    world.agents.add("engineer")
    world.steps(1)
    save_reserve(world)
    world.agents.add("check")
    world.steps(1)
    assert world.task().state == "review"
    assert not world.loop.step()
    assert world.runs() == 4


def test_publishing_needs_no_roles_with_a_reserve(world: World) -> None:
    held_engineer(world)
    save_reserve(world, None)
    world.agents.good()
    world.steps(3)
    assert world.task().state == "publish"
    save_reserve(world)
    (world.roles / "reviewer.yaml").write_text("broken")
    world.steps(1)
    assert world.task().state == "merged"


def test_codex_without_a_report_runs_without_a_warning(
    world: World, clocked: Callable[..., str], start_log: Callable[[], str]
) -> None:
    save_reserve(world)
    assert "do not protect" not in start_log()
    assert "do not protect" not in clocked("status")
    world.add()
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)
    assert world.runs() == 1


def test_share_of_claude_does_not_hold_a_codex_review(world: World) -> None:
    # The engineer of Claude reports the share. The reviewer of Codex has no report.
    world.agents.usage = week_usage(0.99)
    world.planned()
    world.agents.good()
    world.steps(1)
    save_reserve(world)
    world.steps(2)
    assert world.task().state == "publish"


def held_codex_engineer(world: World) -> None:
    """A planned task. The analyst of Codex reports the share, then the engineer of
    Codex is due."""
    save_role(world.roles, "engineer", "codex", "zones", model="other-model")
    world.agents.codex_usage = week_usage()
    save_reserve(world)
    world.planned()


def test_codex_step_waits_for_the_reserve(
    world: World, clocked: Callable[..., str]
) -> None:
    held_codex_engineer(world)
    world.add()
    assert world.store.update(world.task(), feedback="Keep this.")
    before = world.task()

    assert not world.loop.step()
    held = world.task()
    assert not world.loop.step()
    world.restart()
    assert not world.loop.step()

    assert world.task() == held and world.store.current() == held
    changed = {"not_before", "updated_at"}
    assert held.model_dump(exclude=changed) == before.model_dump(exclude=changed)
    assert world.runs() == 2
    [row] = limit_rows(world)
    assert row.note is not None and "codex week 85% used" in row.note
    wait = f"no new codex run starts before {start_text(HELD_UNTIL)}"
    assert wait in clocked("status")

    world.clock.time = HELD_UNTIL
    world.agents.add("engineer")
    world.steps(1)
    assert (world.task().state, world.task().attempt) == ("check", 0)


@pytest.mark.parametrize("real_pause", [False, True])
def test_removed_reserve_ends_only_its_own_wait(world: World, real_pause: bool) -> None:
    held_codex_engineer(world)
    if real_pause:
        save_reserve(world, None)
        world.agents.add("engineer", "limit")
        world.agents.resets_at = START + timedelta(hours=5)
        world.steps(1)
        save_reserve(world)
    assert not world.loop.step()
    runs = world.runs()
    save_reserve(world, None)
    if real_pause:
        assert not world.loop.step()
        assert world.runs() == runs
        world.clock.time = START + timedelta(hours=6)
    world.agents.add("engineer")
    world.steps(1)
    assert world.task().state == "check"


def test_without_values_a_high_share_changes_nothing(
    world: World, clocked: Callable[..., str]
) -> None:
    world.agents.usage = week_usage(0.99)
    world.planned()
    texts = [clocked("status"), clocked("digest"), clocked("show", "1")]
    world.agents.add("engineer")
    world.steps(1)
    texts.append(clocked("timeline", "1"))
    assert world.task().state == "check"
    assert not any("new claude run" in text or "reserve" in text for text in texts)


def test_long_pause_of_a_real_limit_ends_before_the_reserve(
    world: World, clocked: Callable[..., str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    world.agents.usage = week_usage()
    world.planned()
    world.agents.add("engineer", "limit")
    world.agents.resets_at = START + timedelta(hours=5)
    world.steps(1)
    save_reserve(world)
    assert not world.loop.step()
    assert len(wait_lines(caplog)) == 1

    reserve = start_text(HELD_UNTIL)
    status, digest = clocked("status"), clocked("digest")
    show = clocked("show", "1")
    for text in (status, digest, show):
        assert "paused until" in text and reserve in text
    assert "Then the loop goes on" not in show
    assert "Such a change does not shorten the pause." in show
    assert len(limit_rows(world)) == 1

    world.clock.time = START + timedelta(hours=6)
    assert not world.loop.step()
    assert world.runs() == 3
    real, wait = limit_rows(world)
    assert real.retry_at is not None and wait.retry_at is None
    assert len(wait_lines(caplog)) == 1


def test_waiting_new_task_keeps_its_turn(
    world: World, clocked: Callable[..., str]
) -> None:
    save_role(world.roles, "analyst", "claude", [])
    world.agents.usage = week_usage()
    world.add()
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)
    world.add()
    save_reserve(world)
    text = "no new claude run starts before"
    # The report is from the run of the other task, and the new task has no run.
    assert text in clocked("show", "2") and text not in clocked("show", "1")
    digest = clocked("digest")
    assert digest.count("(task 2)") == 1 and "New tasks" not in digest
    assert not world.loop.step()

    _retry(world.config_file, world.store, world.loop.config.workflow, 1)
    world.restart()
    assert not world.loop.step()
    assert world.runs() == 1
    lines = clocked("status").splitlines()
    assert [line.split(" | ")[0] for line in lines if text in line] == ["2"]

    # The same rule holds the next task.
    _cancel(world.store, 2)
    assert not world.loop.step()
    assert world.task(1).not_before is not None
    assert world.runs() == 1


@pytest.mark.parametrize("missing", ["architect", "reviewer"])
def test_skipped_step_does_not_wait(world: World, missing: str) -> None:
    if missing == "architect":
        save_role(world.roles, "analyst", "claude", [])
        world.agents.usage = week_usage()
        world.add()
        world.agents.plan()
        world.steps(1)
    else:
        to_review_by_claude(world)
    world.save_config(**{missing: None})
    save_reserve(world)
    world.steps(1)
    state = "implement" if missing == "architect" else "publish"
    assert world.task().state == state
    assert not limit_rows(world)


def test_review_goes_back_to_the_check_without_a_wait(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as older:
        older.setattr(spec_folder, "folder_path", lambda task: None)
        to_review_by_claude(world)
    save_reserve(world)
    world.steps(1)
    assert world.task().state == "check"
    world.agents.add("check")
    world.steps(1)
    assert not world.loop.step()
    assert world.task().state == "review"


def assert_question(world: World, state: str, part: str) -> None:
    """The task went to the maintainer from a wait, without a run or an attempt."""
    runs = world.runs()
    world.steps(1)
    task = world.task()
    assert (task.state, task.resume, task.attempt) == ("needs_owner", state, 0)
    assert task.note is not None and part in task.note
    assert task.not_before is None and world.runs() == runs
    assert world.store.timeline(1)[-1].cause == "blocked"


def test_blocked_folder_is_asked_during_a_wait(world: World) -> None:
    held_engineer(world)
    assert not world.loop.step()
    free = world.github.base
    world.github.base = commit_change(world.root, free, {"docs/spec": "x"})
    assert_question(world, "implement", "`docs/spec` is not a folder")


def test_saved_work_that_blocks_the_folder_is_asked_at_once(world: World) -> None:
    held_engineer(world)
    base = world.github.base
    head = commit_change(world.root, base, {"docs/spec": "x"})
    # At the saved head, so that only the folder can stop the task.
    git(world.root, "update-ref", "refs/heads/agent/saved", head)
    assert world.store.update(
        world.task(), branch="agent/saved", head_sha=head, base_sha=base
    )
    assert_question(world, "implement", "`docs/spec` is not a folder")
    task = world.task()
    assert (task.branch, task.head_sha, task.base_sha) == ("agent/saved", head, base)
    assert git(world.root, "rev-parse", "agent/saved") == head
    assert limit_rows(world) == []


def test_roles_that_may_not_check_each_other_are_asked_at_once(world: World) -> None:
    to_review_by_claude(world)
    save_role(world.roles, "engineer", "claude", "zones", model="new-model")
    save_role(world.roles, "reviewer", "claude", [], model="claude-model")
    save_reserve(world)
    assert_question(world, "review", "has the same model as the engineer")


@pytest.mark.parametrize("state", ["implement", "review"])
def test_moved_task_branch_is_asked_at_once(world: World, state: str) -> None:
    to_review_by_claude(world)
    if state == "implement":
        assert world.store.update(world.task(), state=state)
    save_reserve(world)
    branch = world.task().branch
    git(world.root, "update-ref", f"refs/heads/{branch}", world.github.base)
    assert_question(world, state, "changed outside the platform")


def test_wait_goes_on_while_the_base_cannot_be_read(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    held_engineer(world)
    before = world.task()
    events = world.store.timeline(1)
    world.github.fail = "fetch"
    assert not world.loop.step()
    assert not world.loop.step()
    assert world.task() == before and world.store.timeline(1) == events
    assert len([m for m in caplog.messages if "cannot read the repository" in m]) == 1
    assert len(wait_lines(caplog)) == 1

    world.github.fail = ""
    assert not world.loop.step()
    assert len(limit_rows(world)) == 1
    assert len(wait_lines(caplog)) == 1


def test_weekly_file_tells_the_wait(world: World, start_log: Callable[[], str]) -> None:
    world.agents.usage = week_usage(reset=START + timedelta(days=10))
    save_reserve(world)
    world.planned()
    world.clock.time = START + timedelta(days=7)
    start_log()
    [digest] = (world.state / "digests").iterdir()
    assert "no new claude run starts before" in digest.read_text()


def change_during_digest(
    patch: pytest.MonkeyPatch,
    module: str,
    change: Callable[[], object],
    *,
    after_read: bool = False,
) -> None:
    """Change the queue while the next digest of the module is made, just before or
    just after the digest reads the tasks."""
    read = SqliteStore.tasks

    def changed_read(store: SqliteStore) -> list[Task]:
        patch.setattr(SqliteStore, "tasks", read)
        if not after_read:
            change()
        tasks = read(store)
        if after_read:
            change()
        return tasks

    def digest(*args: Any) -> str:
        patch.setattr(f"{module}.week_digest", week_digest)
        patch.setattr(SqliteStore, "tasks", changed_read)
        return week_digest(*args)

    patch.setattr(f"{module}.week_digest", digest)


@pytest.mark.parametrize("after_read", [False, True])
@pytest.mark.parametrize("state", ["cancelled", "needs_owner"])
@pytest.mark.parametrize("report", ["file", "command"])
def test_task_changes_while_a_digest_is_made(
    world: World,
    clocked: Callable[..., str],
    start_log: Callable[[], str],
    monkeypatch: pytest.MonkeyPatch,
    report: str,
    state: str,
    after_read: bool,
) -> None:
    world.agents.usage = week_usage(reset=START + timedelta(days=10))
    save_reserve(world)
    world.planned()
    world.add()
    world.agents.plan()

    def change() -> None:
        if state == "cancelled":
            world.cancel()
        else:
            assert world.store.update(
                world.task(),
                cause="blocked",
                state="needs_owner",
                resume="implement",
                note="Which one?",
            )

    module = "digest" if report == "file" else "__main__"
    module = f"commiteam.orchestrator.{module}"
    change_during_digest(monkeypatch, module, change, after_read=after_read)

    if report == "file":
        world.clock.time = START + timedelta(days=7)
        start_log()
        [path] = (world.state / "digests").iterdir()
        assert path.suffix == ".md"
        text = path.read_text()
        # The loop went on with the next task, and the changed one did not run.
        assert world.task(2).state == "design"
        assert world.runs() == 3
    else:
        text = clocked("digest")

    assert world.task().state == state
    if state == "needs_owner":
        assert (world.task().resume, world.task().note) == ("implement", "Which one?")
    if after_read:
        wait = "(task 1): implementation, attempt 1, no new claude run starts before"
        assert wait in text and "Decision needed" not in text
    else:
        assert "no new claude run" not in text
        assert text.count("(task 1)") == (state == "needs_owner")
        asks = "**Decision needed:** Add zero (task 1) — Which one?"
        assert (asks in text) == (state == "needs_owner")
    if report == "command":
        before = world.store.tasks(), world.runs()
        again = clocked("digest")
        assert "no new claude run" not in again
        assert again.count("(task 1)") == (state == "needs_owner")
        assert (world.store.tasks(), world.runs()) == before


def test_digest_tells_the_wait_of_the_task_that_now_has_the_turn(
    world: World, clocked: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    held_engineer(world)
    save_role(world.roles, "analyst", "claude", [])
    world.add()
    change_during_digest(monkeypatch, "commiteam.orchestrator.__main__", world.cancel)

    text = clocked("digest")

    assert "(task 2): analysis, attempt 1, no new claude run starts before" in text
    assert text.count("no new claude run") == 1
    assert "(task 1)" not in text and "New tasks" not in text


@pytest.mark.parametrize("state", ["check", "publish"])
def test_digest_tells_no_wait_for_a_step_without_an_agent(
    world: World, clocked: Callable[..., str], state: str
) -> None:
    held_engineer(world)
    assert world.store.update(world.task(), state=state)

    text = clocked("digest")

    assert "(task 1)" in text and "no new claude run" not in text
