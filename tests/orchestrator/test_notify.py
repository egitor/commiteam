"""Whole loop: messages to the maintainer (notify.py, notify_command.py). Plain
values are in tests/test_notify.py."""

import logging
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from commiteam.orchestrator.git_host import Merge
from commiteam.orchestrator.machine import Orchestrator
from commiteam.orchestrator.notify_command import NotifyCommand
from commiteam.orchestrator.store import (
    FORMAT,
    loop_lock,
)
from commiteam.runner.process import RunError

from .world import (
    APPROVE,
    CONFIG_WAIT,
    LOOP_ERROR,
    NEEDS_OWNER,
    QUESTIONS,
    Messages,
    World,
    brought_to_wait,
    commit_change,
    git,
    inbox_command,
    open_before_merge,
    raising,
    save_key,
    save_notify,
    use_github,
    waiting_manual_pull,
)

WAITS_MERGE = "waits_merge: task 1. Look: show 1"


def waits_again(world: World) -> None:
    """Run the steps from the check to the next wait."""
    world.agents.add("check")
    world.steps(2)
    assert world.task().state == "waits_merge"


def test_question_of_the_analyst_sends_one_message_each_time(
    world: World, command: Callable[..., tuple[int, str]], inbox: Messages
) -> None:
    world.store.add("MARKER title", "Support zero.")
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)

    assert not world.loop.step()
    assert inbox() == [NEEDS_OWNER]

    assert command("retry", "1")[0] == 0
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)

    assert inbox() == [NEEDS_OWNER, NEEDS_OWNER]


def test_last_failed_attempt_sends_a_message(world: World, inbox: Messages) -> None:
    world.save_config_with(max_attempts=2)
    world.planned()
    world.agents.add("engineer", "failed")
    world.steps(1)
    assert inbox() == []

    world.agents.add("engineer", "failed")
    world.steps(1)

    assert world.task().state == "needs_owner"
    assert inbox() == [NEEDS_OWNER]


def test_message_goes_out_after_the_state_is_saved(
    world: World, tmp_path: Path
) -> None:
    seen = tmp_path / "seen"
    script = (
        "import sqlite3, sys; "
        "row = sqlite3.connect(sys.argv[1]).execute('SELECT state FROM tasks'); "
        "open(sys.argv[2], 'a').write(row.fetchone()[0] + ' ' + sys.stdin.read())"
    )
    save_notify(world, [sys.executable, "-c", script, str(world.store.path), str(seen)])
    world.add()
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)

    assert seen.read_text() == f"needs_owner {NEEDS_OWNER}\n"


def test_waiting_pull_sends_one_message(world: World, inbox: Messages) -> None:
    brought_to_wait(world)

    world.loop.refresh()
    world.restart()
    world.loop.refresh()
    assert not world.loop.step()

    assert inbox() == [WAITS_MERGE]


def test_approved_pull_of_a_manual_project_is_told_like_any_wait(
    world: World, command: Callable[..., tuple[int, str]], inbox: Messages
) -> None:
    waiting_manual_pull(world)
    world.loop.refresh()
    assert not world.loop.step()
    world.github.move_base()
    world.loop.refresh()
    waits_again(world)

    assert inbox() == [WAITS_MERGE]
    status, shown = command("status")[1], command("show", "1")[1]
    assert "waits_merge" in status
    for words in ("waits_merge", "send-back 1", "cancel 1"):
        assert words in shown
    for text in (status, shown, world.github.pulls[1]["body"]):
        assert "Protected or closed files" not in text


def test_moved_base_sends_no_second_message(world: World, inbox: Messages) -> None:
    brought_to_wait(world)

    for _ in range(2):
        world.github.move_base()
        world.loop.refresh()
        assert world.task().state == "check"
        world.restart()
        waits_again(world)

    assert inbox() == [WAITS_MERGE]


def test_moved_base_with_conflicts_sends_no_second_message(
    world: World, inbox: Messages
) -> None:
    world.github.base = start = commit_change(
        world.root, world.github.base, {"src/a.py": "old\n"}
    )
    world.agents.tree_of = commit_change(world.root, start, {"src/a.py": "task\n"})
    brought_to_wait(world)
    world.github.base = commit_change(world.root, start, {"src/a.py": "main\n"})
    world.loop.refresh()
    task = world.task()
    assert task.state == "implement" and task.head_sha is not None
    world.agents.tree_of = commit_change(
        world.root, task.head_sha, {"src/a.py": "both\n"}
    )
    world.agents.add("engineer")
    world.steps(1)

    waits_again(world)

    assert inbox() == [WAITS_MERGE]


