"""Tell the maintainer that the platform needs them: when, and with which text.

Channel is the interface. notify_command.py implements it.
"""

import logging
from collections.abc import Sequence
from typing import Literal, Protocol

from commiteam.orchestrator.store import Cause, Event, State

Kind = Literal["needs_owner", "waits_merge", "loop_error", "config_wait"]
log = logging.getLogger(__name__)


class Channel(Protocol):
    """One way from the host to the maintainer."""

    def send(self, text: str) -> str | None:
        """Return None if sent, else a short reason without a secret.

        Does not raise if the channel fails.
        """
        ...


def message(kind: Kind, task_id: int | None) -> str:
    """The text for the maintainer. It has no words of a task or of the project: a
    channel can go through a service of somebody else."""
    if kind == "config_wait":
        return f"{kind}: the loop waits because of the configuration. Look: status\n"
    if task_id is None:
        return f"{kind}: the loop ended with an error. Look: status\n"
    return f"{kind}: task {task_id}. Look: show {task_id}\n"


def waited_before(earlier: Sequence[Event]) -> bool:
    """Did the task wait for the merge, and only a moved base took it away from that?

    A send-back or a decision for the maintainer since then makes the next wait new.
    """
    for event in reversed(earlier):
        if event.cause == "send_back" or event.step == "needs_owner":
            return False
        if event.step == "waits_merge":
            return True
    return False


def task_event(
    before: State, after: State, cause: Cause, earlier: Sequence[Event]
) -> Kind | None:
    """Which message does a saved change of a task need?

    earlier is the timeline from before the change. Only a new wait for the merge
    reads it.
    """
    if before == after:
        return None
    if after == "needs_owner":
        # The maintainer closed the PR, so they know.
        return None if cause == "pull_closed" else "needs_owner"
    if after == "waits_merge" and not waited_before(earlier):
        return "waits_merge"
    return None


def tell(channel: Channel | None, kind: Kind, task_id: int | None = None) -> None:
    """Send the message, if there is a channel. A failure only goes to the log."""
    if channel is None:
        return
    if reason := channel.send(message(kind, task_id)):
        about = "" if task_id is None else f" about task {task_id}"
        log.warning("message %s%s was not sent: %s", kind, about, reason)
