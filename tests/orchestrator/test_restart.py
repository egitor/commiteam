"""Whole loop: restart, retry, answer and cancel of a task (restart.py)."""

import io
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any, Literal

import pytest

from commiteam.orchestrator import (
    agent_input,
    restart,
    show,
)
from commiteam.orchestrator.__main__ import _cancel, _retry, main
from commiteam.orchestrator.store import (
    OwnerFeedback,
    SqliteStore,
    State,
    Task,
)
from commiteam.runner.artifact import Status

from .world import (
    APPROVE,
    BAD_SPEC,
    CHANGES,
    DESIGN,
    PLAN,
    QUESTIONS,
    SAVED,
    SPEC,
    START,
    STEP_ROLES,
    Crash,
    World,
    assert_nothing_published,
    check_forward,
    code_roles,
    conflicted,
    deleted_and_changed,
    git,
    needs_owner_with_a_pull,
    quote,
    raising,
    round_headings,
    say,
    use_github,
)


@pytest.fixture
def failed_checks(world: World) -> Task:
    world.store.add("Add zero", "Support zero.", issue=9)
    world.agents.plan()
    world.steps(2)
    for _ in range(3):
        world.agents.add("engineer")
        world.agents.add("check", "failed", "test_zero failed")
    world.steps(6)
    task = world.task()
    assert (task.state, task.attempt) == ("needs_owner", 3)
    assert task.resume == "implement"
    assert task.note is not None
    assert "No attempts left (3 of 3)" in task.note and "test_zero" in task.note
    assert not world.loop.step()
    assert_nothing_published(world)
    return task


def test_timeline_of_returns_and_waits(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.save_config_with(max_attempts=2)
    world.add()
    world.agents.plan()
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=CHANGES)
    world.agents.add("engineer", "limit", "Out of time")
    deadline = START + timedelta(minutes=30)
    world.agents.resets_at = deadline
    for minute in (5, 8, 12, 16, 19, 21):
        world.clock.time = START + timedelta(minutes=minute)
        world.steps(1)

    world.store = SqliteStore(world.store.path, world.clock)
    world.restart()
    world.clock.time = START + timedelta(minutes=29)
    paused = world.store.timeline(1)
    assert not world.loop.step()
    assert world.store.timeline(1) == paused
    world.agents.resets_at = None
    world.agents.add("engineer")
    world.agents.add("check", "failed", "Zero is still lost.")
    world.clock.time = START + timedelta(minutes=33)
    world.steps(1)
    world.clock.time = START + timedelta(minutes=44)
    world.steps(1)
    world.clock.time = START + timedelta(minutes=55)
    _retry(world.config_file, world.store, world.loop.config.workflow, 1)
    world.agents.add("engineer")
    world.clock.time = START + timedelta(hours=1)
    world.steps(1)

    history = SqliteStore(world.store.path, world.clock).timeline(1)
    assert [(e.at, e.kind, e.step, e.cause, e.retry_at) for e in history] == [
        (START + timedelta(minutes=minute), kind, step, cause, retry_at)
        for minute, kind, step, cause, retry_at in [
            (0, "queue", "analyze", "added", None),
            (5, "work", "analyze", "dispatched", None),
            (6, "queue", "design", "done", None),
            (8, "work", "design", "dispatched", None),
            (9, "queue", "implement", "done", None),
            (12, "work", "implement", "dispatched", None),
            (13, "queue", "check", "done", None),
            (16, "work", "check", "dispatched", None),
            (17, "queue", "review", "done", None),
            (19, "work", "review", "dispatched", None),
            (20, "queue", "implement", "changes_requested", None),
            (21, "work", "implement", "dispatched", None),
            (22, "limit", "implement", "limit", deadline),
            (33, "work", "implement", "dispatched", None),
            (34, "queue", "check", "done", None),
            (44, "work", "check", "dispatched", None),
            (45, "no_attempts", "needs_owner", "check_failed", None),
            (55, "queue", "implement", "retry", None),
            (60, "work", "implement", "dispatched", None),
            (61, "queue", "check", "done", None),
        ]
    ]
    assert history[10].note and "zero is lost" in history[10].note
    assert history[16].note and "Zero is still lost." in history[16].note
    code, report = command("timeline", "1")
    assert code == 0
    assert "2026-12-14 09:22:00 | limit | implement | limit | 0:11:00" in report
    assert "retry at 2026-12-14 09:30:00 | Subscription limit: Out of time" in report
    assert report.endswith("2026-12-14 10:01:00 | queue | check | done | open\n")


