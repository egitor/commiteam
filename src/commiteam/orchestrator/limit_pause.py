"""When a pause for a subscription limit ends before its time: the role of the step
got another agent or model. No input and no output.

Why: that limit does not hold the new one back. The saved facts prove the cause of a
pause, so the loop and the reports can ask here and cannot disagree.
"""

from collections.abc import Sequence
from datetime import datetime

from commiteam.orchestrator.store import Event, Run, Task
from commiteam.runner.roles import Role


def ended(
    task: Task,
    events: Sequence[Event],
    runs: Sequence[Run],
    role: Role | None,
    now: datetime,
) -> bool:
    """events: the timeline of the task. runs: its runs in the order they were saved.
    role: the present role of the step, None if nobody can tell it."""
    if role is None or task.not_before is None or task.not_before <= now:
        return False
    if not events or not runs:
        return False
    # Only a real limit of this step: a failure has another cause, and the wait for
    # the reserve has no time for a retry.
    pause, run = events[-1], runs[-1]
    if (pause.cause, pause.step, pause.retry_at) != (
        "limit",
        task.state,
        task.not_before,
    ):
        return False
    if (run.step, run.artifact.status) != (task.state, "limit"):
        return False
    # An old record can lack a name, and that is no proof of a change.
    used = (run.artifact.agent, run.artifact.model)
    present = (role.agent, role.model)
    return any(
        old is not None and old != new for old, new in zip(used, present, strict=True)
    )


def released(task: Task, now: datetime) -> Task:
    """The task after its pause ended."""
    # Not None: a past time keeps a paused analysis started, so it keeps its turn.
    return task.model_copy(update={"not_before": now})
