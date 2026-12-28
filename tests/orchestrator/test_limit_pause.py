"""Whole loop: the pause at a limit of a subscription (limit_pause.py, limits.py)."""

import io
import logging
from collections.abc import Callable
from datetime import timedelta

import pytest
import yaml

from commiteam.orchestrator.__main__ import _retry
from commiteam.orchestrator.configuration import (
    RolesError,
)
from commiteam.orchestrator.reserve import start_text
from commiteam.orchestrator.store import (
    History,
    SqliteStore,
    Task,
)
from commiteam.orchestrator.text import paused_until
from commiteam.runner.process import RunError
from commiteam.runner.roles import load_role

from .world import (
    APPROVE,
    CHANGES,
    DESIGN,
    FAR,
    HELD_UNTIL,
    LABEL,
    NEW_REVIEWER,
    OWNER_FEEDBACK,
    QUESTIONS,
    SPEC,
    START,
    STEP_ROLES,
    Crash,
    World,
    after_shares,
    change_role,
    check_forward,
    done,
    git,
    hit_limit,
    limit_rows,
    paused,
    quote,
    raising,
    save_reserve,
    waiting_pull,
    week_usage,
)

ANSWERS = {"analyze": SPEC, "design": DESIGN, "implement": "", "review": APPROVE}


NEXT_STATE = {
    "analyze": "design",
    "design": "implement",
    "implement": "check",
    "review": "publish",
}


def assert_waits(world: World) -> None:
    """Looks of the loop start nothing and save nothing."""
    before = world.store.tasks(), world.store.timeline(1), len(world.agents.calls)
    assert not world.loop.step()
    assert not world.loop.step()
    assert (
        world.store.tasks(),
        world.store.timeline(1),
        len(world.agents.calls),
    ) == before


def test_another_vendor_goes_on_at_once_and_frees_the_queue(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    before = paused(world, "review")
    stopped = world.agents.calls[-1]
    world.add()
    assert_waits(world)

    change_role(world, "reviewer", *NEW_REVIEWER)
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)

    task = world.task()
    assert (task.state, task.attempt, task.not_before) == ("publish", 0, None)
    assert task.head_sha == before.head_sha
    # The same saved commit and the same input.
    assert world.agents.calls[-1] == stopped
    assert any("so the pause for the limit ends" in m for m in caplog.messages)
    assert all(event.cause != "interrupted" for event in world.store.timeline(1))
    world.agents.add("analyst", summary=SPEC)
    world.steps(2)
    assert (world.task(1).state, world.task(2).state) == ("merged", "design")
    assert world.clock.time < FAR
    assert LABEL in done(world)


@pytest.mark.parametrize("step", list(STEP_ROLES))
@pytest.mark.parametrize("changed", ["agent", "model"])
def test_every_agent_step_goes_on_with_another_agent_or_model(
    world: World, step: str, changed: str
) -> None:
    paused(world, step)
    role = STEP_ROLES[step]
    old = load_role(world.roles, role)
    assert old.model is not None
    other = {"claude": "codex", "codex": "claude"}[old.agent]
    agent = other if changed == "agent" else old.agent
    model = old.model if changed == "agent" else "new-model"
    change_role(world, role, agent, model)

    world.agents.add(role, summary=ANSWERS[step])
    world.steps(1)

    assert (world.task().state, world.task().attempt) == (NEXT_STATE[step], 0)


def test_another_role_of_the_workflow_ends_the_pause(world: World) -> None:
    paused(world, "review")
    change_role(world, "second", *NEW_REVIEWER)
    world.save_config_with(reviewer="second")
    world.agents.add("second", summary=APPROVE)
    world.steps(1)
    assert world.task().state == "publish"


@pytest.mark.parametrize(
    "change", ["prompt", "effort", "timeout", "another role", "role name", "reserve"]
)
def test_other_changes_keep_the_pause(world: World, change: str) -> None:
    paused(world, "review")
    role = "reviewer"
    if change == "prompt":
        (world.roles / "prompt.md").write_text("You work harder.")
    elif change == "effort":
        change_role(world, "reviewer", "codex", "codex-model", effort="low")
    elif change == "timeout":
        file = world.roles / "reviewer.yaml"
        data = yaml.safe_load(file.read_text())
        data["limits"]["timeout_minutes"] = 90
        file.write_text(yaml.safe_dump(data))
    elif change == "another role":
        change_role(world, "architect", "claude", "new-model")
    elif change == "role name":
        role = "second"
        change_role(world, role, "codex", "codex-model")
        world.save_config_with(reviewer=role)
    else:
        save_reserve(world)

    assert_waits(world)
    world.clock.time = FAR - timedelta(seconds=1)
    assert_waits(world)
    world.clock.time = FAR
    world.agents.add(role, summary=APPROVE)
    world.steps(1)
    assert world.task().state == "publish"


