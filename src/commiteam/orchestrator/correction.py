"""When a planning role corrects its earlier text after a comment of the maintainer.
No input and no output."""

from typing import Literal, NamedTuple

from commiteam.orchestrator.store import State, Task
from commiteam.runner.config import Workflow

PlanStep = Literal["analyze", "design"]


class Planner(NamedTuple):
    """The role of a planning step and the text that it writes."""

    role: Literal["analyst", "architect"]
    field: Literal["spec", "design"]
    name: str


PLANNERS: dict[State, Planner] = {
    "analyze": Planner("analyst", "spec", "specification"),
    "design": Planner("architect", "design", "design"),
}


def can_correct(task: Task, step: State, workflow: Workflow) -> bool:
    """Does `answer --from step` give the role of the step its earlier text?"""
    planner = PLANNERS.get(step)
    if planner is None:
        return False
    # Without this role the loop skips the step, so nobody can correct the text.
    return bool(getattr(task, planner.field) and getattr(workflow, planner.role))


def goes_on_at(task: Task) -> State | None:
    """The step of the next run of the task, as far as the task records it."""
    if task.waits_approval:
        return None  # The maintainer has not decided it yet.
    return task.resume if task.state == "needs_owner" else task.state


def pending(task: Task) -> PlanStep | None:
    """The step whose saved text waits for its correction, or None."""
    step = goes_on_at(task)
    # A design is saved at its own step only for a correction or for the approval,
    # which has no next step. Every way to another step replaces or drops it.
    if step == "design" and task.design:
        return "design"
    # A refusal of the architect keeps the specification too, but with a report.
    if step == "analyze" and task.spec and task.feedback is None:
        return "analyze"
    return None


def request_mark(task: Task, step: State) -> State | None:
    """What the feedback of `answer --from step` corrects, to save with it. A comment
    about a text that already waits only adds to the first request, so it has no mark.
    task: before the restart."""
    return None if pending(task) == step else step


def request_round(task: Task) -> int | None:
    """The round of feedback that asked for the correction that waits, or None."""
    step = pending(task)
    if step is None:
        return None
    marked = [
        number
        for number, entry in enumerate(task.owner_history, start=1)
        if entry.corrects == step
    ]
    return marked[-1] if marked else None


def lost_text(task: Task, step: State | None, workflow: Workflow) -> Planner | None:
    """The planner of the saved text that the task loses if it goes on at step: the
    loop skips a step without its role and drops the text."""
    planner = None if step is None else PLANNERS.get(step)
    if planner is None or getattr(workflow, planner.role):
        return None
    return planner if getattr(task, planner.field) else None


def lost_note(planner: Planner) -> str:
    """What `retry` and `answer` say about a saved text that the loop will drop."""
    return f"The saved {planner.name} will be dropped: no {planner.role} is configured."


def correction_note(task: Task, step: State) -> str:
    """What `answer` says about the earlier text that the role gets. task: before
    the restart."""
    planner = PLANNERS[step]
    note = (
        f"The {planner.role} gets its earlier {planner.name} with your answer, and "
        f"the corrected {planner.name} replaces it."
    )
    if step == "analyze" and task.design:
        note += " The earlier design is dropped."
    return note
