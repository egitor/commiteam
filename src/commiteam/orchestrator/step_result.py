"""How a step ends: moved, failed, paused, stopped or cancelled."""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal

from commiteam.orchestrator.notify import Channel, task_event, tell
from commiteam.orchestrator.reason import no_answer_reason, no_attempts_note
from commiteam.orchestrator.store import ACTIVE, Cause, Event, Kind, Store, Task
from commiteam.orchestrator.text import _one_line, _short, paused_until
from commiteam.runner.artifact import Artifact

# The maintainer sees this name in the output of the loop, so it stays as it was.
log = logging.getLogger("commiteam.orchestrator.machine")

RETRY_AFTER = timedelta(minutes=30)


class Pause(Exception):
    """The step could not run. It must be repeated and is not an attempt."""

    def __init__(
        self,
        reason: str,
        resets_at: datetime | None,
        run: Artifact | None = None,
        cause: Literal["limit", "failure"] = "failure",
    ) -> None:
        super().__init__(reason)
        self.resets_at = resets_at
        self.run = run
        self.cause = cause


class Stop(Exception):
    """The step must not go on, and a repeat would not help. The maintainer decides."""

    def __init__(self, reason: str, run: Artifact | None = None) -> None:
        super().__init__(reason)
        self.run = run


class StepEnd:
    """Saves how a step ends. Steps share one object: it knows the task in work."""

    def __init__(
        self,
        store: Store,
        max_attempts: Callable[[], int],
        channel: Callable[[], Channel | None] = lambda: None,
    ) -> None:
        self.store = store
        # Both are asked at each use: the maintainer can change the configuration
        # meanwhile.
        self.max_attempts = max_attempts
        self.channel = channel
        # The task that a step works on now. Its results are results of that step.
        self.visit: int | None = None

    def move(
        self,
        task: Task,
        run: Artifact | None = None,
        *,
        cause: Cause,
        kind: Kind | None = None,
        discard_run: bool = False,
        merged_into: str | None = None,
        **changes: Any,
    ) -> bool:
        """Save the result of a step. Return False if the maintainer cancelled it."""
        changes = {"note": None, "not_before": None, "base_warning": None} | changes
        state = changes.get("state", task.state)
        if state == "needs_owner":
            changes.setdefault("resume", task.state if task.state in ACTIVE else None)
        channel = self.channel()
        earlier: list[Event] = []
        if channel is not None and state == "waits_merge":
            # Before the save: after it, the maintainer can already have sent the task
            # back.
            earlier = self.store.timeline(task.id)
        if not self.store.update_with_run(
            task,
            run,
            cause=cause,
            kind=kind,
            result=self.visit == task.id,
            discard_run=discard_run,
            merged_into=merged_into,
            **changes,
        ):
            say_cancelled(task)
            return False
        # The note is for the maintainer. The command status and the digest show it.
        text = f"{task.state} -> {state}"
        if changes.get("attempt", 0) > task.attempt:
            text += f", failed attempt {changes['attempt']}"
            text += f" of {self.max_attempts()}"
        level = logging.INFO
        if state == "needs_owner":
            text, level = f"{text}, waits for the maintainer", logging.WARNING
        say(task, text, level)
        if event := task_event(task.state, state, cause, earlier):
            tell(channel, event, task.id)
        return True

    def fail(
        self,
        task: Task,
        reason: str,
        cause: Cause,
        run: Artifact | None = None,
        **changes: Any,
    ) -> None:
        """Count a failed attempt. The last one gives the task to the maintainer."""
        attempt, most = task.attempt + 1, self.max_attempts()
        note = _short(reason)
        kind: Kind | None = None
        if attempt >= most:
            changes["resume"] = changes.get("state", task.state)
            changes["state"] = "needs_owner"
            note = no_attempts_note(attempt, most, note)
            kind = "no_attempts"
        self.move(
            task, run=run, cause=cause, kind=kind, attempt=attempt, note=note, **changes
        )

    def no_answer(self, task: Task, who: str, artifact: Artifact) -> None:
        reason = no_answer_reason(who, artifact)
        self.fail(task, reason, "no_result", run=artifact)

    def pause(
        self,
        task: Task,
        reason: str,
        resets_at: datetime | None,
        run: Artifact | None = None,
        cause: Literal["limit", "failure"] = "failure",
    ) -> None:
        now = self.store.now()
        until = resets_at if resets_at and resets_at > now else now + RETRY_AFTER
        note = _short(reason)
        if self.store.update_with_run(
            task,
            run,
            cause=cause,
            result=self.visit == task.id,
            note=note,
            not_before=until,
        ):
            text = f"{task.state}: {paused_until(until)}"
            say(task, text, logging.WARNING)
        else:
            say_cancelled(task)

    def cancelled(self, task: Task) -> bool:
        """Ask the store again: the maintainer works in another process."""
        if self.store.get(task.id).state == task.state:
            return False
        say_cancelled(task)
        return True


def say_cancelled(task: Task) -> None:
    say(task, f"cancelled during the step {task.state}")


def say(task: Task, text: str, level: int = logging.INFO) -> None:
    log.log(level, "task %d: %s", task.id, _one_line(text))