def test_base_moved_before_the_first_wait(world: World, inbox: Messages) -> None:
    world.save_config_with(reviewer=None)
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(2)
    world.github.move_base()
    world.steps(1)
    assert world.task().state == "check"

    waits_again(world)

    assert inbox() == [WAITS_MERGE]


def test_send_back_makes_the_next_wait_new(world: World, inbox: Messages) -> None:
    task = brought_to_wait(world)
    world.loop.send_back(task, "Add one.")
    world.agents.add("engineer")
    world.steps(1)

    waits_again(world)

    assert inbox() == [WAITS_MERGE, WAITS_MERGE]


def test_stop_after_a_moved_base_makes_the_next_wait_new(
    world: World,
    command: Callable[..., tuple[int, str]],
    inbox: Messages,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_github(world, monkeypatch)
    brought_to_wait(world)
    world.save_config_with(reviewer="reviewer", max_attempts=1)
    world.github.move_base()
    world.loop.refresh()
    world.agents.add("check")
    world.agents.add("reviewer", summary="No verdict.")
    world.steps(2)
    assert inbox() == [WAITS_MERGE, NEEDS_OWNER]

    assert command("retry", "1")[0] == 0
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)

    assert world.task().state == "waits_merge"
    assert inbox() == [WAITS_MERGE, NEEDS_OWNER, WAITS_MERGE]


def test_work_that_cannot_be_carried_forward_sends_a_message(
    world: World, inbox: Messages
) -> None:
    brought_to_wait(world)
    # A new history of the base branch.
    world.github.base = git(world.root, "commit-tree", "main^{tree}", "-m", "new")

    world.loop.refresh()

    assert world.task().state == "needs_owner"
    assert inbox() == [WAITS_MERGE, NEEDS_OWNER]


@pytest.mark.parametrize(
    "end",
    [
        "closed in waits_merge",
        "closed in needs_owner",
        "closed after send-back",
        "closed after a moved base",
        "merged into another branch",
        "cancelled",
    ],
)
def test_stop_by_the_owner_sends_no_message(
    world: World, inbox: Messages, end: str
) -> None:
    task = brought_to_wait(world)
    # It waits for task 1, so these ends also give it to the maintainer.
    world.store.add("Add one", "Support one.", after=1)
    expected = [WAITS_MERGE]
    if end == "closed in needs_owner":
        world.github.base = git(world.root, "commit-tree", "main^{tree}", "-m", "x")
        world.loop.refresh()
        expected.append(NEEDS_OWNER)
    elif end == "closed after send-back":
        world.loop.send_back(task, "Add one.")
    elif end == "closed after a moved base":
        world.github.move_base()
        world.loop.refresh()
        assert world.task().state == "check"
    if end == "cancelled":
        world.cancel()
    elif end == "merged into another branch":
        world.github.pulls[1] |= {"state": "merged", "base": "other"}
    else:
        world.github.pulls[1]["state"] = "closed"

    world.loop.refresh()

    # A task that still waits for the maintainer keeps the later one waiting.
    later = "analyze" if end == "closed in needs_owner" else "needs_owner"
    assert world.task(2).state == later
    assert inbox() == expected


def test_closed_pull_at_the_publish_step_sends_no_message(
    world: World, inbox: Messages
) -> None:
    open_before_merge(world)
    world.github.pulls[1]["state"] = "closed"

    world.steps(1)

    assert (world.task().state, world.task().pull) == ("needs_owner", None)
    assert inbox() == []


