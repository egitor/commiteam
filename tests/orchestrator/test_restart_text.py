"""What `retry` and `answer` print after a restart (restart.py), with plain values."""

from typing import Any

import pytest

from commiteam.orchestrator.restart import restart_text
from commiteam.orchestrator.store import State
from commiteam.runner.config import Workflow

from .world import plain_task

SAVED: dict[str, Any] = {
    "spec": "s",
    "design": "d",
    "branch": "task-1",
    "head_sha": "a" * 40,
}


def text_after(
    step: State,
    *changed: str,
    explicit: bool = False,
    correct: bool = False,
    last_attempt: bool = False,
    analyst: str | None = "analyst",
    architect: str | None = "architect",
) -> str:
    workflow = Workflow(
        base="main",
        author="engineer",
        check="check",
        check_command="make check",
        max_attempts=3,
        analyst=analyst,
        architect=architect,
        approve_plan=False,
        reviewer=None,
    )
    return restart_text(
        plain_task(id=1, **SAVED),
        step,
        workflow,
        changed,
        explicit=explicit,
        correct=correct,
        last_attempt=last_attempt,
    )


def test_going_on_keeps_the_saved_results() -> None:
    assert text_after("implement", "state") == (
        "Task 1 goes on from the step implement. It keeps the specification, the "
        "design and the branch task-1 at aaaaaaaaaaaa. Failed attempts start from "
        "zero."
    )


def test_starting_again_names_only_what_stays() -> None:
    text = text_after(
        "analyze", "spec", "design", "branch", explicit=True, last_attempt=True
    )

    assert text.startswith(
        "Task 1 starts again from the step analyze. It keeps no earlier results. "
        "Only one attempt is left"
    )


def test_a_correction_says_what_the_role_gets() -> None:
    text = text_after("analyze", "design", "branch", explicit=True, correct=True)

    assert text == (
        "Task 1 starts again from the step analyze. It keeps the specification. The "
        "analyst gets its earlier specification with your answer, and the corrected "
        "specification replaces it. The earlier design is dropped. Failed attempts "
        "start from zero."
    )


@pytest.mark.parametrize(
    ("changed", "note"),
    [
        # The loop will drop it, so the maintainer reads it now.
        ((), "The saved design will be dropped: no architect is configured. "),
        # The restart has dropped it already.
        (("design",), ""),
    ],
)
def test_text_of_a_step_without_its_role(changed: tuple[str, ...], note: str) -> None:
    assert text_after("design", *changed, "branch", architect=None) == (
        "Task 1 goes on from the step design. It keeps the specification. "
        f"{note}Failed attempts start from zero."
    )