def test_timeline_of_same_step_failure_and_manual_merge(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.save_config(reviewer=None)
    world.add()
    world.agents.add("analyst", summary=SPEC)
    world.agents.add("architect", summary="No JSON.")
    world.agents.add("architect", summary=DESIGN)
    world.agents.add("engineer", "error", "Could\nnot\tstart.\x07")
    world.steps(4)
    history = world.store.timeline(1)
    assert [(e.kind, e.step, e.cause) for e in history[2:]] == [
        ("queue", "design", "done"),
        ("work", "design", "dispatched"),
        ("queue", "design", "no_result"),
        ("work", "design", "dispatched"),
        ("queue", "implement", "done"),
        ("work", "implement", "dispatched"),
        ("failure", "implement", "failure"),
    ]
    assert history[-1].retry_at == START + timedelta(minutes=34)
    code, report = command("timeline", "1")
    assert code == 0
    assert report.splitlines()[-1].endswith(" | Failure: Could not start.")
    world.clock.time = START + timedelta(minutes=37)
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(3)
    world.loop.refresh()
    published = world.store.timeline(1)[len(history) :]
    assert [(e.kind, e.step) for e in published] == [
        ("work", "implement"),
        ("queue", "check"),
        ("work", "check"),
        ("queue", "publish"),
        ("work", "publish"),
        ("manual_merge", "waits_merge"),
    ]
    assert published[0].at == START + timedelta(minutes=37)
    world.clock.time = START + timedelta(minutes=41)
    world.loop.send_back(world.task(), "More cases, please.")
    world.agents.add("engineer", "limit")
    world.steps(1)
    world.clock.time = START + timedelta(minutes=45)
    _cancel(world.store, 1)
    world.clock.time = START + timedelta(minutes=50)
    world.github.pulls[1]["state"] = "merged"
    world.loop.refresh()
    history = world.store.timeline(1)
    assert [(e.at, e.kind, e.step, e.cause) for e in history[-5:]] == [
        (START + timedelta(minutes=minute), kind, step, cause)
        for minute, kind, step, cause in [
            (41, "queue", "implement", "send_back"),
            (41, "work", "implement", "dispatched"),
            (42, "limit", "implement", "limit"),
            (45, "finished", "cancelled", "cancelled"),
            (50, "finished", "merged", "merged"),
        ]
    ]
    assert history[-1].note and "cancelled, but the PR was merged" in history[-1].note


@pytest.mark.parametrize("how", ["retry", "answer"])
def test_resume_after_failed_checks(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    stopped = failed_checks
    assert stopped.head_sha is not None
    answer = "Keep the branch and fix the zero case."
    monkeypatch.setattr("sys.stdin", io.StringIO(answer))
    assert command(how, "1") == (
        0,
        "Task 1 goes on from the step implement. It keeps the specification, "
        f"the design and the branch agent/run-7 at {stopped.head_sha[:12]}. "
        "Failed attempts start from zero.\n",
    )
    world.store = SqliteStore(world.store.path, world.clock)
    world.restart()
    task = world.task()
    assert (task.state, task.attempt, task.resume) == ("implement", 0, None)
    assert (task.note, task.not_before) == (None, None)
    assert task.waits_turn
    for field in ("spec", "design", "branch", "head_sha", "base_sha", "feedback"):
        assert getattr(task, field) == getattr(stopped, field)
    history = stopped.owner_history
    if how == "answer":
        history += (OwnerFeedback(text=answer, note=stopped.note),)
    assert task.owner_history == history

    calls = len(world.agents.calls)
    world.agents.good()
    world.steps(4)
    assert world.task().state == "merged"
    resumed = world.agents.calls[calls:]
    assert [role for role, _, _ in resumed] == ["engineer", "check", "reviewer"]
    _, prompt, branch = resumed[0]
    run = world.store.runs(START, world.clock.time + timedelta(seconds=1))[calls]
    assert branch == stopped.branch and run.artifact.input_sha == stopped.head_sha
    assert PLAN in prompt and stopped.feedback and quote(stopped.feedback) in prompt
    if how == "answer":
        assert f"{agent_input.NOTE_INTRO}\n\n{quote(stopped.note or '')}" in prompt
        assert f"The words of the maintainer:\n\n> {answer}" in prompt
    else:
        assert answer not in prompt and agent_input.NOTE_INTRO not in prompt


@pytest.mark.parametrize(("step", "how"), [("design", "retry"), ("analyze", "answer")])
def test_restart_from_the_plan(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    how: str,
) -> None:
    previous = OwnerFeedback(text="Keep zero valid.")
    assert world.store.update(failed_checks, add_feedback=previous)
    stopped = world.task()
    count = world.runs()
    calls = len(world.agents.calls)
    answer = "Start with the zero example."
    monkeypatch.setattr("sys.stdin", io.StringIO(answer))
    note = ""
    if step == "analyze":
        note = (
            "The analyst gets its earlier specification with your answer, and the "
            "corrected specification replaces it. The earlier design is dropped. "
        )
    assert command(how, "1", "--from", step) == (
        0,
        f"Task 1 starts again from the step {step}. It keeps the specification. "
        f"{note}Failed attempts start from zero.\n",
    )
    task = world.task()
    assert (task.state, task.attempt, task.resume) == (step, 0, None)
    assert (task.id, task.issue, task.title, task.text) == (
        stopped.id,
        stopped.issue,
        stopped.title,
        stopped.text,
    )
    assert (task.design, task.branch, task.head_sha, task.base_sha) == (None,) * 4
    assert task.base_moves == () and task.feedback is None
    assert world.runs() == count
    if step == "analyze":
        assert task.fresh and task.spec == stopped.spec
        assert task.owner_history == (
            previous,
            OwnerFeedback(text=answer, note=stopped.note, corrects="analyze"),
        )
        world.agents.add("analyst", summary=SPEC)
        world.steps(1)
        role, prompt, _ = world.agents.calls[calls]
        assert role == "analyst" and "Design, written by" not in prompt
        assert stopped.spec and quote(stopped.spec) in prompt
        assert f"The words of the maintainer:\n\n> {answer}" in prompt
        assert prompt.index(previous.text) < prompt.index(answer)
    else:
        assert task.spec == stopped.spec and task.owner_history == (previous,)
    world.agents.add("architect", summary=DESIGN)
    world.agents.add("engineer")
    world.steps(2)
    (_, prompt, _), (role, _, branch) = world.agents.calls[-2:]
    assert (
        stopped.spec and stopped.spec in prompt and "Design, written by" not in prompt
    )
    assert (role, branch) == ("engineer", "commiteam/main")
    assert (
        stopped.branch
        and git(world.root, "rev-parse", stopped.branch) == stopped.head_sha
    )


OLD_SPEC, NEW_SPEC = "Zero is valid.", "Zero and one are valid."
OLD_DESIGN, NEW_DESIGN = "Change a.py.", "Change b.py."
NEW_SPEC_ANSWER = json.dumps({"status": "ready", "spec": NEW_SPEC, "questions": []})
NEW_DESIGN_ANSWER = json.dumps(
    {"status": "ready", "design": NEW_DESIGN, "problems": []}
)
COMMENT = "Point 3 is wrong, keep the queue format"
CORRECTION = "# Correction of your earlier"


def answer_with(
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    *args: str,
) -> str:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))
    code, output = command("answer", "1", *args)
    assert code == 0, output
    return output


def correction(name: str, number: int, required: str = "the feedback requires") -> str:
    # Written out here: the promise is what the role reads, not the template.
    return (
        f"\n\n# Correction of your earlier {name}, from the platform\n\n"
        f"The {name} above is your own earlier text. The maintainer read it and "
        f"commented on it in round {number} of the feedback above. If there are later "
        f"rounds, they count too. Change only what {required} and keep all "
        f"other parts as they are. Return the whole corrected {name} in your usual "
        "answer, not only the changes: it replaces the earlier one. If you cannot do "
        "this, your other usual answer is still possible."
    )