@pytest.mark.parametrize(
    "offset",
    [
        timedelta(days=-4),
        timedelta(days=4),
        None,
        timedelta(minutes=1),
        timedelta(days=-9),
    ],
    ids=["earlier", "later", "none", "now", "past"],
)
def test_second_limit_gives_a_new_pause(world: World, offset: timedelta | None) -> None:
    paused(world, "review")
    change_role(world, "reviewer", *NEW_REVIEWER)
    # "now" is the time at the end of the run, which takes one minute.
    reset = None
    if offset is not None:
        start = world.clock.time if offset == timedelta(minutes=1) else FAR
        reset = start + offset

    hit_limit(world, "reviewer", reset)

    usable = reset is not None and reset > world.clock.time
    until = reset if usable else world.clock.time + timedelta(minutes=30)
    assert (world.task().not_before, world.task().attempt) == (until, 0)
    assert_waits(world)
    world.restart()
    assert_waits(world)


def test_owner_changes_the_role_back(world: World) -> None:
    paused(world, "review")
    change_role(world, "reviewer", *NEW_REVIEWER)
    # Undone before a look of the loop.
    world.restore_vendors()
    assert_waits(world)

    change_role(world, "reviewer", *NEW_REVIEWER)
    hit_limit(world, "reviewer")
    world.restore_vendors()
    hit_limit(world, "reviewer")

    assert world.task().not_before == FAR
    assert_waits(world)


@pytest.mark.parametrize("failure", ["no artifact", "error artifact"])
@pytest.mark.parametrize("after_limit", [False, True])
def test_pause_of_a_failure_keeps_its_time(
    world: World, failure: str, after_limit: bool
) -> None:
    if after_limit:
        paused(world, "review")
        change_role(world, "reviewer", *NEW_REVIEWER)
    else:
        world.planned()
        world.agents.add("engineer")
        world.agents.add("check")
        world.steps(2)
    if failure == "no artifact":
        world.agents.before = raising(RunError("no network"))
    else:
        world.agents.add("reviewer", "error", "no network")
    world.steps(1)
    world.agents.before = lambda: None
    until = world.task().not_before
    assert until == world.clock.time + timedelta(minutes=30)

    change_role(world, "reviewer", "claude", "third-model")
    assert_waits(world)

    world.clock.time = until
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)
    assert world.task().state == "publish"


def test_sent_back_work_goes_on_with_the_new_engineer(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    waiting_pull(world)
    assert send_back()[0] == 0
    hit_limit(world, "engineer")
    before, stopped = world.task(), world.agents.calls[-1]

    change_role(world, "engineer", "codex", "new-model")
    world.agents.add("engineer")
    world.steps(1)

    task = world.task()
    assert world.agents.calls[-1] == stopped
    assert quote(OWNER_FEEDBACK) in stopped[1]
    assert (task.state, task.attempt, task.pull) == ("check", before.attempt, 1)
    assert task.owner_history == before.owner_history
    assert (task.spec, task.design) == (before.spec, before.design)


def test_the_one_attempt_stays_when_the_pause_ends(
    world: World, refused_reviews: Task, command: Callable[..., tuple[int, str]]
) -> None:
    assert command("retry", "1", "--from", "review")[0] == 0
    hit_limit(world, "reviewer", world.clock.time + timedelta(days=5))
    assert world.task().attempt == 2

    change_role(world, "reviewer", *NEW_REVIEWER)
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(1)

    assert (world.task().state, world.task().attempt) == ("needs_owner", 3)


def test_forbidden_pair_stops_the_loop_and_keeps_the_work(world: World) -> None:
    before = paused(world, "review")
    events = world.store.timeline(1)
    change_role(world, "reviewer", "claude", "claude-model")

    with pytest.raises(RolesError, match="have the same model"):
        world.loop.step()

    assert world.task() == before and world.store.timeline(1) == events
    change_role(world, "reviewer", *NEW_REVIEWER)
    world.restart()
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)
    assert world.task().state == "publish"


def test_new_reviewer_that_wrote_the_work_is_refused(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    paused(world, "review")
    change_role(world, "engineer", "claude", "new-model")
    change_role(world, "reviewer", "claude", "claude-model")
    calls = len(world.agents.calls)

    world.steps(1)

    task = world.task()
    assert (task.state, task.resume, task.attempt) == ("needs_owner", "review", 0)
    assert task.note is not None and "has the same model" in task.note
    assert len(world.agents.calls) == calls
    change_role(world, "reviewer", *NEW_REVIEWER)
    assert command("retry", "1")[0] == 0
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)
    assert world.task().state == "publish"


