"""The rules of a correction (correction.py), with plain values."""

from typing import Any

import pytest

from commiteam.orchestrator.correction import (
    can_correct,
    comment_mark,
    covered_rounds,
    done_rounds,
    lost_text,
    pending,
    request_mark,
    request_round,
)
from commiteam.orchestrator.store import OwnerFeedback, State
from commiteam.runner.config import Workflow

from .world import plain_task

SAVED_TEXTS: dict[str, Any] = {"spec": "s", "design": "d"}


def roles(**configured: str) -> Workflow:
    return Workflow(
        base="main",
        author="engineer",
        check="check",
        check_command="make check",
        max_attempts=3,
        approve_plan=False,
        **{"analyst": None, "architect": None, "reviewer": None} | configured,
    )


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"state": "design"}, "design"),
        ({"state": "analyze", "design": None}, "analyze"),
        ({"state": "analyze", "design": None, "feedback": "Refused."}, None),
        ({"state": "design", "design": None}, None),
        ({"state": "needs_owner", "resume": "design"}, "design"),
        # It waits for the approval, not for a correction.
        ({"state": "needs_owner", "resume": "design", "plan_ready": True}, None),
        ({"state": "needs_owner", "resume": "analyze"}, "analyze"),
        ({"state": "needs_owner", "resume": "implement"}, None),
        ({"state": "needs_owner", "resume": None}, None),
        ({"state": "implement"}, None),
        ({"state": "cancelled"}, None),
    ],
)
def test_pending_correction(changes: dict[str, Any], expected: str | None) -> None:
    assert pending(plain_task(**(SAVED_TEXTS | changes))) == expected


@pytest.mark.parametrize(
    ("changes", "step", "expected"),
    [
        # The first request.
        ({"state": "needs_owner", "resume": "implement"}, "design", "design"),
        # The specification of a refusal waits for no correction yet, also after
        # plain answers about it.
        (
            {"state": "needs_owner", "resume": "analyze", "feedback": "Refused."},
            "analyze",
            "analyze",
        ),
        # The first comment about a plan that waits for approval.
        (
            {"state": "needs_owner", "resume": "design", "plan_ready": True},
            "design",
            "design",
        ),
        # A comment about a text that already waits adds to the first request.
        ({"state": "needs_owner", "resume": "design"}, "design", None),
        ({"state": "needs_owner", "resume": "analyze"}, "analyze", None),
        # A request for another text is a new one.
        ({"state": "needs_owner", "resume": "design"}, "analyze", "analyze"),
    ],
)
def test_mark_of_a_request(
    changes: dict[str, Any], step: State, expected: str | None
) -> None:
    assert request_mark(plain_task(**(SAVED_TEXTS | changes)), step) == expected


@pytest.mark.parametrize(
    ("step", "marks", "expected"),
    [
        # After an answer about something else.
        ("design", [None, "design"], 2),
        # Before a plain answer.
        ("design", ["design", None], 1),
        # A second correction after a completed one.
        ("design", ["design", "design"], 2),
        # A request for another text.
        ("design", ["design", "analyze"], 1),
        ("analyze", [None, "analyze", None], 2),
        ("analyze", [None], None),
        # No text waits any more.
        ("implement", ["design"], None),
    ],
)
def test_round_of_the_request(
    step: State, marks: list[State | None], expected: int | None
) -> None:
    changes = SAVED_TEXTS | {"state": step}
    if step == "analyze":
        changes["design"] = None
    history = tuple(OwnerFeedback(text="x", corrects=mark) for mark in marks)

    assert request_round(plain_task(**changes, owner_history=history)) == expected


@pytest.mark.parametrize(
    ("step", "texts", "configured", "expected"),
    [
        ("analyze", {"spec": "s"}, {"analyst": "a"}, True),
        ("design", {"design": "d"}, {"architect": "a"}, True),
        ("analyze", {}, {"analyst": "a"}, False),
        # A later role can read the answer, but it does not correct the text.
        ("analyze", {"spec": "s"}, {"architect": "a"}, False),
        ("design", {"design": "d"}, {"analyst": "a"}, False),
        ("implement", SAVED_TEXTS, {"analyst": "a", "architect": "a"}, False),
    ],
)
def test_who_can_correct(
    step: State, texts: dict[str, str], configured: dict[str, str], expected: bool
) -> None:
    assert can_correct(plain_task(**texts), step, roles(**configured)) == expected


