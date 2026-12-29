"""The approval of a plan (approval.py): the rules with plain values, and then the
whole loop with the commands of the maintainer."""

import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from commiteam.orchestrator.approval import approval_refusal, ready_design_changes
from commiteam.orchestrator.restart import (
    Command,
    chosen_start,
    next_step,
    plan_refusal,
)
from commiteam.orchestrator.store import SqliteStore, State, Task

from .world import (
    CHANGES,
    PLAN,
    QUESTIONS,
    SPEC,
    World,
    after_the_first_read,
    git,
    needs_owner_with_a_pull,
    plain_task,
    quote,
    round_headings,
    save_notify,
    say,
    use_github,
)

NEW_DESIGN = '{"status": "ready", "design": "Change b.py.", "problems": []}'
NEW_SPEC = '{"status": "ready", "spec": "One is valid.", "questions": []}'
NOTE = "The plan waits for approval: the specification and the design."
COMMENT = "Use b.py."
WAITING: dict[str, Any] = {
    "state": "needs_owner",
    "resume": "design",
    "design": "d",
    "plan_ready": True,
    "pull": None,
}


def correction(name: str, number: int) -> str:
    return (
        f"# Correction of your earlier {name}, from the platform\n\n"
        f"The {name} above is your own earlier text. The maintainer read it and "
        f"commented on it in round {number} of the feedback above."
    )


# The rules with plain values


def test_a_ready_design_waits_only_if_the_setting_says_so() -> None:
    assert ready_design_changes(False, "s") == {"state": "implement"}
    assert ready_design_changes(True, "s") == {
        "state": "needs_owner",
        "plan_ready": True,
        "note": NOTE,
    }
    assert ready_design_changes(True, None)["note"] == (
        "The plan waits for approval: the design."
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"plan_ready": False},
        {"state": "implement"},
        {"state": "cancelled"},
    ],
)
def test_only_a_waiting_plan_can_be_approved(changes: dict[str, Any]) -> None:
    assert approval_refusal(plain_task(**WAITING)) is None

    refused = approval_refusal(plain_task(**(WAITING | changes)))

    assert refused is not None
    assert refused.startswith("task 3 has no plan that waits for approval: ")


@pytest.mark.parametrize(
    ("changes", "start", "expected"),
    [
        ({}, None, "design"),
        ({}, "analyze", "analyze"),
        ({"plan_ready": False}, None, None),
    ],
)
def test_a_plain_command_goes_back_to_the_design(
    changes: dict[str, Any], start: State | None, expected: State | None
) -> None:
    assert chosen_start(plain_task(**(WAITING | changes)), start) == expected


@pytest.mark.parametrize(
    ("changes", "start", "refused"),
    [
        ({}, "design", False),
        ({}, "analyze", False),
        ({}, "implement", True),
        ({}, "publish", True),
        ({"plan_ready": False}, "implement", False),
    ],
)
@pytest.mark.parametrize("command", ["retry", "answer"])
def test_no_restart_passes_a_waiting_plan(
    command: Command, changes: dict[str, Any], start: State, refused: bool
) -> None:
    reason = plan_refusal(plain_task(**(WAITING | changes)), start, command)

    assert (reason is not None) == refused
    if reason:
        assert "waits for approval" in reason and "`approve 3`" in reason


def test_next_step_of_a_waiting_plan() -> None:
    text = next_step(plain_task(**WAITING))

    assert "`approve 3`" in text and "`answer 3`" in text and "retry" not in text


# The whole loop


Owner = Callable[..., tuple[int, str]]


@pytest.fixture
def asks(world: World) -> World:
    world.save_config_with(approve_plan=True)
    return world


@pytest.fixture
def waiting(asks: World) -> Task:
    asks.add()
    asks.agents.plan()
    asks.steps(2)
    return asks.task()


def roles_run(world: World) -> list[str]:
    return [role for role, _, _ in world.agents.calls]