def reports(clocked: Callable[..., str]) -> tuple[str, str, str]:
    return clocked("status"), clocked("show", "1"), clocked("digest")


def test_new_agent_waits_for_the_reserve_alone(
    world: World, clocked: Callable[..., str]
) -> None:
    world.agents.usage = week_usage()
    paused(world, "review")
    world.add()
    save_reserve(world)
    change_role(world, "reviewer", *NEW_REVIEWER)

    # Before the first look of the loop and after it, the reports say the same.
    for _ in range(2):
        for text in reports(clocked):
            assert "no new claude run starts before " + start_text(HELD_UNTIL) in text
            assert "paused until" not in text
        assert not world.loop.step()

    real, wait = limit_rows(world)
    assert real.retry_at == FAR and wait.retry_at is None
    assert world.store.current() == world.task(1)
    save_reserve(world, None)
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)
    assert world.task().state == "publish" and world.clock.time < FAR


def test_reports_name_no_old_time_before_the_loop_looks(
    world: World, clocked: Callable[..., str]
) -> None:
    paused(world, "review")
    assert all("paused until" in text for text in reports(clocked))
    change_role(world, "reviewer", *NEW_REVIEWER)
    before = world.store.tasks(), world.store.timeline(1)

    for text in reports(clocked):
        assert "paused until" not in text

    assert (world.store.tasks(), world.store.timeline(1)) == before


def before_the_pause_is_read(
    monkeypatch: pytest.MonkeyPatch, event: Callable[[], None]
) -> None:
    """A command has read the tasks, and the event comes before its next read."""
    read = SqliteStore.history

    def event_first(store: SqliteStore, id: int) -> History:
        monkeypatch.setattr(SqliteStore, "history", read)
        event()
        return read(store, id)

    monkeypatch.setattr(SqliteStore, "history", event_first)


@pytest.mark.parametrize(
    "report, step", [("status", "| publish |"), ("digest", ": publishing,")]
)
def test_report_while_the_loop_goes_on_names_no_old_time(
    world: World,
    clocked: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    report: str,
    step: str,
) -> None:
    paused(world, "review")
    change_role(world, "reviewer", *NEW_REVIEWER)
    world.agents.add("reviewer", summary=APPROVE)
    before_the_pause_is_read(monkeypatch, lambda: world.steps(1))

    text = clocked(report)

    assert step in text and "paused until" not in text


@pytest.mark.parametrize("step, agent", [("implement", "codex"), ("review", "claude")])
def test_status_names_the_reset_only_at_the_task(
    world: World, clocked: Callable[..., str], step: str, agent: str
) -> None:
    world.swap_vendors()
    before = paused(world, step)
    limited = world.store.all_runs()[-1].artifact
    assert (limited.agent, limited.resets_at) == (agent, FAR)

    text = clocked("status")

    [task] = after_shares(text).splitlines()
    assert paused_until(FAR) in task
    assert text.count(f"{FAR.astimezone():%H:%M}") == 1
    assert "reset" not in text
    assert clocked("status") == text
    assert world.task() == before


def test_status_leaves_out_a_task_cancelled_while_it_reads(
    world: World, clocked: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    paused(world, "review")
    before_the_pause_is_read(monkeypatch, world.cancel)
    assert "No unfinished tasks." in clocked("status")


def test_weekly_file_names_no_old_time(
    world: World, start_log: Callable[[], str]
) -> None:
    world.agents.usage = week_usage(reset=START + timedelta(days=10))
    world.add()
    world.agents.plan()
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(4)
    hit_limit(world, "reviewer", START + timedelta(days=20))
    save_reserve(world)
    change_role(world, "reviewer", *NEW_REVIEWER)
    world.clock.time = START + timedelta(days=7)

    start_log()

    [digest] = (world.state / "digests").iterdir()
    text = digest.read_text()
    assert "no new claude run starts before" in text and "paused until" not in text


@pytest.mark.parametrize("how", ["removed", "broken"])
def test_no_usable_role_keeps_the_pause(world: World, how: str) -> None:
    paused(world, "review")
    if how == "removed":
        world.save_config(reviewer=None)
        assert_waits(world)
    else:
        (world.roles / "reviewer.yaml").write_text("broken")
        before = world.store.tasks(), world.store.timeline(1), len(world.agents.calls)
        for _ in range(2):
            with pytest.raises(RolesError):
                world.loop.step()
        assert (
            world.store.tasks(),
            world.store.timeline(1),
            len(world.agents.calls),
        ) == before

    world.save_config()
    change_role(world, "reviewer", *NEW_REVIEWER)
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)
    assert world.task().state == "publish"