@pytest.mark.parametrize(
    ("step", "texts", "configured", "expected"),
    [
        ("analyze", {"spec": "s"}, {}, "specification"),
        ("design", {"design": "d"}, {}, "design"),
        ("analyze", {"spec": "s"}, {"analyst": "a"}, None),
        ("analyze", {}, {}, None),
        ("implement", SAVED_TEXTS, {}, None),
        (None, SAVED_TEXTS, {}, None),
    ],
)
def test_text_that_a_skipped_step_drops(
    step: State | None,
    texts: dict[str, str],
    configured: dict[str, str],
    expected: str | None,
) -> None:
    lost = lost_text(plain_task(**texts), step, roles(**configured))

    assert (lost and lost.name) == expected


@pytest.mark.parametrize(
    ("marks", "expected"),
    [
        ([], 0),
        # Only answers and feedback about a PR.
        ([None, None], 0),
        # One comment on a plan makes all rounds of the run done, also older ones.
        ([None, "design", None], 3),
        (["analyze"], 1),
    ],
)
def test_rounds_that_a_ready_text_covers(
    marks: list[State | None], expected: int
) -> None:
    history = tuple(OwnerFeedback(text="x", corrects=mark) for mark in marks)

    assert covered_rounds(plain_task(owner_history=history)) == expected


def history_of(*marks: State | None) -> tuple[OwnerFeedback, ...]:
    return tuple(OwnerFeedback(text="x", corrects=mark) for mark in marks)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (SAVED_TEXTS, {1, 2, 3}),
        # The design is dropped: only the comment about the specification stays done.
        ({"spec": "s"}, {2}),
        ({"design": "d"}, {1, 2, 3}),
        # The numbers of dropped texts do not count.
        ({}, set()),
    ],
)
def test_done_rounds_follow_the_saved_texts(
    changes: dict[str, Any], expected: set[int]
) -> None:
    history = history_of("design", "analyze", None)
    task = plain_task(**changes, owner_history=history, spec_rounds=3, design_rounds=3)

    assert done_rounds(task) == expected


@pytest.mark.parametrize(
    ("marks", "expected"),
    [
        (["design", "analyze"], {2}),
        # Also answers and feedback about a PR stay open, before and between.
        ([None, "analyze", "design", None, "analyze"], {2, 5}),
        (["design"], set()),
    ],
)
def test_a_specification_works_in_only_the_comments_about_it(
    marks: list[State | None], expected: set[int]
) -> None:
    task = plain_task(spec="s", owner_history=history_of(*marks), spec_rounds=5)

    assert done_rounds(task) == expected


def test_a_later_comment_is_not_worked_in() -> None:
    history = history_of("analyze", "analyze")
    task = plain_task(spec="s", owner_history=history, spec_rounds=1)

    assert done_rounds(task) == {1}


@pytest.mark.parametrize(
    ("changes", "step", "expected"),
    [
        (SAVED_TEXTS, "design", "design"),
        (SAVED_TEXTS, "analyze", "analyze"),
        # A comment to analyze is also about the design that it drops.
        ({"design": "d"}, "analyze", "analyze"),
        # No plan to comment on: an answer to questions.
        ({}, "analyze", None),
        ({"spec": "s"}, "design", None),
        (SAVED_TEXTS, "implement", None),
        # A comment about a text that already waits adds to the first request.
        (SAVED_TEXTS | {"state": "needs_owner"}, "design", None),
    ],
)
def test_mark_of_a_comment_on_a_plan(
    changes: dict[str, Any], step: State, expected: str | None
) -> None:
    stopped = {"state": "needs_owner", "resume": "implement"}
    if changes.get("state") == "needs_owner":
        stopped["resume"] = "design"
    task = plain_task(**(changes | stopped))

    assert comment_mark(task, step) == expected
