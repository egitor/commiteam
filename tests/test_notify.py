"""The messages to the maintainer: when one goes out, its text, and the command that
takes it. The tests with the whole loop are in tests/orchestrator/test_notify.py."""

import logging
import time
from pathlib import Path

import pytest

from commiteam.orchestrator.notify import (
    Kind,
    message,
    task_event,
    tell,
    waited_before,
)
from commiteam.orchestrator.notify_command import LIMIT_S, NotifyCommand
from commiteam.orchestrator.store import Cause, Event, State

SECRET = "MARKER-SECRET"
# Rows of a timeline: the state after the change, and its cause.
WAITED: list[tuple[State, Cause]] = [
    ("analyze", "added"),
    ("publish", "done"),
    ("waits_merge", "done"),
]
MOVED: list[tuple[State, Cause]] = [*WAITED, ("check", "base_moved")]
FOR_OWNER: list[tuple[State, Cause]] = [*MOVED, ("needs_owner", "no_result")]


def timeline(rows: list[tuple[State, Cause]]) -> list[Event]:
    return [
        Event(at=None, kind="queue", step=step, cause=cause, note=None, retry_at=None)
        for step, cause in rows
    ]


@pytest.mark.parametrize(
    ("kind", "task", "text"),
    [
        ("needs_owner", 5, "needs_owner: task 5. Look: show 5\n"),
        ("waits_merge", 12, "waits_merge: task 12. Look: show 12\n"),
        (
            "loop_error",
            None,
            "loop_error: the loop ended with an error. Look: status\n",
        ),
        (
            "config_wait",
            None,
            "config_wait: the loop waits because of the configuration. Look: status\n",
        ),
    ],
)
def test_message(kind: Kind, task: int | None, text: str) -> None:
    assert message(kind, task) == text


@pytest.mark.parametrize(
    ("rows", "waited"),
    [
        ([("analyze", "added"), ("publish", "done")], False),
        # The base moved before the task ever waited.
        ([("publish", "done"), ("check", "base_moved"), ("publish", "done")], False),
        (MOVED, True),
        (
            [
                *WAITED,
                ("implement", "base_moved"),
                ("implement", "limit"),
                ("check", "done"),
                ("review", "done"),
                ("publish", "done"),
            ],
            True,
        ),
        # A failed try to carry the work forward keeps the state.
        ([*WAITED, ("waits_merge", "dispatched"), ("waits_merge", "failure")], True),
        ([*WAITED, ("implement", "send_back"), ("publish", "done")], False),
        (FOR_OWNER, False),
        ([*FOR_OWNER, ("check", "retry"), ("publish", "done")], False),
        # A new wait after that counts again.
        ([*FOR_OWNER, ("waits_merge", "done"), ("check", "base_moved")], True),
    ],
)
def test_waited_before(rows: list[tuple[State, Cause]], waited: bool) -> None:
    assert waited_before(timeline(rows)) is waited


@pytest.mark.parametrize(
    ("before", "after", "cause", "rows", "kind"),
    [
        ("implement", "needs_owner", "no_result", [], "needs_owner"),
        ("waits_merge", "needs_owner", "base_moved", WAITED, "needs_owner"),
        # The maintainer closed the PR.
        ("publish", "needs_owner", "pull_closed", [], None),
        ("needs_owner", "needs_owner", "pull_closed", [], None),
        ("publish", "waits_merge", "done", [], "waits_merge"),
        ("publish", "waits_merge", "done", MOVED, None),
        ("publish", "merged", "merged", [], None),
        ("waits_merge", "cancelled", "pull_closed", WAITED, None),
        ("check", "implement", "check_failed", [], None),
    ],
)
def test_task_event(
    before: State,
    after: State,
    cause: Cause,
    rows: list[tuple[State, Cause]],
    kind: Kind | None,
) -> None:
    assert task_event(before, after, cause, timeline(rows)) == kind


def shell(script: str, *args: str) -> list[str]:
    return ["/bin/sh", "-c", script, *args]


def test_command_gets_the_text_on_stdin(tmp_path: Path) -> None:
    file = tmp_path / "sent"
    command = NotifyCommand(shell('cat >> "$0"', str(file)))

    assert command.send("one\n") is None
    assert command.send("two\n") is None
    assert file.read_text() == "one\ntwo\n"


def test_command_that_does_not_read_has_sent() -> None:
    assert NotifyCommand(["true"]).send("text\n") is None


def test_the_limit_of_the_loop_is_30_seconds() -> None:
    assert LIMIT_S == 30


# Each command has the secret as an argument and prints it.
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        (shell('echo "$0"; echo "$0" >&2; exit 1', SECRET), "exit code 1"),
        (["/no/such/program", SECRET], "cannot start"),
        (["true", f"{SECRET}\0"], "cannot start"),
        (shell('echo "$0" >&2; exec sleep 20', SECRET), "did not finish in 0.3 s"),
        # Its child process keeps the output open.
        (shell('echo "$0" >&2; sleep 3; true', SECRET), "did not finish in 0.3 s"),
    ],
)
def test_failed_command_tells_nothing_of_itself(
    command: list[str],
    reason: str,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    start = time.monotonic()

    tell(NotifyCommand(command, limit_s=0.3), "needs_owner", 5)

    assert time.monotonic() - start < 2
    assert caplog.record_tuples == [
        (
            "commiteam.orchestrator.notify",
            logging.WARNING,
            f"message needs_owner about task 5 was not sent: {reason}",
        )
    ]
    assert SECRET not in caplog.text + "".join(capfd.readouterr())


def test_process_that_stays_behind_is_not_waited_for() -> None:
    start = time.monotonic()

    assert NotifyCommand(shell("sleep 3 &"), limit_s=10).send("text\n") is None
    assert time.monotonic() - start < 2


def test_failed_message_of_the_loop_error_has_no_task(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tell(NotifyCommand(["false"]), "loop_error")

    assert caplog.messages == ["message loop_error was not sent: exit code 1"]


def test_without_a_channel_nothing_happens(caplog: pytest.LogCaptureFixture) -> None:
    tell(None, "needs_owner", 5)

    assert caplog.records == []
