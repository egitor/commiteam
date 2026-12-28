"""Whether a task with a PR can go back to the engineer. No input and no output."""

from typing import Any

from commiteam.orchestrator.restart import has_commit, next_step
from commiteam.orchestrator.store import WAITS_OWNER, OwnerFeedback, Task


def command_refusal(task: Task) -> str | None:
    """Why `send-back` refuses the saved task before it asks GitHub, or None."""
    if task.state in WAITS_OWNER and task.pull is not None:
        return None
    pull = ", no open PR" if task.pull is None else ""
    return (
        f"task {task.id} cannot be sent back now: {task.state}{pull}. {next_step(task)}"
    )


def saved_refusal(task: Task) -> str | None:
    """Why the saved facts of the task do not allow a revision, or None."""
    if task.state not in WAITS_OWNER:
        return f"task {task.id} cannot be sent back now: {task.state}. See `status`."
    if task.pull is None:
        return f"task {task.id} has no saved PR number. {_new_start(task)}"
    if not has_commit(task):
        return (
            f"task {task.id} has no saved branch or commit for PR #{task.pull}. "
            f"Merge or close PR #{task.pull} on GitHub, then see `status`."
        )
    return None


def ended_refusal(number: int, ended: str, after: Task) -> str:
    """What the maintainer reads about a PR that has ended.

    after is the task as saved after that end, so it can have no PR number.
    """
    advice = "See `status` for the queue state."
    if after.state == "merged":
        advice = "The task is finished. See `status`."
    elif after.state == "cancelled":
        advice = "The task is cancelled. Add a new task with `add`."
    elif after.state == "needs_owner" and after.pull is None:
        advice = _new_start(after)
    return f"PR #{number} is already {ended}. {advice}"


def _new_start(task: Task) -> str:
    return (
        f"Start it again with `retry {task.id}`, or with `answer {task.id}` "
        "and the answer on stdin."
    )


def expected_head(task: Task) -> str | None:
    """The commit that the open PR must have."""
    return task.pull_head if task.pull_head is not None else task.head_sha


def tip_refusal(task: Task, tip: str) -> str | None:
    """Why the local branch with this tip cannot take a revision, or None."""
    assert task.head_sha is not None
    if tip == task.head_sha:
        return None
    return (
        f"local branch {task.branch} does not point to {task.head_sha[:12]}. "
        f"Restore it to {task.head_sha[:12]} and run `send-back {task.id}` "
        f"again, or merge or close PR #{task.pull} on GitHub. See `status`."
    )


def feedback_entry(task: Task, feedback: str) -> OwnerFeedback:
    """The feedback as the history of the task keeps it."""
    note = task.note if task.state == "needs_owner" else None
    return OwnerFeedback(text=feedback, pull=task.pull, note=note)


def revision_changes(task: Task, feedback: str, pull_head: str) -> dict[str, Any]:
    """The new values of a task that goes back to the engineer."""
    return {
        "state": "implement",
        "resume": None,
        "attempt": 0,
        "note": None,
        "not_before": None,
        "owner_feedback": feedback,
        # Before the first send-back, publish used the task branch for the PR.
        "pull_branch": task.pull_branch or task.branch,
        "pull_head": pull_head,
        "feedback": task.feedback if task.state == "needs_owner" else None,
    }
