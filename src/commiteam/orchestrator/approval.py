"""The approval of a plan: when a design waits for it, and when `approve` can end the
wait. No input and no output."""

from typing import Any

from commiteam.orchestrator.reason import plan_waits_note
from commiteam.orchestrator.restart import next_step
from commiteam.orchestrator.store import Task


def ready_design_changes(approve_plan: bool, spec: str | None) -> dict[str, Any]:
    """Where the task goes with a ready design, to the engineer or to the wait."""
    if not approve_plan:
        return {"state": "implement"}
    return {"state": "needs_owner", "plan_ready": True, "note": plan_waits_note(spec)}


def approval_refusal(task: Task) -> str | None:
    """Why `approve` cannot approve a plan of the task, or None if it can."""
    if task.waits_approval:
        return None
    return (
        f"task {task.id} has no plan that waits for approval: {task.state}. "
        f"{next_step(task)}"
    )


def approval_changes() -> dict[str, Any]:
    """What the approval changes. The saved texts and the feedback stay."""
    return {
        "state": "implement",
        "attempt": 0,
        "plan_ready": False,
        "note": None,
        "not_before": None,
        "resume": None,
    }


def approval_text(task: Task) -> str:
    """What `approve` prints. task: before the approval."""
    return (
        f"The plan of task {task.id} is approved. The task is queued for the step "
        "implement, and the engineer gets the saved design. No comment was saved."
    )