def saved(world: World) -> tuple[Task, list[Any], int]:
    return world.task(), list(world.store.timeline(1)), world.runs()


def run_architect(world: World) -> None:
    world.agents.add("architect", summary=NEW_DESIGN)
    world.steps(1)


def assert_waits(world: World, design: str = "Change b.py.") -> None:
    task = world.task()
    assert task.waits_approval
    assert (task.design, task.attempt, task.resume) == (design, 0, "design")


def test_without_the_setting_no_plan_waits(world: World) -> None:
    world.planned()

    assert all(event.step != "needs_owner" for event in world.store.timeline(1))


def test_a_plan_waits_until_it_is_approved(
    waiting: Task, world: World, command: Owner
) -> None:
    assert waiting.waits_approval and waiting.note == NOTE
    assert (waiting.spec, waiting.design) == ("Zero is valid.", "Change a.py.")
    assert (waiting.attempt, world.runs()) == (0, 2)
    assert not world.loop.step()
    # The wait and the approval are saved, so a new start of the loop goes on.
    world.store = SqliteStore(world.store.path, world.clock)
    world.restart()

    code, output = command("approve", "1")

    assert (code, output) == (
        0,
        "The plan of task 1 is approved. The task is queued for the step implement, "
        "and the engineer gets the saved design. No comment was saved.\n",
    )
    task = world.task()
    assert (task.state, task.note, task.attempt) == ("implement", None, 0)
    assert (task.design, task.owner_history) == (waiting.design, ())
    event = world.store.timeline(1)[-1]
    assert (event.cause, event.kind, event.step) == ("approve", "queue", "implement")

    approved = saved(world)
    code, output = command("approve", "1")
    assert code == 1 and "The task is in work" in output
    assert saved(world) == approved

    world.agents.add("engineer")
    world.steps(1)
    assert roles_run(world) == ["analyst", "architect", "engineer"]
    assert PLAN in world.agents.calls[-1][1]