def test_removed_reviewer_is_skipped_when_the_pause_is_due(world: World) -> None:
    paused(world, "review")
    world.save_config(reviewer=None)
    world.clock.time = FAR
    world.steps(1)
    assert world.task().state == "publish"


@pytest.mark.parametrize("at", ["before the dispatch", "during the run"])
def test_crash_after_the_pause_ended(
    world: World, monkeypatch: pytest.MonkeyPatch, at: str
) -> None:
    # Task 1 returned by the maintainer must not overtake the paused analysis of task 2.
    world.add()
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)
    world.add()
    hit_limit(world, "analyst")
    _retry(world.config_file, world.store, world.loop.config.workflow, 1)
    change_role(world, "analyst", *NEW_REVIEWER)

    with monkeypatch.context() as patch:
        if at == "before the dispatch":
            patch.setattr(world.store, "start", raising(Crash()))
        else:
            patch.setattr(world.agents, "before", raising(Crash()))
        with pytest.raises(Crash):
            world.loop.step()
    # Even with the old role again, the old pause does not come back.
    world.restore_vendors()
    world.restart()

    world.agents.add("analyst", summary=SPEC)
    world.steps(1)
    assert (world.task(2).state, world.task(1).state) == ("design", "analyze")


@pytest.mark.parametrize("how", ["retry", "answer", "send-back"])
def test_commands_still_refuse_a_paused_task(
    world: World,
    command: Callable[..., tuple[int, str]],
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    before = paused(world, "review")
    change_role(world, "reviewer", *NEW_REVIEWER)
    events = world.store.timeline(1)
    monkeypatch.setattr("sys.stdin", io.StringIO("Go on."))
    assert command(how, "1")[0] == 1
    assert world.task() == before and world.store.timeline(1) == events


@pytest.mark.parametrize(
    "at", ["before the pause is read", "before the release is saved", "during the run"]
)
def test_cancel_wins_over_the_end_of_a_pause(
    world: World, monkeypatch: pytest.MonkeyPatch, at: str
) -> None:
    paused(world, "review")
    change_role(world, "reviewer", *NEW_REVIEWER)
    calls = len(world.agents.calls)
    if at == "during the run":
        world.agents.add("reviewer", summary=APPROVE)
        world.agents.during = world.cancel
    elif at == "before the pause is read":
        before_the_pause_is_read(monkeypatch, world.cancel)
    else:
        read = world.store.history

        def cancel_after_read(id: int) -> History:
            monkeypatch.setattr(world.store, "history", read)
            found = read(id)
            world.cancel()
            return found

        monkeypatch.setattr(world.store, "history", cancel_after_read)

    world.steps(1)

    assert world.task().state == "cancelled"
    assert len(world.agents.calls) == calls + (at == "during the run")
    assert not world.loop.step()


def test_pull_closed_during_a_pause_is_settled_first(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    waiting_pull(world)
    assert send_back()[0] == 0
    hit_limit(world, "engineer")
    change_role(world, "engineer", "codex", "new-model")
    world.github.pulls[1]["state"] = "closed"
    calls = len(world.agents.calls)

    world.loop.refresh()

    assert not world.loop.step()
    assert world.task().state == "cancelled"
    assert len(world.agents.calls) == calls


def test_moved_task_branch_is_refused_after_a_pause(world: World) -> None:
    before = paused(world, "review")
    git(world.root, "update-ref", f"refs/heads/{before.branch}", world.github.base)
    change_role(world, "reviewer", *NEW_REVIEWER)
    calls = len(world.agents.calls)
    world.steps(1)
    task = world.task()
    assert task.state == "needs_owner" and len(world.agents.calls) == calls
    assert task.note is not None and "changed outside the platform" in task.note


def test_moved_base_is_checked_again_after_a_pause(world: World) -> None:
    before = paused(world, "review")
    world.github.move_base()
    change_role(world, "reviewer", *NEW_REVIEWER)
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    assert world.task().head_sha != before.head_sha
    check_forward(world, reviewer=False)
    world.steps(1)
    assert world.task().state == "merged"


def test_forbidden_role_during_the_run_gives_no_approval(world: World) -> None:
    paused(world, "review")
    change_role(world, "reviewer", *NEW_REVIEWER)
    world.agents.before = lambda: change_role(
        world, "reviewer", "claude", "claude-model"
    )
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)
    assert (world.task().state, world.task().resume) == ("needs_owner", "review")