def test_answer_gives_the_architect_its_design(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = answer_with(command, monkeypatch, COMMENT, "--from", "design")

    assert output == (
        "Task 1 starts again from the step design. It keeps the specification and "
        "the design. The architect gets its earlier design with your answer, and the "
        "corrected design replaces it. Failed attempts start from zero.\n"
    )
    task = world.task()
    assert (task.state, task.attempt, task.waits_turn) == ("design", 0, True)
    assert (task.spec, task.design) == (OLD_SPEC, OLD_DESIGN)
    assert (task.branch, task.head_sha, task.feedback) == (None, None, None)
    assert failed_checks.branch
    assert git(world.root, "rev-parse", failed_checks.branch) == failed_checks.head_sha

    assert show.EARLIER_TEXT in command("show", "1")[1]
    world.agents.add("architect", summary=NEW_DESIGN_ANSWER)
    world.agents.add("engineer")
    world.steps(2)
    assert show.EARLIER_TEXT not in command("show", "1")[1]

    (role, prompt, _), (_, engineer, _) = world.agents.calls[-2:]
    assert role == "architect" and PLAN in prompt and quote(COMMENT) in prompt
    assert prompt.endswith(correction("design", 1))
    assert NEW_DESIGN in engineer and OLD_DESIGN not in engineer
    assert CORRECTION not in engineer and quote(COMMENT) in engineer

    # A second correction is about the new text and names the new comment.
    world.agents.add("check", "failed", "test_zero failed")
    for _ in range(2):
        world.agents.add("engineer")
        world.agents.add("check", "failed", "test_zero failed")
    world.steps(5)
    assert world.task().state == "needs_owner"
    answer_with(command, monkeypatch, "Now point 4.", "--from", "design")
    world.agents.add("architect", summary=DESIGN)
    world.steps(1)

    prompt = world.agents.calls[-1][1]
    assert quote(NEW_DESIGN) in prompt and OLD_DESIGN not in prompt
    # The first comment is done, so it asks for no change any more.
    required = "the open rounds require by the rules of the feedback above"
    assert prompt.endswith(correction("design", 2, required))


def test_answer_gives_the_analyst_its_specification(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer_with(command, monkeypatch, COMMENT, "--from", "analyze")
    assert (world.task().spec, world.task().design) == (OLD_SPEC, None)

    world.agents.add("analyst", summary=NEW_SPEC_ANSWER)
    world.agents.add("architect", summary=NEW_DESIGN_ANSWER)
    world.agents.add("engineer")
    world.steps(3)

    analyst, architect, engineer = [call[1] for call in world.agents.calls[-3:]]
    assert quote(OLD_SPEC) in analyst and quote(COMMENT) in analyst
    assert OLD_DESIGN not in analyst and analyst.endswith(
        correction("specification", 1)
    )
    assert quote(NEW_SPEC) in architect
    assert OLD_SPEC not in architect and OLD_DESIGN not in architect
    assert CORRECTION not in architect
    assert quote(NEW_SPEC) in engineer and quote(NEW_DESIGN) in engineer
    assert CORRECTION not in engineer


def waits_at(world: World, step: str) -> None:
    """A task whose planner of this step used up its attempts and saved no text."""
    world.add()
    if step == "design":
        world.agents.add("analyst", summary=SPEC)
        world.steps(1)
    for _ in range(3):
        world.agents.add(STEP_ROLES[step], summary="No JSON.")
    world.steps(3)
    assert world.task().state == "needs_owner"


@pytest.mark.parametrize("step", ["analyze", "design"])
def test_answer_without_a_saved_text_starts_from_zero(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    waits_at(world, step)

    output = answer_with(command, monkeypatch, COMMENT, "--from", step)

    assert "gets its earlier" not in output
    world.agents.add(STEP_ROLES[step], summary="No JSON.")
    world.steps(1)
    prompt = world.agents.calls[-1][1]
    assert quote(COMMENT) in prompt and CORRECTION not in prompt


# "ok" is a run whose answer cannot be used.
@pytest.mark.parametrize("event", ["limit", "error", "ok", "crash"])
@pytest.mark.parametrize("step", ["analyze", "design"])
def test_repeated_correction_gets_the_same_input(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    event: Status | Literal["crash"],
) -> None:
    role = STEP_ROLES[step]
    answer_with(command, monkeypatch, COMMENT, "--from", step)
    calls = len(world.agents.calls)
    if event == "crash":
        world.agents.add(role)
        world.agents.during = raising(Crash())
        with pytest.raises(Crash):
            world.loop.step()
        world.agents.during = lambda: None
        world.restart()
    else:
        world.agents.add(role, event, "No JSON.")
        world.steps(1)
    assert world.task().attempt == (1 if event == "ok" else 0)
    world.clock.time += timedelta(hours=1)
    world.agents.add(role, summary="No JSON.")
    world.steps(1)

    first, second = [call[1] for call in world.agents.calls[calls:]]
    assert first == second and CORRECTION in second
    assert len(world.task().owner_history) == 1


@pytest.mark.parametrize("again", [(), ("--from", "analyze")])
def test_next_answer_goes_on_with_the_correction(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    again: tuple[str, ...],
) -> None:
    answer_with(command, monkeypatch, COMMENT, "--from", "analyze")
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)
    answer_with(command, monkeypatch, "The first one.", *again)
    world.agents.add("analyst", summary=NEW_SPEC_ANSWER)
    world.steps(1)

    prompt = world.agents.calls[-1][1]
    assert quote(OLD_SPEC) in prompt
    assert quote(COMMENT) in prompt and quote("The first one.") in prompt
    assert prompt.endswith(correction("specification", 1))
    assert round_headings(prompt) == ["Round 1 of 2", "Round 2 of 2"]

    world.agents.add("architect", summary=NEW_DESIGN_ANSWER)
    world.agents.add("engineer")
    world.steps(2)

    architect, engineer = [call[1] for call in world.agents.calls[-2:]]
    # The second answer has no mark, so only the design works it in.
    assert round_headings(architect) == ["Round 1 of 2, done", "Round 2 of 2, open"]
    assert round_headings(engineer) == ["Round 1 of 2, done", "Round 2 of 2, done"]


def test_correction_after_a_refusal_names_its_own_round(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer_with(command, monkeypatch, "Look again.", "--from", "design")
    world.agents.add("architect", summary=BAD_SPEC)
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(2)
    # This answers a question. It asks for no correction.
    answer_with(command, monkeypatch, "The first one.")
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)
    assert CORRECTION not in world.agents.calls[-1][1]
    answer_with(command, monkeypatch, COMMENT, "--from", "analyze")
    world.agents.add("analyst", summary=NEW_SPEC_ANSWER)
    world.steps(1)

    prompt = world.agents.calls[-1][1]
    assert prompt.endswith(correction("specification", 3))


def test_answer_after_a_correction_is_open(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer_with(command, monkeypatch, COMMENT, "--from", "design")
    world.agents.add("architect", summary=NEW_DESIGN_ANSWER)
    for _ in range(3):
        world.agents.add("engineer")
        world.agents.add("check", "failed", "test_zero failed")
    world.steps(7)

    answer_with(command, monkeypatch, "Use tabs.", "--from", "implement")
    world.agents.add("engineer")
    world.steps(1)

    prompt = world.agents.calls[-1][1]
    assert round_headings(prompt) == ["Round 1 of 2, done", "Round 2 of 2, open"]
    assert "Open rounds count more than the task, the plan" in prompt


def test_delayed_answer_does_not_undo_a_later_one(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save = SqliteStore.send_back
    later: list[Task] = []

    def delayed(*args: Any, **kwargs: Any) -> bool:
        # Another command and a run come first. The task waits again, without a PR.
        monkeypatch.setattr(SqliteStore, "send_back", save)
        answer_with(command, monkeypatch, "Correct it.", "--from", "analyze")
        world.agents.add("analyst", summary=QUESTIONS)
        world.steps(1)
        later.append(world.task())
        return save(*args, **kwargs)

    monkeypatch.setattr(SqliteStore, "send_back", delayed)
    monkeypatch.setattr("sys.stdin", io.StringIO(COMMENT))

    code, output = command("answer", "1", "--from", "design")

    assert code == 1 and "task 1 changed meanwhile" in output
    [waiting] = later
    assert (waiting.state, waiting.design) == ("needs_owner", None)
    assert world.task() == waiting


@pytest.mark.parametrize("name", ["answer", "retry"])
@pytest.mark.parametrize("step", ["analyze", "design"])
def test_text_of_a_removed_role_is_told_to_be_dropped(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    name: str,
) -> None:
    role = STEP_ROLES[step]
    text = "specification" if step == "analyze" else "design"
    answer_with(command, monkeypatch, COMMENT, "--from", step)
    for _ in range(3):
        world.agents.add(role, summary="No JSON.")
    world.steps(3)
    without: dict[str, Any] = {role: None}
    world.save_config(**without)
    mark = f"will be dropped, no {role} is configured"

    shown = command("show", "1")[1]

    assert mark in shown and show.EARLIER_TEXT not in shown
    assert mark.capitalize() in command("show", "1", "--full")[1]
    monkeypatch.setattr("sys.stdin", io.StringIO("Go on."))
    code, output = command(name, "1")
    kept = "no earlier results" if step == "analyze" else "the specification"
    assert (code, output) == (
        0,
        f"Task 1 goes on from the step {step}. It keeps {kept}. The saved {text} will "
        f"be dropped: no {role} is configured. Failed attempts start from zero.\n",
    )
    assert mark in command("show", "1")[1]


@pytest.mark.parametrize("start", ["analyze", "design"])
def test_retry_from_a_planner_drops_the_correction(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    start: str,
) -> None:
    answer_with(command, monkeypatch, COMMENT, "--from", start)
    for _ in range(3):
        world.agents.add(STEP_ROLES[start], summary="No JSON.")
    world.steps(3)

    code, output = command("retry", "1", "--from", start)

    assert code == 0 and "gets its earlier" not in output
    world.agents.add(STEP_ROLES[start], summary="No JSON.")
    world.steps(1)
    prompt = world.agents.calls[-1][1]
    assert CORRECTION not in prompt and quote(COMMENT) in prompt
    assert OLD_DESIGN not in prompt
    assert (quote(OLD_SPEC) in prompt) == (start == "design")


@pytest.mark.parametrize("analyst", ["analyst", None])
def test_architect_refuses_during_a_correction(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    analyst: str | None,
) -> None:
    world.save_config(analyst=analyst)
    answer_with(command, monkeypatch, COMMENT, "--from", "design")
    world.agents.add("architect", summary=BAD_SPEC)
    world.steps(1)

    if analyst is None:  # The maintainer goes on with the correction.
        assert world.task().design == OLD_DESIGN
        answer_with(command, monkeypatch, "The criteria are in the task.")
        world.agents.add("architect", summary=NEW_DESIGN_ANSWER)
        world.steps(1)
        prompt = world.agents.calls[-1][1]
        assert quote(OLD_DESIGN) in prompt
        assert prompt.endswith(correction("design", 1))
        return
    assert (world.task().design, world.task().attempt) == (None, 1)
    world.agents.add("analyst", summary=NEW_SPEC_ANSWER)
    world.agents.add("architect", summary=NEW_DESIGN_ANSWER)
    world.steps(2)
    (_, analyst_input, _), (_, architect_input, _) = world.agents.calls[-2:]
    assert "No criteria." in analyst_input and CORRECTION not in analyst_input
    assert OLD_DESIGN not in architect_input
    assert CORRECTION not in architect_input
    # The comment was on the dropped design. Only a new design works it in.
    assert round_headings(analyst_input) == ["Round 1 of 1"]
    assert round_headings(architect_input) == ["Round 1 of 1"]
    assert quote(COMMENT) in architect_input
    assert agent_input.OWNER_RULE in architect_input
    world.agents.add("engineer")
    world.steps(1)
    assert round_headings(world.agents.calls[-1][1]) == ["Round 1 of 1, done"]


@pytest.mark.parametrize("removed", ["before", "after"])
@pytest.mark.parametrize("step", ["analyze", "design"])
def test_correction_of_a_role_that_is_not_configured(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    removed: str,
) -> None:
    role = STEP_ROLES[step]
    without: dict[str, Any] = {role: None}
    if removed == "before":
        world.save_config(**without)
    output = answer_with(command, monkeypatch, COMMENT, "--from", step)
    assert ("gets its earlier" in output) == (removed == "after")
    world.save_config(**without)
    calls = len(world.agents.calls)
    next_role = "architect" if step == "analyze" else "engineer"
    world.agents.add(next_role, summary=NEW_DESIGN_ANSWER)
    world.steps(2)

    [(called, prompt, _)] = world.agents.calls[calls:]
    assert called == next_role and quote(COMMENT) in prompt
    assert OLD_DESIGN not in prompt and CORRECTION not in prompt
    assert (quote(OLD_SPEC) in prompt) == (step == "design")


def test_repeated_answer_adds_no_second_comment(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer_with(command, monkeypatch, COMMENT, "--from", "design")
    accepted = world.task()
    monkeypatch.setattr("sys.stdin", io.StringIO(COMMENT))

    assert command("answer", "1", "--from", "design")[0] == 1
    assert world.task() == accepted and len(accepted.owner_history) == 1


def test_answer_from_analyze_without_planners(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.save_config(analyst=None, architect=None)
    answer = "Start again with the zero example."
    monkeypatch.setattr("sys.stdin", io.StringIO(answer))
    assert command("answer", "1", "--from", "analyze")[0] == 0
    task = world.task()
    assert task.fresh and task.state == "analyze"
    assert (task.spec, task.design, task.branch) == (None, None, None)
    # The answer is a comment on the saved plan, also while nobody can read it.
    entry = OwnerFeedback(text=answer, note=failed_checks.note, corrects="analyze")
    assert task.owner_history == (entry,)

    world.restart()
    calls = len(world.agents.calls)
    world.agents.add("engineer")
    world.steps(3)
    [(role, prompt, branch)] = world.agents.calls[calls:]
    assert (role, branch) == ("engineer", "commiteam/main")
    assert f"The words of the maintainer:\n\n{quote(answer)}" in prompt


def test_resumed_task_waits_for_the_task_in_work(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert world.add() == 2
    world.agents.plan()
    world.steps(2)
    in_work = world.task(2)
    monkeypatch.setattr("sys.stdin", io.StringIO("Fix the failing check."))
    assert command("answer", "1")[0] == 0
    assert world.store.current() == in_work
    world.agents.good()
    world.steps(4)
    assert world.task(2).state == "merged"
    assert world.store.current() == world.task()
    world.agents.add("engineer")
    world.steps(1)
    assert world.agents.calls[-1][2] == failed_checks.branch


@pytest.mark.parametrize("restart_code", [False, True])
def test_restart_after_an_unusable_review(
    world: World, command: Callable[..., tuple[int, str]], restart_code: bool
) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    for _ in range(3):
        world.agents.add("reviewer", summary="no json")
    world.steps(5)
    stopped = world.task()
    assert (stopped.state, stopped.attempt, stopped.resume) == (
        "needs_owner",
        3,
        "review",
    )
    assert_nothing_published(world)
    calls = len(world.agents.calls)
    if restart_code:
        assert command("retry", "1", "--from", "implement")[0] == 0
        assert world.task().branch is None
        world.agents.good()
        world.steps(3)
        assert [role for role, _, _ in world.agents.calls[calls:]] == [
            "engineer",
            "check",
            "reviewer",
        ]
        assert world.agents.calls[calls][2] == "commiteam/main"
        head = world.task().head_sha
        assert head != stopped.head_sha
        check, review = world.store.runs(
            START, world.clock.time + timedelta(seconds=1)
        )[-2:]
        assert check.artifact.input_sha == review.artifact.input_sha == head
    else:
        assert command("retry", "1")[0] == 0
        assert (world.task().state, world.task().attempt) == ("review", 0)
        world.agents.add("reviewer", summary=APPROVE)
        world.steps(1)
        [(role, _, branch)] = world.agents.calls[calls:]
        assert (role, branch) == ("reviewer", stopped.branch)
        review = world.store.runs(START, world.clock.time + timedelta(seconds=1))[-1]
        head = stopped.head_sha
        assert review.artifact.input_sha == head
    assert_nothing_published(world)
    world.steps(1)
    assert world.task().state == "merged"
    assert world.github.merges[0][:2] == (1, head)


def test_resume_when_no_code_was_saved(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.planned()
    for _ in range(3):
        world.agents.add("engineer", "failed", "No code.")
    world.steps(3)
    assert (world.task().resume, world.task().branch) == ("implement", None)
    code, output = command("retry", "1")
    assert code == 0 and "It keeps the specification and the design." in output
    world.agents.add("engineer")
    world.steps(1)
    role, prompt, branch = world.agents.calls[-1]
    assert (role, branch) == ("engineer", "commiteam/main")
    assert PLAN in prompt and "No code." in prompt


@pytest.mark.parametrize("step", ["check", "review"])
def test_restarted_validation_drops_old_proof_on_the_same_head(
    world: World, command: Callable[..., tuple[int, str]], step: str
) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    approved = world.task()
    base = world.github.base
    world.github.base = git(world.root, "commit-tree", "main^{tree}", "-m", "new root")
    world.steps(1)
    assert (world.task().state, world.task().resume) == ("needs_owner", "publish")
    world.github.base = base
    assert command("retry", "1", "--from", step)[0] == 0
    assert world.runs() == 5
    assert world.task().head_sha == approved.head_sha
    world.store = SqliteStore(world.store.path, world.clock)
    world.restart()
    if step == "check":
        world.save_config_with(check_command="make other-check")
        world.agents.add("check")
        world.agents.add("reviewer", summary=APPROVE)
        world.steps(2)
        world.save_config_with(check_command="make check")
    else:
        world.save_config_with(reviewer=None)
        world.steps(1)
        world.save_config_with(reviewer="reviewer")
    assert world.task().state == "publish"
    world.steps(1)
    assert world.task().state == step
    assert_nothing_published(world)
    if step == "check":
        world.agents.add("check")
        world.steps(1)
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    assert world.task().state == "merged"
    assert world.github.merges[0][:2] == (1, approved.head_sha)


def test_invalid_restarts_keep_the_waiting_task(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for how, args, stdin, message in (
        ("retry", ("1", "--from", "review"), "", "Use `retry 1 --from check`."),
        ("retry", ("1", "--from", "publish"), "", "cannot start from publish"),
        ("answer", ("1",), " \n", "the answer is empty"),
        ("retry", ("9",), "", "no task 9"),
    ):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        code, output = command(how, *args)
        assert code == 1 and message in output
        assert world.store.tasks() == [failed_checks]
    with pytest.raises(SystemExit) as error:
        command("retry", "1", "--from", "nowhere")
    assert error.value.code == 2
    assert world.store.tasks() == [failed_checks]

    assert world.store.update(failed_checks, resume=None, spec=None, design=None)
    legacy = world.task()
    for selector in ((), ("--from", "design")):
        code, output = command("retry", "1", *selector)
        assert code == 1 and "does not record where it stopped" in output
        assert "`retry 1 --from analyze`" in output
        assert world.store.tasks() == [legacy]
    assert command("retry", "1", "--from", "analyze")[0] == 0


def test_restart_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        main(["retry", "--help"])
    assert error.value.code == 0
    output = capsys.readouterr().out
    assert "--from {analyze,design,implement,check,review,publish}" in output
    text = " ".join(output.split())
    assert (
        "check and review keep the saved commit, do not run the engineer and leave "
        "one attempt."
    ) in text
    assert "analyze, design and implement drop the results" in text

    with pytest.raises(SystemExit) as error:
        main(["answer", "--help"])
    assert error.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert (
        "analyze and design give the role its saved specification or design together "
        "with your answer, and the corrected text replaces it. Without a saved text "
        "the role starts from zero. analyze also drops the design. Both drop the "
        "results of later steps."
    ) in text


ONE_ATTEMPT = (
    "Only one attempt is left, the others count as used. So a failed check or a "
    "refusal of the reviewer brings the task back to you, as long as `max_attempts` "
    "is not raised.\n"
)


NOT_PASSED = "this commit has no passed run of the current check command."


OLD_PASS = (
    "this commit has a passed run of the current check command, but it does not "
    "count any more, because the task was started again after it."
)


CLOSED_PULL = "the PR of this task was closed without a merge"


OPEN_CONFLICT = "the last merge of the base has a conflict without a decision"


def roles_since(world: World, calls: int) -> list[str]:
    return [role for role, _, _ in world.agents.calls[calls:]]


def test_owner_answer_sends_the_same_commit_to_the_review(
    world: World,
    refused_reviews: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped = refused_reviews
    assert stopped.head_sha is not None
    # The queue keeps its format, so a task that waits already can start this way.
    world.store = SqliteStore(world.store.path, world.clock)
    world.restart()
    answer = "This needs two rare events. Keep the code."
    say(monkeypatch, answer)
    assert command("answer", "1", "--from", "review") == (
        0,
        "Task 1 starts again from the step review. It keeps the specification, "
        f"the design and the branch agent/run-9 at {stopped.head_sha[:12]}. "
        f"{ONE_ATTEMPT}",
    )
    task = world.task()
    assert (task.state, task.attempt, task.feedback) == ("review", 2, None)
    for field in ("spec", "design", "branch", "head_sha", "base_sha", "base_moves"):
        assert getattr(task, field) == getattr(stopped, field)
    assert task.owner_history == (OwnerFeedback(text=answer, note=stopped.note),)

    calls = len(world.agents.calls)
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    assert world.task().state == "merged"
    assert world.github.merges[0][:2] == (1, stopped.head_sha)
    assert roles_since(world, calls) == ["reviewer"]
    prompt = world.agents.calls[-1][1]
    assert f"The words of the maintainer:\n\n> {answer}" in prompt
    assert f"{agent_input.NOTE_INTRO}\n\n{quote(stopped.note or '')}" in prompt


@pytest.mark.parametrize("then", ["answer", "retry"])
def test_reviewer_refuses_the_commit_again(
    world: World,
    refused_reviews: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    then: str,
) -> None:
    stopped = refused_reviews
    code, output = command("retry", "1", "--from", "review")
    assert code == 0 and output.endswith(ONE_ATTEMPT)
    calls = len(world.agents.calls)
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.resume) == ("needs_owner", 3, "implement")
    assert task.head_sha == stopped.head_sha
    assert task.note is not None and "No attempts left (3 of 3)" in task.note
    assert not world.loop.step()
    assert roles_since(world, calls) == ["reviewer"]
    assert_nothing_published(world)

    if then == "answer":
        say(monkeypatch, "Look again.")
        assert command("answer", "1", "--from", "review")[0] == 0
        assert (world.task().state, world.task().attempt) == ("review", 2)
        return
    assert command("retry", "1")[0] == 0
    assert (world.task().state, world.task().attempt) == ("implement", 0)
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(3)
    _, prompt, branch = world.agents.calls[calls + 1]
    assert branch == stopped.branch
    assert "The reviewer asks for changes:\n> > - a.py: zero is lost" in prompt
    assert (world.task().state, world.task().attempt) == ("implement", 1)


def test_repaired_check_command_checks_the_same_commit(
    world: World, failed_checks: Task, command: Callable[..., tuple[int, str]]
) -> None:
    world.save_config_with(check_command="make repaired")
    code, output = command("retry", "1", "--from", "check")
    assert code == 0 and output.endswith(ONE_ATTEMPT)
    calls = len(world.agents.calls)
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(3)
    assert world.task().state == "merged"
    assert world.github.merges[0][:2] == (1, failed_checks.head_sha)
    assert roles_since(world, calls) == ["check", "reviewer"]
    assert world.agents.calls[calls][1] == "make repaired"


def test_check_that_fails_again_goes_to_the_owner(
    world: World, failed_checks: Task, command: Callable[..., tuple[int, str]]
) -> None:
    assert command("retry", "1", "--from", "check")[0] == 0
    calls = len(world.agents.calls)
    world.agents.add("check", "failed", "test_zero failed")
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.resume) == ("needs_owner", 3, "implement")
    assert task.feedback and "test_zero failed" in task.feedback
    assert not world.loop.step()
    assert roles_since(world, calls) == ["check"]
    assert command("retry", "1", "--from", "check")[0] == 0


@pytest.mark.parametrize("how", ["retry", "answer"])
def test_review_needs_a_passed_check(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    say(monkeypatch, "Review it.")
    assert command(how, "1", "--from", "review") == (
        1,
        f"Error: {NOT_PASSED} Use `{how} 1 --from check`.\n",
    )
    assert world.store.tasks() == [failed_checks]


def test_review_needs_a_check_of_the_current_command(
    world: World, refused_reviews: Task, command: Callable[..., tuple[int, str]]
) -> None:
    world.save_config_with(check_command="make other-check")
    code, output = command("retry", "1", "--from", "review")
    assert code == 1 and NOT_PASSED in output and "`retry 1 --from check`" in output
    assert world.store.tasks() == [refused_reviews]


@pytest.fixture
def old_check(
    world: World, refused_reviews: Task, command: Callable[..., tuple[int, str]]
) -> Task:
    """The check passed, then `retry` marked it as old and the engineer made no
    commit."""
    assert command("retry", "1")[0] == 0
    for _ in range(3):
        world.agents.add("engineer", "failed", "No code.")
    world.steps(3)
    task = world.task()
    assert (task.state, task.head_sha) == ("needs_owner", refused_reviews.head_sha)
    return task


@pytest.mark.parametrize("how", ["retry", "answer"])
def test_review_names_a_passed_check_that_no_longer_counts(
    world: World,
    old_check: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    runs = world.runs()
    refused = (1, f"Error: {OLD_PASS} Use `{how} 1 --from check`.\n")
    for _ in range(2):
        say(monkeypatch, "Review it.")
        assert command(how, "1", "--from", "review") == refused
    assert world.store.tasks() == [old_check]
    assert world.runs() == runs


def test_old_passed_check_of_another_command_does_not_count(
    world: World, old_check: Task, command: Callable[..., tuple[int, str]]
) -> None:
    world.save_config_with(check_command="make other-check")
    assert command("retry", "1", "--from", "review") == (
        1,
        f"Error: {NOT_PASSED} Use `retry 1 --from check`.\n",
    )
    world.save_config_with(check_command="make check")
    assert OLD_PASS in command("retry", "1", "--from", "review")[1]
    assert world.store.tasks() == [old_check]


def test_old_passed_check_of_another_commit_does_not_count(
    world: World, refused_reviews: Task, command: Callable[..., tuple[int, str]]
) -> None:
    assert command("retry", "1")[0] == 0
    for _ in range(3):
        world.agents.add("engineer")
        world.agents.add("check", "failed", "test_zero failed")
    world.steps(6)
    assert world.task().head_sha != refused_reviews.head_sha
    assert command("retry", "1", "--from", "review") == (
        1,
        f"Error: {NOT_PASSED} Use `retry 1 --from check`.\n",
    )


def test_new_check_after_an_old_one_keeps_the_commit(
    world: World, old_check: Task, command: Callable[..., tuple[int, str]]
) -> None:
    assert command("retry", "1", "--from", "check")[0] == 0
    calls = len(world.agents.calls)
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(3)
    assert world.task().state == "merged"
    assert world.github.merges[0][:2] == (1, old_check.head_sha)
    assert roles_since(world, calls) == ["check", "reviewer"]


def test_failed_check_after_an_old_one_keeps_the_reason(
    world: World, old_check: Task, command: Callable[..., tuple[int, str]]
) -> None:
    assert command("retry", "1", "--from", "check")[0] == 0
    world.agents.add("check", "failed", "test_zero failed")
    world.steps(1)
    code, output = command("retry", "1", "--from", "review")
    assert code == 1 and OLD_PASS in output


def test_reviewer_gets_the_answer_after_the_check(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    say(monkeypatch, "The test was wrong.")
    assert command("answer", "1", "--from", "check")[0] == 0
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    role, prompt, _ = world.agents.calls[-1]
    assert role == "reviewer"
    assert "The words of the maintainer:\n\n> The test was wrong." in prompt


@pytest.mark.parametrize("start", ["check", "review"])
def test_answer_needs_a_reviewer_to_read_it(
    world: World,
    failed_checks: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    start: str,
) -> None:
    world.save_config(reviewer=None)
    say(monkeypatch, "Keep it.")
    assert command("answer", "1", "--from", start) == (
        1,
        "Error: no reviewer is configured, so no role would read the answer. "
        "Use `retry 1 --from check`.\n",
    )
    assert world.store.tasks() == [failed_checks]
    assert command("retry", "1", "--from", "check")[0] == 0


@pytest.mark.parametrize("most", [3, 1])
def test_one_attempt_is_left_also_for_a_blocked_task(
    world: World, command: Callable[..., tuple[int, str]], most: int
) -> None:
    world.save_config_with(max_attempts=most)
    world.planned()
    world.agents.add("engineer")
    world.steps(1)
    assert world.store.update(world.task(), state="needs_owner", resume="check")
    assert command("retry", "1", "--from", "check")[0] == 0
    assert (world.task().state, world.task().attempt) == ("check", most - 1)
    world.agents.add("check", "failed")
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt) == ("needs_owner", most)


def test_one_attempt_stays_after_a_limit_and_a_new_loop(
    world: World, refused_reviews: Task, command: Callable[..., tuple[int, str]]
) -> None:
    assert command("retry", "1", "--from", "review")[0] == 0
    world.agents.add("reviewer", "limit")
    world.steps(1)
    assert (world.task().state, world.task().attempt) == ("review", 2)
    world.restart()
    world.clock.time += timedelta(hours=1)
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(1)
    assert (world.task().state, world.task().resume) == ("needs_owner", "implement")


def test_moved_base_keeps_the_one_attempt(
    world: World, refused_reviews: Task, command: Callable[..., tuple[int, str]]
) -> None:
    assert command("retry", "1", "--from", "check")[0] == 0
    world.github.move_base()
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(3)
    assert world.task().head_sha != refused_reviews.head_sha
    assert world.task().attempt == 2
    check_forward(world, reviewer=False)
    world.steps(1)
    assert world.task().state == "merged"


@pytest.mark.parametrize("how", ["retry", "answer"])
def test_the_same_start_twice(
    world: World,
    refused_reviews: Task,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    say(monkeypatch, "Keep it.")
    assert command(how, "1", "--from", "review")[0] == 0
    queued = world.store.tasks()
    say(monkeypatch, "Keep it.")
    code, output = command(how, "1", "--from", "review")
    assert code == 1 and "The task is in work." in output
    assert world.store.tasks() == queued


@pytest.mark.parametrize(("how", "start"), [("retry", "check"), ("answer", "review")])
def test_open_conflict_needs_the_engineer(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    start: str,
) -> None:
    merged = conflicted(world)
    # The engineer commits the merge as it is, and the check finds the markers.
    world.agents.tree_of = merged.head_sha
    world.agents.add("engineer")
    world.steps(2)
    for _ in range(2):
        world.agents.add("engineer", "failed", "No code.")
    world.steps(2)
    stopped = world.task()
    assert (stopped.state, stopped.resume) == ("needs_owner", "implement")
    use_github(world, monkeypatch)
    say(monkeypatch, "Keep it.")
    assert command(how, "1", "--from", start) == (
        1,
        f"Error: {OPEN_CONFLICT}, and the engineer must decide about it first. "
        f"Use `{how} 1` without `--from`.\n",
    )
    assert world.store.tasks() == [stopped]
    say(monkeypatch, "Keep it.")
    assert command(how, "1")[0] == 0
    assert world.task().state == "implement"


@pytest.mark.parametrize(
    ("how", "start", "conflict"),
    [
        ("retry", "check", "open"),
        ("answer", "review", "open"),
        ("retry", "check", "resolved"),
    ],
)
def test_open_conflict_is_answered_without_token_and_roles(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    start: str,
    conflict: str,
) -> None:
    deleted_and_changed(world)
    if conflict == "open":
        for _ in range(3):
            world.agents.add("engineer", "failed", "No code.")
        world.steps(3)
    else:
        world.agents.tree_of = None
        world.agents.add("engineer")
        world.steps(1)
        assert world.store.update(world.task(), state="needs_owner", resume="check")
    stopped = world.task()
    assert stopped.state == "needs_owner"

    class UnreadToken:
        def read(self) -> str:
            pytest.fail("the command read the token")

    monkeypatch.setattr(
        "commiteam.orchestrator.__main__.TokenCommand", lambda _: UnreadToken()
    )
    # One model for both sides of a pair: these roles cannot be loaded.
    code_roles(world, "claude-a", "claude-a")
    say(monkeypatch, "Keep it.")
    result = command(how, "1", "--from", start)
    if conflict == "open":
        assert result == (
            1,
            f"Error: {OPEN_CONFLICT}, and the engineer must decide about it first. "
            f"Use `{how} 1` without `--from`.\n",
        )
        assert world.store.tasks() == [stopped]
    else:
        assert result[0] == 0
        restarted = world.task()
        assert (restarted.state, restarted.head_sha) == ("check", stopped.head_sha)


@pytest.mark.parametrize("seen", ["by the loop", "by the command", "long ago"])
def test_commit_of_a_closed_pull_is_not_checked_again(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    seen: str,
) -> None:
    needs_owner_with_a_pull(world)
    use_github(world, monkeypatch)
    world.github.pulls[1]["state"] = "closed"
    if seen != "by the command":
        world.loop.refresh()
    if seen == "long ago":
        # An older version did not save the step, and it kept the results.
        assert world.store.update(world.task(), resume=None, spec="S.", design="D.")

    for start in ("check", "review"):
        code, output = command("retry", "1", "--from", start)
        assert code == 1 and CLOSED_PULL in output
        assert "`retry 1 --from analyze`" in output
    closed = world.task()
    assert (closed.state, closed.pull) == ("needs_owner", None)
    say(monkeypatch, "Keep it.")
    code, output = command("answer", "1", "--from", "review")
    assert code == 1 and CLOSED_PULL in output
    assert world.store.tasks() == [closed]

    assert command("retry", "1", "--from", "analyze")[0] == 0
    world.agents.plan()
    world.agents.add("engineer")
    world.agents.add("check", "failed")
    for _ in range(2):
        world.agents.add("engineer")
        world.agents.add("check", "failed")
    world.steps(8)
    assert world.task().state == "needs_owner"
    assert command("retry", "1", "--from", "check")[0] == 0


@pytest.mark.parametrize(("how", "start"), [("retry", "check"), ("answer", "review")])
def test_task_with_an_open_pull_cannot_start_from_the_commit(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    start: str,
) -> None:
    needs_owner_with_a_pull(world)
    use_github(world, monkeypatch)
    stopped = world.task()
    say(monkeypatch, "Keep it.")
    code, output = command(how, "1", "--from", start)
    assert code == 1 and "has an open PR #1" in output
    assert world.store.tasks() == [stopped]


@pytest.mark.parametrize("start", ["check", "review"])
def test_task_without_a_commit_cannot_start_from_the_commit(
    world: World, command: Callable[..., tuple[int, str]], start: str
) -> None:
    world.planned()
    for _ in range(3):
        world.agents.add("engineer", "failed", "No code.")
    world.steps(3)
    stopped = world.task()
    code, output = command("retry", "1", "--from", start)
    assert code == 1 and f"cannot start from {start}" in output
    assert f"`retry 1 --from {start}`" not in output
    assert world.store.tasks() == [stopped]


CLOSED = {"resume": "analyze", "note": "PR #1 was closed without a merge."}


@pytest.mark.parametrize(
    ("change", "passed", "conflict", "validation"),
    [
        ({}, True, False, ("check", "review")),
        ({}, False, False, ("check",)),
        ({}, True, True, ()),
        ({"pull": 1}, True, False, ()),
        ({"branch": None}, True, False, ()),
        (CLOSED, True, False, ()),
    ],
)
def test_steps_that_judge_the_saved_commit(
    world: World,
    change: dict[str, Any],
    passed: bool,
    conflict: bool,
    validation: tuple[State, ...],
) -> None:
    world.add()
    waiting = {"state": "needs_owner", "resume": "implement", **SAVED, **change}
    task = world.task().model_copy(update=waiting)
    facts = restart.Facts(passed, conflict, reviewer=True)
    assert restart.validation_steps(task, facts) == validation
    steps = restart.choices(task, facts)
    assert [step for step in steps if step in restart.REVALIDATE] == list(validation)
    # A message names only steps that are accepted.
    for step in validation:
        assert restart.refusal(task, step, facts, "retry") is None


@pytest.mark.parametrize(
    ("change", "conflict", "reviewer", "expected"),
    [
        (CLOSED, True, False, CLOSED_PULL),
        ({}, True, False, OPEN_CONFLICT),
        ({}, False, False, "no reviewer is configured"),
        ({}, False, True, NOT_PASSED),
    ],
)
def test_first_reason_against_a_review_counts(
    world: World,
    change: dict[str, Any],
    conflict: bool,
    reviewer: bool,
    expected: str,
) -> None:
    """A later reason would name a command that the earlier one refuses."""
    world.add()
    waiting = {"state": "needs_owner", "resume": "implement", **SAVED, **change}
    task = world.task().model_copy(update=waiting)
    facts = restart.Facts(False, conflict, reviewer)
    reason = restart.refusal(task, "review", facts, "answer")
    assert reason is not None and reason.startswith(expected)
    # An old passed run changes only the last reason, not the order or the steps.
    facts = facts._replace(passed_before=True)
    reason = restart.refusal(task, "review", facts, "answer")
    old = OLD_PASS if expected == NOT_PASSED else expected
    assert reason is not None and reason.startswith(old)
    if expected == NOT_PASSED:
        assert restart.validation_steps(task, facts) == ("check",)