def test_questions_stop_first_and_an_unusable_design_is_no_plan(
    asks: World, command: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    asks.add()
    asks.agents.add("analyst", summary=QUESTIONS)
    asks.steps(1)
    assert (asks.task().resume, asks.task().waits_approval) == ("analyze", False)

    say(monkeypatch, "The number.")
    assert command("answer", "1")[0] == 0
    asks.agents.add("analyst", summary=SPEC)
    asks.steps(1)
    assert asks.task().state == "design"
    asks.agents.add("architect", summary="No JSON.")
    asks.steps(1)
    assert (asks.task().state, asks.task().attempt) == ("design", 1)
    run_architect(asks)

    assert_waits(asks)


def test_a_plan_without_an_analyst_is_the_design(world: World) -> None:
    world.save_config(analyst=None)
    world.save_config_with(approve_plan=True)
    world.add()
    world.steps(1)
    run_architect(world)

    assert_waits(world)
    task = world.task()
    assert (task.spec, task.note) == (None, "The plan waits for approval: the design.")


@pytest.mark.parametrize("start", [(), ("--from", "design")])
def test_a_comment_reaches_the_architect_and_the_new_design_waits(
    waiting: Task,
    world: World,
    command: Owner,
    monkeypatch: pytest.MonkeyPatch,
    start: tuple[str, ...],
) -> None:
    say(monkeypatch, COMMENT)

    code, output = command("answer", "1", *start)

    assert (code, output) == (
        0,
        "Task 1 starts again from the step design. It keeps the specification and "
        "the design. The architect gets its earlier design with your answer, and the "
        "corrected design replaces it. Failed attempts start from zero.\n",
    )
    task = world.task()
    assert (task.state, task.design, task.plan_ready) == (
        "design",
        "Change a.py.",
        False,
    )
    [entry] = task.owner_history
    assert (entry.text, entry.corrects) == (COMMENT, "design")

    run_architect(world)

    role, text, _ = world.agents.calls[-1]
    assert role == "architect"
    assert quote("Change a.py.") in text and quote(COMMENT) in text
    assert correction("design", 1) in text
    assert_waits(world)

    say(monkeypatch, "Use c.py.")
    assert command("answer", "1", *start)[0] == 0
    run_architect(world)
    assert correction("design", 2) in world.agents.calls[-1][1]
    assert_waits(world)


def test_a_comment_to_the_analyst(
    waiting: Task,
    world: World,
    command: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    say(monkeypatch, COMMENT)

    assert command("answer", "1", "--from", "analyze")[0] == 0
    assert world.task().design is None
    world.agents.add("analyst", summary=NEW_SPEC)
    world.steps(1)

    role, text, _ = world.agents.calls[-1]
    assert role == "analyst"
    assert quote("Zero is valid.") in text and quote(COMMENT) in text
    assert correction("specification", 1) in text
    assert "Change a.py." not in text

    run_architect(world)
    text = world.agents.calls[-1][1]
    assert quote("One is valid.") in text and "Change a.py." not in text
    assert_waits(world)


def test_a_comment_to_a_missing_analyst_reaches_the_architect(
    world: World, command: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.save_config(analyst=None)
    world.save_config_with(approve_plan=True)
    world.add()
    world.steps(1)
    run_architect(world)
    say(monkeypatch, COMMENT)

    assert command("answer", "1", "--from", "analyze")[0] == 0
    world.steps(1)
    run_architect(world)

    text = world.agents.calls[-1][1]
    assert quote(COMMENT) in text and "Change b.py." not in text
    assert_waits(world)


@pytest.mark.parametrize("start", [(), ("--from", "design")])
def test_retry_writes_the_design_again(
    waiting: Task, world: World, command: Owner, start: tuple[str, ...]
) -> None:
    assert command("retry", "1", *start)[0] == 0
    task = world.task()
    assert (task.state, task.spec, task.design, task.owner_history) == (
        "design",
        "Zero is valid.",
        None,
        (),
    )

    run_architect(world)

    assert "Change a.py." not in world.agents.calls[-1][1]
    assert_waits(world)


def test_retry_from_analyze_drops_both_texts(
    waiting: Task, world: World, command: Owner
) -> None:
    assert command("retry", "1", "--from", "analyze")[0] == 0
    task = world.task()
    assert (task.state, task.spec, task.design, task.owner_history) == (
        "analyze",
        None,
        None,
        (),
    )

    world.agents.add("analyst", summary=NEW_SPEC)
    world.steps(1)
    run_architect(world)
    assert_waits(world)


@pytest.mark.parametrize("name", ["retry", "answer"])
@pytest.mark.parametrize("step", ["implement", "check", "review", "publish"])
def test_no_start_after_the_design_while_the_plan_waits(
    waiting: Task,
    world: World,
    command: Owner,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    step: str,
) -> None:
    before = saved(world)
    say(monkeypatch, COMMENT)

    code, output = command(name, "1", "--from", step)

    assert code == 1 and "waits for approval" in output and "`approve 1`" in output
    assert saved(world) == before


def test_approve_takes_no_text_and_an_empty_answer_changes_nothing(
    waiting: Task,
    world: World,
    command: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = saved(world)

    with pytest.raises(SystemExit) as refused:
        command("approve", "1", "Use b.py.")
    assert refused.value.code == 2
    say(monkeypatch, " \n")
    assert command("answer", "1")[0] == 1

    assert saved(world) == before


def assert_no_approval(world: World, command: Owner) -> None:
    before = saved(world)

    code, output = command("approve", "1")

    assert code == 1 and "task 1 has no plan that waits for approval" in output
    assert saved(world) == before


def test_no_approval_after_unusable_answers(asks: World, command: Owner) -> None:
    asks.add()
    asks.agents.add("analyst", summary=SPEC)
    for _ in range(3):
        asks.agents.add("architect", summary="No JSON.")
    asks.steps(4)
    assert asks.task().state == "needs_owner"

    assert_no_approval(asks, command)


def test_no_approval_of_the_old_design_after_a_failed_correction(
    waiting: Task,
    world: World,
    command: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    say(monkeypatch, COMMENT)
    assert command("answer", "1")[0] == 0
    # The architect has not run yet.
    assert_no_approval(world, command)
    for _ in range(3):
        world.agents.add("architect", summary="No JSON.")
    world.steps(3)
    assert (world.task().state, world.task().design) == ("needs_owner", "Change a.py.")
    # No failed run makes the comment done.
    for _, text, _ in world.agents.calls[-3:]:
        assert round_headings(text) == ["Round 1 of 1"]

    assert_no_approval(world, command)


def test_no_approval_of_a_finished_task_or_an_unknown_one(
    waiting: Task, world: World, command: Owner
) -> None:
    assert command("cancel", "1")[0] == 0

    assert_no_approval(world, command)
    code, output = command("approve", "9")
    assert code == 1 and "no task 9" in output


def test_no_approval_of_a_task_with_a_pull(world: World, command: Owner) -> None:
    needs_owner_with_a_pull(world)

    assert_no_approval(world, command)


def test_another_task_runs_while_a_plan_waits(
    waiting: Task, world: World, command: Owner
) -> None:
    world.add()
    world.agents.add("analyst", summary=SPEC)
    world.steps(1)
    assert world.task(2).state == "design"

    assert command("approve", "1")[0] == 0

    # The started task keeps its turn.
    run_architect(world)
    assert world.task(2).waits_approval and world.task().state == "implement"
    world.agents.add("engineer")
    world.steps(1)
    assert world.task().state == "check"


def test_the_engineer_starts_from_the_new_base(
    waiting: Task, world: World, command: Owner
) -> None:
    world.github.move_base()
    assert command("approve", "1")[0] == 0

    world.agents.add("engineer")
    world.steps(1)

    task = world.task()
    assert task.head_sha is not None and task.base_sha == world.github.base
    assert git(world.root, "rev-parse", f"{task.head_sha}^") == world.github.base
    assert PLAN in world.agents.calls[-1][1]
    assert roles_run(world) == ["analyst", "architect", "engineer"]


def test_returns_after_the_approval_need_no_new_one(
    waiting: Task, world: World, command: Owner
) -> None:
    assert command("approve", "1")[0] == 0

    world.agents.add("engineer")
    world.agents.add("check", "failed", "test_zero failed")
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=CHANGES)
    world.agents.add("engineer")
    world.steps(6)

    assert roles_run(world)[-1] == "engineer"
    assert world.task().state == "check"
    waits = [e for e in world.store.timeline(1) if e.step == "needs_owner"]
    assert len(waits) == 1


def test_the_wait_sends_the_usual_message(
    inbox: Callable[[], list[str]], asks: World
) -> None:
    asks.add()
    asks.agents.plan()
    asks.steps(2)

    assert inbox() == ["needs_owner: task 1. Look: show 1"]


def test_a_failed_message_leaves_the_wait_and_the_loop(asks: World) -> None:
    save_notify(asks, ["false"])
    asks.add()
    asks.add()
    asks.agents.plan()
    asks.steps(2)
    assert asks.task().waits_approval

    asks.agents.add("analyst", summary=SPEC)
    asks.steps(1)

    assert asks.task(2).state == "design"


def test_the_wait_counts_as_wait_for_the_maintainer(
    asks: World, clocked: Callable[..., str]
) -> None:
    asks.add()
    asks.agents.plan()
    asks.steps(2)
    asks.clock.time += timedelta(hours=1)
    clocked("approve", "1")
    asks.clock.time += timedelta(minutes=10)
    asks.agents.good()
    asks.steps(4)
    assert asks.task().state == "merged"

    assert " | queue | implement | approve | 0:10:00\n" in clocked("timeline", "1")
    stats = clocked("stats")
    assert "- wait for the maintainer: median 1 h 0 min 0 s," in stats
    assert "- wait for a turn: median 10 min 0 s," in stats


def test_delayed_approval_does_not_approve_a_new_plan(
    waiting: Task,
    world: World,
    command: Owner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save = SqliteStore.send_back
    later: list[Task] = []

    def delayed(*args: Any, **kwargs: Any) -> bool:
        # A comment and a run come first. A new plan waits.
        monkeypatch.setattr(SqliteStore, "send_back", save)
        say(monkeypatch, COMMENT)
        assert command("answer", "1")[0] == 0
        run_architect(world)
        later.append(world.task())
        return save(*args, **kwargs)

    monkeypatch.setattr(SqliteStore, "send_back", delayed)

    code, output = command("approve", "1")

    assert code == 1 and "task 1 changed meanwhile" in output
    [new] = later
    assert new.waits_approval and world.task() == new


@pytest.mark.parametrize("name", ["retry", "answer"])
def test_delayed_restart_does_not_drop_a_new_plan(
    waiting: Task,
    world: World,
    command: Owner,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    later: list[Task] = []

    def replan() -> None:
        say(monkeypatch, COMMENT)
        assert command("answer", "1")[0] == 0
        run_architect(world)
        later.append(world.task())

    after_the_first_read(monkeypatch, replan)
    say(monkeypatch, "An older comment.")

    code, output = command(name, "1")

    assert code == 1 and "task 1 changed meanwhile" in output
    [new] = later
    assert new.waits_approval and world.task() == new


@pytest.mark.parametrize("name", ["retry", "answer"])
def test_restart_of_a_design_in_work_keeps_the_plan_that_comes(
    asks: World, command: Owner, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    asks.add()
    asks.agents.plan()
    asks.steps(1)
    later: list[Task] = []

    def finish() -> None:
        asks.steps(1)
        later.append(asks.task())

    after_the_first_read(monkeypatch, finish)
    say(monkeypatch, COMMENT)

    code, output = command(name, "1")

    assert code == 1 and "does not wait for a decision" in output
    [new] = later
    assert new.waits_approval and asks.task() == new


def test_cancel_during_the_design_wins(asks: World) -> None:
    asks.add()
    asks.agents.plan()
    asks.steps(1)
    asks.agents.during = asks.cancel
    asks.steps(1)

    task = asks.task()
    assert (task.state, task.plan_ready, task.design) == ("cancelled", False, None)
    assert all(event.step != "needs_owner" for event in asks.store.timeline(1))


# The rounds of feedback after a corrected plan


def prompts(world: World, calls: int) -> list[str]:
    """The inputs of the last runs, the oldest first."""
    return [text for _, text, _ in world.agents.calls[-calls:]]


def comment(
    command: Owner, monkeypatch: pytest.MonkeyPatch, text: str, *args: str
) -> None:
    say(monkeypatch, text)
    code, output = command("answer", "1", *args)
    assert code == 0, output


def assert_all_done(inputs: list[str], rounds: int) -> None:
    expected = [f"Round {n} of {rounds}, done" for n in range(1, rounds + 1)]
    for text in inputs:
        assert round_headings(text) == expected


def approve_and_build(world: World, command: Owner) -> list[str]:
    """The inputs of the engineer and of the reviewer."""
    assert command("approve", "1")[0] == 0
    world.agents.good()
    world.steps(3)
    return [
        text for role, text, _ in world.agents.calls if role in ("engineer", "reviewer")
    ]


def test_no_finished_comment_is_carried_out_again(
    waiting: Task, world: World, command: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    comment(command, monkeypatch, "Remove point 3.")
    run_architect(world)
    [first] = prompts(world, 1)
    assert round_headings(first) == ["Round 1 of 1"]
    comment(command, monkeypatch, "Rename a.")
    world.agents.add("architect", summary="No JSON.")
    world.steps(1)
    run_architect(world)
    failed, second = prompts(world, 2)
    # The failed run changes nothing about what is done.
    assert failed == second
    assert round_headings(second) == ["Round 1 of 2, done", "Round 2 of 2, open"]
    assert "Change only what the open rounds require" in second

    engineer, reviewer = approve_and_build(world, command)

    assert_all_done([engineer, reviewer], 2)
    for text in (engineer, reviewer):
        assert quote("Change b.py.") in text and quote("Remove point 3.") in text
        assert "Do not carry them out again." in text
    assert "is not a finding because of that round" in reviewer


def test_an_answer_before_the_comment_is_done_with_it(
    asks: World, command: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    asks.add()
    asks.agents.add("analyst", summary=QUESTIONS)
    asks.steps(1)
    note = asks.task().note
    assert note
    comment(command, monkeypatch, "The first one.")
    asks.agents.plan()
    asks.steps(2)
    # An answer alone is no comment on a plan, so nothing is done.
    for text in prompts(asks, 2):
        assert round_headings(text) == ["Round 1 of 1"]
    comment(command, monkeypatch, COMMENT)
    run_architect(asks)

    for text in approve_and_build(asks, command):
        assert_all_done([text], 2)
        assert f"{quote(note)}\n\nThe words of the maintainer:" in text
        assert f"The words of the maintainer:\n\n{quote('The first one.')}" in text


def test_retry_opens_the_comment_of_the_dropped_design(
    waiting: Task, world: World, command: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    comment(command, monkeypatch, COMMENT)
    run_architect(world)

    assert command("retry", "1")[0] == 0
    run_architect(world)

    [again] = prompts(world, 1)
    assert round_headings(again) == ["Round 1 of 1"]
    assert quote(COMMENT) in again and "Change b.py." not in again
    assert_all_done(approve_and_build(world, command), 1)


@pytest.mark.parametrize("analyst", ["analyst", None])
def test_a_comment_from_analyze_is_done_after_the_new_plan(
    world: World,
    command: Owner,
    monkeypatch: pytest.MonkeyPatch,
    analyst: str | None,
) -> None:
    world.save_config(analyst=analyst)
    world.save_config_with(approve_plan=True)
    world.add()
    if analyst:
        world.agents.add("analyst", summary=SPEC)
        world.steps(1)
    else:
        world.steps(1)  # The step analyze has no role.
    run_architect(world)
    comment(command, monkeypatch, COMMENT, "--from", "analyze")
    if analyst:
        world.agents.add("analyst", summary=NEW_SPEC)
    world.steps(1)
    run_architect(world)

    [architect] = prompts(world, 1)
    assert "Change b.py." not in architect
    if analyst:
        assert quote("One is valid.") in architect
        assert_all_done([architect], 1)
        assert "which is the specification above" in architect
    else:
        assert round_headings(architect) == ["Round 1 of 1"]
    assert_all_done(approve_and_build(world, command), 1)


def test_a_comment_on_a_removed_design_stays_open(
    waiting: Task, world: World, command: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.save_config(architect=None)
    world.save_config_with(max_attempts=1)
    world.restart()
    comment(command, monkeypatch, COMMENT)
    # A comment on a plan also without its planner: a new design can work it in.
    assert world.task().owner_history[0].corrects == "design"
    world.steps(1)  # The step design has no role.
    world.agents.add("engineer")
    world.agents.add("check", "failed", "test_zero failed")
    world.steps(2)
    [engineer] = [text for role, text, _ in world.agents.calls if role == "engineer"]
    assert round_headings(engineer) == ["Round 1 of 1"]

    assert command("retry", "1", "--from", "analyze")[0] == 0
    world.agents.add("analyst", summary=NEW_SPEC)
    world.steps(2)
    world.agents.good()
    world.steps(3)

    engineer, _, reviewer = prompts(world, 3)
    # The new specification is not about this comment, and no design has it.
    for text in (engineer, reviewer):
        assert round_headings(text) == ["Round 1 of 1"]
        assert quote(COMMENT) in text


def test_a_send_back_after_the_corrected_plan_is_open(
    world: World, command: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.save_config(reviewer=None)
    world.save_config_with(approve_plan=True)
    world.restart()
    world.add()
    world.agents.plan()
    world.steps(2)
    comment(command, monkeypatch, COMMENT)
    run_architect(world)
    assert command("approve", "1")[0] == 0
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(3)
    assert (world.task().state, world.task().pull) == ("waits_merge", 1)
    world.save_config_with(reviewer="reviewer")
    world.restart()
    use_github(world, monkeypatch)

    say(monkeypatch, "Use a table.")
    assert command("send-back", "1")[0] == 0
    world.agents.good()
    world.steps(3)

    engineer, _, reviewer = prompts(world, 3)
    for text in (engineer, reviewer):
        assert round_headings(text) == [
            "Round 1 of 2, done",
            "Round 2 of 2, open, on PR #1",
        ]
        assert "Open rounds count more than the task, the plan" in text
    assert "do what the maintainer asks in the open rounds of" in engineer
    assert "direction of the feedback that counts by these rules" in reviewer


EMPTY_INPUT = "Accept empty input too."


@pytest.mark.parametrize(
    ("first", "second", "spec", "design"),
    [
        (
            "Use b.py, not a.py.",
            EMPTY_INPUT,
            "One is valid. Empty input is valid.",
            "Change b.py to accept empty input.",
        ),
        ("Use b.py.", "Drop b.py.", "One is valid. b.py is dropped.", "Change a.py."),
    ],
    ids=["other points", "the same point"],
)
def test_a_comment_on_a_dropped_design_stays_open(
    waiting: Task,
    world: World,
    command: Owner,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
    second: str,
    spec: str,
    design: str,
) -> None:
    comment(command, monkeypatch, first)
    run_architect(world)
    comment(command, monkeypatch, second, "--from", "analyze")
    answer = {"status": "ready", "spec": spec, "questions": []}
    world.agents.add("analyst", summary=json.dumps(answer))
    world.steps(1)
    # A new start of the loop reads what is done from the queue.
    world.store = SqliteStore(world.store.path, world.clock)
    world.restart()
    world.agents.add("architect", summary="No JSON.")
    world.steps(1)
    answer = {"status": "ready", "design": design, "problems": []}
    world.agents.add("architect", summary=json.dumps(answer))
    world.steps(1)

    failed, architect = prompts(world, 2)
    # The failed run changes nothing about what is done.
    assert failed == architect
    assert round_headings(architect) == ["Round 1 of 2, open", "Round 2 of 2, done"]
    assert quote(first) in architect and quote(second) in architect
    assert quote(spec) in architect and "Change b.py." not in architect
    assert "which is the specification above" in architect
    assert "Where two rounds conflict, the later round counts, also if" in architect

    for text in approve_and_build(world, command):
        assert_all_done([text], 2)
        assert quote(spec) in text and quote(design) in text
        assert "Do not carry them out again." in text


def test_a_comment_with_only_a_design_saved_is_done_with_the_specification(
    world: World, command: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.save_config(analyst=None)
    world.save_config_with(approve_plan=True)
    world.restart()
    world.add()
    world.steps(1)  # The step analyze has no role.
    run_architect(world)
    world.save_config()
    world.save_config_with(approve_plan=True)
    world.restart()
    comment(command, monkeypatch, COMMENT, "--from", "analyze")
    world.agents.add("analyst", summary=NEW_SPEC)
    world.steps(1)
    run_architect(world)

    [architect] = prompts(world, 1)
    assert_all_done([architect], 1)
    assert "Change b.py." not in architect