def test_pull_closed_just_before_the_merge_sends_no_message(
    world: World,
    command: Callable[..., tuple[int, str]],
    inbox: Messages,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    merge = world.github.merge

    def close_first(number: int, *args: Any, **kwargs: Any) -> Merge:
        world.github.pulls[number]["state"] = "closed"
        return merge(number, *args, **kwargs)

    monkeypatch.setattr(world.github, "merge", close_first)
    world.planned()
    world.agents.good()
    world.steps(4)

    task = world.task()
    assert (task.state, task.pull, task.resume) == ("needs_owner", None, "analyze")
    assert task.note == "PR #1 was closed without a merge."
    assert inbox() == []
    assert command("retry", "1")[0] == 0
    assert world.task().state == "analyze"


def test_pull_merged_just_before_the_merge_ends_the_task(
    world: World, inbox: Messages, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests: list[int] = []

    def refuse_as_merged(number: int, *args: Any, **kwargs: Any) -> Merge:
        requests.append(number)
        world.github.pulls[number]["state"] = "merged"
        return "refused"

    monkeypatch.setattr(world.github, "merge", refuse_as_merged)
    world.planned()
    world.agents.good()
    world.steps(4)

    task = world.task()
    assert (task.state, task.pull, task.resume) == ("merged", 1, None)
    assert not world.loop.step()
    assert requests == [1]
    assert inbox() == []


def test_conflict_at_the_merge_sends_a_message(world: World, inbox: Messages) -> None:
    world.github.mergeable = False
    world.planned()
    world.agents.good()

    world.steps(4)

    assert (world.task().state, world.task().pull) == ("needs_owner", 1)
    assert inbox() == [NEEDS_OWNER]


def test_cancel_during_a_step_sends_no_message(world: World, inbox: Messages) -> None:
    world.add()
    world.agents.add("analyst", summary=QUESTIONS)
    world.agents.during = world.cancel

    world.steps(1)

    assert world.task().state == "cancelled"
    assert inbox() == []


def test_changed_command_counts_without_a_new_start(
    world: World, inbox: Messages, tmp_path: Path
) -> None:
    world.add()
    other = tmp_path / "other"
    save_notify(world, inbox_command(other))
    world.agents.add("analyst", summary=QUESTIONS)

    world.steps(1)

    assert inbox() == []
    assert other.read_text() == f"{NEEDS_OWNER}\n"


@pytest.mark.parametrize(
    ("notify", "reason"),
    [
        (["false", "MARKER"], "exit code 1"),
        (["/no/such/program", "MARKER"], "cannot start"),
        (["/bin/sh", "-c", "sleep 20; true", "MARKER"], "did not finish in 0.3 s"),
    ],
)
def test_loop_goes_on_after_a_failed_message(
    world: World,
    notify: list[str],
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    save_notify(world, notify)
    world.loop = Orchestrator(
        world.config_file,
        world.store,
        world.github,
        lambda config: NotifyCommand(config.notify_command or [], limit_s=0.3),
    )
    world.add()
    world.add()
    for _ in range(2):
        world.agents.add("analyst", summary=QUESTIONS)

    world.steps(2)

    for id in (1, 2):
        task = world.task(id)
        assert (task.state, task.attempt, task.resume) == ("needs_owner", 0, "analyze")
        assert task.note is not None and "Which zero?" in task.note
        causes = [event.cause for event in world.store.timeline(id)]
        assert causes == ["added", "dispatched", "questions"]
        assert f"message needs_owner about task {id} was not sent: {reason}" in (
            caplog.messages
        )
    assert "MARKER" not in caplog.text


def test_without_the_key_no_command_runs(
    world: World,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*_: object) -> None:
        raise AssertionError("no command is configured")

    monkeypatch.setattr("commiteam.orchestrator.__main__.NotifyCommand", forbidden)
    brought_to_wait(world)
    world.github.pulls[1]["state"] = "closed"
    world.loop.refresh()
    world.store.add("Add one", "Support one.")
    world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)

    assert world.task(2).state == "needs_owner"
    assert "message" not in caplog.text


def start_error(
    world: World, monkeypatch: pytest.MonkeyPatch, error: str
) -> Callable[[], None]:
    """Make `run` fail in this way. Return what it does when it has nothing to do."""
    if error == "token":
        source = SimpleNamespace(read=raising(RunError("no token")))
        monkeypatch.setattr(
            "commiteam.orchestrator.__main__.TokenCommand", lambda _: source
        )
    elif error == "roles":
        (world.roles / "engineer.yaml").unlink()
    elif error == "queue":
        with closing(sqlite3.connect(world.store.path, autocommit=True)) as connection:
            connection.execute(f"PRAGMA user_version = {FORMAT + 1}")
    elif error == "github":
        other = {"repo": "owner/other", "token_command": ["false"]}
        return lambda: save_key(world, "github", other)
    return lambda: None


@pytest.mark.parametrize("error", ["token", "roles", "queue", "github"])
def test_error_that_ends_the_loop_sends_one_message(
    world: World,
    run_loop: Callable[..., tuple[int, str]],
    inbox: Messages,
    monkeypatch: pytest.MonkeyPatch,
    error: str,
) -> None:
    idle = start_error(world, monkeypatch, error)

    code, output = run_loop(idle)

    assert code == 1
    assert output.splitlines()[-1].startswith("Error: ")
    assert inbox() == [LOOP_ERROR]


@pytest.mark.parametrize("notify", [None, ["true"], ["false", "MARKER"]])
def test_message_changes_no_output_of_an_error(
    world: World,
    run_loop: Callable[..., tuple[int, str]],
    notify: list[str] | None,
) -> None:
    save_notify(world, notify)
    (world.roles / "engineer.yaml").unlink()

    code, output = run_loop()

    assert code == 1
    [line] = output.splitlines()
    assert line.startswith("Error: the roles cannot be used: ")
    assert "MARKER" not in output


@pytest.mark.parametrize("place", ["start", "work"])
def test_bug_sends_a_message_and_keeps_its_traceback(
    world: World,
    run_loop: Callable[..., tuple[int, str]],
    inbox: Messages,
    monkeypatch: pytest.MonkeyPatch,
    place: str,
) -> None:
    bug = raising(TypeError("a bug"))
    if place == "start":
        monkeypatch.setattr("commiteam.orchestrator.__main__.GitHub", bug)

    with pytest.raises(TypeError, match="a bug"):
        run_loop(bug)

    assert inbox() == [LOOP_ERROR]


def test_ctrl_c_sends_no_message(
    run_loop: Callable[..., tuple[int, str]], inbox: Messages
) -> None:
    code, _ = run_loop(raising(KeyboardInterrupt()))

    assert code == 0
    assert inbox() == []


def test_ctrl_c_during_the_message_keeps_the_error(
    world: World,
    run_loop: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_notify(world, ["true"])
    channel = SimpleNamespace(send=raising(KeyboardInterrupt()))
    monkeypatch.setattr(
        "commiteam.orchestrator.__main__.NotifyCommand", lambda _: channel
    )
    (world.roles / "engineer.yaml").unlink()

    code, output = run_loop()

    assert code == 1
    assert "Error: the roles cannot be used" in output


@pytest.mark.parametrize("upgrade", [False, True])
def test_second_run_sends_no_message(
    world: World,
    run_loop: Callable[..., tuple[int, str]],
    inbox: Messages,
    upgrade: bool,
) -> None:
    if upgrade:
        with closing(sqlite3.connect(world.store.path, autocommit=True)) as connection:
            connection.execute(f"PRAGMA user_version = {FORMAT - 1}")

    with loop_lock(world.state) as free:
        assert free
        code, output = run_loop()

    assert code == 1
    assert ("needs an upgrade" if upgrade else "another loop") in output
    assert inbox() == []


def test_error_of_another_command_sends_no_message(
    command: Callable[..., tuple[int, str]], inbox: Messages
) -> None:
    assert command("cancel", "9")[0] == 1
    assert inbox() == []


@pytest.mark.parametrize(
    ("key", "value"),
    [("notify_command", "notify MARKER"), ("notify_comand", ["MARKER"])],
)
def test_wrong_key_is_named_without_its_value(
    world: World,
    run_loop: Callable[..., tuple[int, str]],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    key: str,
    value: object,
) -> None:
    file = tmp_path / "messages"
    save_notify(world, inbox_command(file))
    good = world.config_file.read_text()

    caplog.set_level(logging.INFO)

    # The loop reads the file again: the last good command still tells the maintainer.
    actions: list[Callable[[], object]] = [
        lambda: save_key(world, key, value),
        lambda: world.config_file.write_text(good),
        raising(KeyboardInterrupt()),
    ]

    def idle() -> None:
        actions.pop(0)()

    code, output = run_loop(idle)

    assert code == 0
    assert key in caplog.text and "MARKER" not in caplog.text + output
    assert "the configuration is correct again" in caplog.text
    assert file.read_text() == f"{CONFIG_WAIT}\n"

    # At the start there is no command to tell with.
    save_key(world, key, value)
    file.unlink()

    code, output = run_loop()

    assert code == 1
    assert key in output and "MARKER" not in output
    assert not file.exists()
