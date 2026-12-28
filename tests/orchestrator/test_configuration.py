"""Whole loop: the control configuration and its roles (configuration.py,
token_command.py)."""

import io
import logging
import sys
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from commiteam.orchestrator import (
    machine,
)
from commiteam.orchestrator.__main__ import main
from commiteam.orchestrator.configuration import (
    ConfigError,
    RolesError,
    load_roles,
    read_role,
)
from commiteam.orchestrator.git_host import Merge, MissingBranch
from commiteam.orchestrator.machine import Orchestrator
from commiteam.orchestrator.notify_command import NotifyCommand
from commiteam.orchestrator.step_result import Stop
from commiteam.orchestrator.store import (
    State,
    Task,
)
from commiteam.runner.artifact import Status
from commiteam.runner.config import load_config
from commiteam.runner.process import RunError

from .world import (
    APPROVE,
    CONFIG_WAIT,
    FAR,
    LOOP_ERROR,
    NEEDS_OWNER,
    NEW_REVIEWER,
    PULL_BRANCH,
    QUESTIONS,
    SPEC,
    START,
    Messages,
    World,
    approved,
    brought_to_wait,
    change_role,
    code_roles,
    commit,
    forget,
    open_waiting_pull,
    paused,
    raising,
    ready_to_publish,
    save_key,
    save_merge_rule,
    save_notify,
    save_reserve,
    save_role,
    use_github,
    waiting_pull,
    week_usage,
)


@pytest.mark.parametrize(
    ("name", "agent", "write"),
    [
        ("analyst", "codex", "zones"),
        ("analyst", "shell", []),
        ("architect", "claude", "zones"),
        ("architect", "shell", []),
        ("reviewer", "claude", []),
        ("reviewer", "codex", "zones"),
        ("reviewer", "shell", []),
        ("check", "claude", []),
        ("check", "shell", ["src/**"]),
        ("engineer", "shell", ["src/**"]),
        ("engineer", "claude", []),
    ],
)
def test_wrong_roles_are_refused(
    world: World, name: str, agent: str, write: list[str] | str
) -> None:
    save_role(world.roles, name, agent, write)
    with pytest.raises(ValueError):
        world.restart()
    # The same for a role that changes while the loop works.
    world.add()
    with pytest.raises(ValueError):
        world.loop.step()
    assert world.agents.calls == []


@pytest.mark.parametrize(
    ("name", "agent"),
    [
        ("analyst", "codex"),
        ("architect", "claude"),
        ("check", "shell"),
        ("reviewer", "codex"),
    ],
)
def test_a_role_that_may_append_is_no_reader(
    world: World, name: str, agent: str
) -> None:
    save_role(world.roles, name, agent, [], append=["registry.jsonl"])
    with pytest.raises(ValueError, match="without write"):
        world.restart()


@pytest.mark.parametrize("field", ["mounts", "write_mounts"])
def test_check_gets_no_host_folder(world: World, field: str) -> None:
    path = world.roles / "check.yaml"
    role = yaml.safe_load(path.read_text())
    path.write_text(yaml.safe_dump(role | {field: ["/data"]}))
    with pytest.raises(ValueError, match="host folders"):
        world.restart()


# The loop waits while a file of the maintainer is wrong

Action = Callable[[], object]


CORRECT = "the configuration is correct again, the loop goes on"


WAITS = "the loop waits until the configuration is correct: "


@pytest.fixture
def looks(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Callable[..., None]:
    """Run the loop of the world. Each time it can sleep, it does the next action.
    After the last one it stops."""
    caplog.set_level(logging.INFO)

    def looks(*actions: Action) -> None:
        left = list(actions)

        def sleep(seconds: float) -> None:
            assert seconds == 60
            if not left:
                raise KeyboardInterrupt
            left.pop(0)()

        monkeypatch.setattr(machine, "time", SimpleNamespace(sleep=sleep))
        with pytest.raises(KeyboardInterrupt):
            world.loop.work()
        assert not left

    return looks


def nothing() -> None:
    pass


def keep_files(world: World) -> Action:
    """Return what puts the present files back."""
    files = [world.config_file, *world.roles.iterdir()]
    texts = {file: file.read_text() for file in files}

    def put_back() -> None:
        for file, text in texts.items():
            file.unlink(missing_ok=True)  # It can be a link by now.
            file.write_text(text)

    return put_back


def edit_role(world: World, name: str, **changes: Any) -> None:
    file = world.roles / f"{name}.yaml"
    file.write_text(yaml.safe_dump(yaml.safe_load(file.read_text()) | changes))


def change_config(world: World, key: str, value: object) -> None:
    save_key(world, key, value)


def without_sandbox(world: World, agent: str) -> None:
    config = yaml.safe_load(world.config_file.read_text())
    del config["sandboxes"][agent]
    world.config_file.write_text(yaml.safe_dump(config))


def move_config_into_project(world: World) -> None:
    inside = world.root / "config.yaml"
    inside.write_text(world.config_file.read_text())
    world.config_file.unlink()
    world.config_file.symlink_to(inside)


# Each mistake and the words of the log that name it.
MISTAKES: dict[str, tuple[Callable[[World], object], str]] = {
    "reserve": (
        lambda w: save_reserve(
            w, {"seven_day": {"used_percent": 0.9, "hours_before_reset": 24}}
        ),
        "reserve.seven_day.used_percent",
    ),
    "not YAML": (
        lambda w: w.config_file.write_text("repo: ["),
        "cannot read the configuration",
    ),
    "no file": (lambda w: w.config_file.unlink(), "cannot read the configuration"),
    "a value that YAML cannot build": (
        lambda w: w.config_file.write_text("repo: !!timestamp foo"),
        "YAML cannot build a value",
    ),
    "role not YAML": (
        lambda w: (w.roles / "engineer.yaml").write_text("agent: ["),
        "role 'engineer'",
    ),
    "no prompt": (lambda w: (w.roles / "prompt.md").unlink(), "prompt.md"),
    "same model": (
        lambda w: code_roles(w, "claude-a", "claude-a"),
        "have the same model 'claude-a'",
    ),
    "no sandbox": (
        lambda w: without_sandbox(w, "shell"),
        "role 'check': the configuration has no sandbox for 'shell'",
    ),
    "overlap": (
        lambda w: edit_role(w, "engineer", mounts=[str(w.state)]),
        "role 'engineer': the host folder",
    ),
    "configuration in the project": (
        move_config_into_project,
        "the roles cannot be used: the configuration must be outside the repository",
    ),
}


@pytest.mark.parametrize("mistake", MISTAKES)
def test_loop_waits_for_correct_files_and_goes_on(
    world: World,
    looks: Callable[..., None],
    inbox: Messages,
    caplog: pytest.LogCaptureFixture,
    mistake: str,
) -> None:
    make, words = MISTAKES[mistake]
    put_back = keep_files(world)
    saved: list[object] = []

    def queue() -> object:
        return world.task(), world.store.timeline(1), world.runs()

    def break_files() -> None:
        world.add()
        saved.append(queue())
        make(world)

    def correct() -> None:
        assert queue() == saved[0] and world.agents.calls == []
        assert inbox() == [CONFIG_WAIT]
        put_back()
        world.agents.add("analyst", summary=QUESTIONS)

    looks(break_files, nothing, nothing, correct)

    assert world.task().state == "needs_owner" and world.task().attempt == 0
    assert inbox() == [CONFIG_WAIT, NEEDS_OWNER]
    [wrong] = [m for m in caplog.messages if m.startswith(WAITS)]
    assert words in wrong
    assert caplog.messages.count(CORRECT) == 1


def misplaced_command(world: World) -> None:
    """Put a line of config.yaml with a secret into a role file."""
    edit_role(world, "engineer", notify_command=["curl", "MARKER"])


# What names the mistake of misplaced_command().
MISPLACED = ("role 'engineer'", "notify_command", "Extra inputs are not permitted")


def test_loop_and_status_show_no_value_of_a_role_file(
    world: World,
    looks: Callable[..., None],
    command: Callable[..., tuple[int, str]],
    inbox: Messages,
    caplog: pytest.LogCaptureFixture,
) -> None:
    put_back = keep_files(world)
    saved: list[object] = []

    def queue() -> object:
        return world.task(), world.store.timeline(1), world.runs()

    def break_file() -> None:
        world.add()
        saved.append(queue())
        misplaced_command(world)

    def correct() -> None:
        for _ in range(2):
            code, status = command("status")
            assert code == 0 and all(word in status for word in MISPLACED)
            assert "MARKER" not in status
        assert queue() == saved[0] and world.agents.calls == []
        assert inbox() == [CONFIG_WAIT]
        put_back()
        world.agents.add("analyst", summary=QUESTIONS)

    looks(break_file, nothing, nothing, correct)

    assert world.task().state == "needs_owner" and world.task().attempt == 0
    [wrong] = wrong_roles(caplog)
    assert all(word in wrong for word in MISPLACED)
    assert "MARKER" not in caplog.text


def test_refused_start_shows_no_value_of_a_role_file(
    world: World,
    run_loop: Callable[..., tuple[int, str]],
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    misplaced_command(world)
    capfd.readouterr()

    for _ in range(2):
        code, output = run_loop()

        assert code == 1 and all(word in output for word in MISPLACED)
        # read_role() does not name the role a second time.
        assert output.count("role 'engineer'") == 1
        assert "MARKER" not in output + caplog.text


def test_wrong_reserve_value_while_the_reserve_holds_the_task(
    world: World,
    looks: Callable[..., None],
    command: Callable[..., tuple[int, str]],
    inbox: Messages,
    caplog: pytest.LogCaptureFixture,
) -> None:
    save_reserve(world)
    world.agents.usage = week_usage()
    world.planned()
    saved: list[object] = []

    def queue() -> object:
        return world.task(), world.store.timeline(1), world.runs()

    def used_percent(value: float) -> Action:
        rule = {"used_percent": value, "hours_before_reset": 24}
        return lambda: save_reserve(world, {"seven_day": rule})

    def break_file() -> None:
        saved.append(queue())
        used_percent(0.9)()

    def correct() -> None:
        assert queue() == saved[0] and len(world.agents.calls) == 2
        assert inbox() == [CONFIG_WAIT]
        code, status = command("status")
        assert code == 1 and "used_percent" in status and status.count("\n") > 0
        assert "1 |" not in status
        used_percent(90)()
        world.agents.good()

    looks(break_file, nothing, correct)

    assert world.task().state == "merged"
    assert inbox() == [CONFIG_WAIT]
    assert CORRECT in caplog.messages


def test_one_message_for_each_wait(
    world: World,
    looks: Callable[..., None],
    inbox: Messages,
    caplog: pytest.LogCaptureFixture,
) -> None:
    put_back = keep_files(world)

    def only_a_role_is_wrong() -> None:
        put_back()
        (world.roles / "engineer.yaml").write_text("agent: [")
        world.add()

    def still_one_wait() -> None:
        assert inbox() == [CONFIG_WAIT] and CORRECT not in caplog.messages
        put_back()
        world.agents.add("analyst", summary=QUESTIONS)

    looks(
        lambda: world.config_file.write_text("repo: ["),
        only_a_role_is_wrong,
        nothing,
        still_one_wait,
        lambda: change_config(world, "reserve", "wrong"),
        put_back,
    )

    assert inbox() == [CONFIG_WAIT, NEEDS_OWNER, CONFIG_WAIT]
    assert caplog.messages.count(CORRECT) == 2
    assert len([m for m in caplog.messages if m.startswith(WAITS)]) == 3


def test_mistake_during_the_step_that_ended_a_wait_is_told_again(
    world: World,
    looks: Callable[..., None],
    inbox: Messages,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put_back = keep_files(world)
    refresh = world.loop.refresh
    corrected_in_the_look = False

    def refresh_after_a_correction() -> None:
        if corrected_in_the_look:
            put_back()
        refresh()

    def correct_later() -> None:
        nonlocal corrected_in_the_look
        corrected_in_the_look = True
        world.agents.add("analyst", summary=SPEC)
        world.agents.during = break_again

    def break_again() -> None:
        nonlocal corrected_in_the_look
        corrected_in_the_look = False
        (world.roles / "engineer.yaml").write_text("agent: [")

    def break_first() -> None:
        world.add()
        break_again()

    monkeypatch.setattr(world.loop, "refresh", refresh_after_a_correction)

    looks(break_first, correct_later, nothing)

    assert world.task().state == "design" and world.task().spec == "Zero is valid."
    assert inbox() == [CONFIG_WAIT, CONFIG_WAIT]


def test_mistake_just_when_a_step_starts(
    world: World,
    looks: Callable[..., None],
    inbox: Messages,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The files become wrong after the look at the PRs and before the step."""
    world.add()
    before = world.task(), world.store.timeline(1)
    put_back = keep_files(world)
    refresh = world.loop.refresh

    def refresh_then_break() -> None:
        monkeypatch.setattr(world.loop, "refresh", refresh)
        refresh()
        world.config_file.write_text("repo: [")

    def correct() -> None:
        assert (world.task(), world.store.timeline(1)) == before
        put_back()
        world.agents.add("analyst", summary=QUESTIONS)

    monkeypatch.setattr(world.loop, "refresh", refresh_then_break)

    looks(correct)

    assert world.task().state == "needs_owner"
    assert inbox() == [CONFIG_WAIT, NEEDS_OWNER]


def test_roles_become_wrong_before_the_start_warnings(
    world: World, looks: Callable[..., None], inbox: Messages
) -> None:
    world.restart()  # The loop has the command for messages from its start.
    world.add()
    put_back = keep_files(world)
    (world.roles / "engineer.yaml").unlink()

    def correct() -> None:
        assert world.task().fresh
        put_back()
        world.agents.add("analyst", summary=QUESTIONS)

    looks(correct)

    assert inbox() == [CONFIG_WAIT, NEEDS_OWNER]


def test_no_pause_ends_while_the_roles_are_wrong(
    world: World, looks: Callable[..., None], inbox: Messages
) -> None:
    world.planned()
    world.agents.resets_at = START + timedelta(days=5)
    world.agents.add("engineer", "limit", "Out of the limit")
    world.steps(1)
    world.agents.resets_at = None
    paused = world.task()
    save_role(world.roles, "engineer", "claude", "zones", model="claude-new")
    put_back = keep_files(world)
    (world.roles / "check.yaml").unlink()

    def correct() -> None:
        assert world.task() == paused
        put_back()
        world.agents.add("engineer")
        world.agents.add("check")
        world.agents.add("reviewer", summary=APPROVE)

    looks(correct)

    assert world.task().state == "merged"
    assert inbox() == [CONFIG_WAIT]


def test_show_while_a_step_runs_and_the_roles_became_wrong(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.add()
    world.agents.add("analyst", summary=SPEC)
    shown: list[tuple[int, str]] = []

    def break_a_role_and_show() -> None:
        unknown_effort(world)
        shown.append(command("show", "1"))

    world.agents.during = break_a_role_and_show

    world.steps(1)

    [(code, output)] = shown
    assert code == 0
    assert "No new step that needs roles starts" in output
    assert "cannot start" not in output
    assert (world.task().state, world.runs()) == ("design", 1)
    assert world.task().spec is not None


# Wrong roles are told during a pause too


def unknown_effort(world: World) -> None:
    """Give the reviewer a model of Claude with an effort that Claude refuses."""
    change_role(world, "reviewer", *NEW_REVIEWER, effort="minimal")


def saved_work(world: World) -> tuple[object, ...]:
    calls = len(world.agents.calls)
    return world.store.tasks(), world.store.timeline(1), world.runs(), calls


def wrong_roles(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m for m in caplog.messages if m.startswith(WAITS)]


def test_wrong_role_during_a_pause_is_told_once_and_a_new_model_goes_on(
    world: World,
    looks: Callable[..., None],
    command: Callable[..., tuple[int, str]],
    inbox: Messages,
    caplog: pytest.LogCaptureFixture,
) -> None:
    paused(world, "review")
    world.add()
    before, calls = saved_work(world), len(world.agents.calls)

    def correct() -> None:
        assert saved_work(world) == before and inbox() == [CONFIG_WAIT]
        [wrong] = wrong_roles(caplog)
        assert "role 'reviewer'" in wrong and "accepts effort" in wrong
        code, status = command("status")
        assert code == 0 and "role 'reviewer'" in status and "accepts effort" in status
        change_role(world, "reviewer", *NEW_REVIEWER)
        world.agents.add("reviewer", summary=APPROVE)
        world.agents.add("analyst", summary=QUESTIONS)

    looks(lambda: unknown_effort(world), nothing, correct)

    assert [call[0] for call in world.agents.calls[calls:]] == [
        "reviewer",
        "analyst",
    ]
    assert world.task(1).state == "merged" and world.clock.time < FAR
    assert inbox() == [CONFIG_WAIT, "needs_owner: task 2. Look: show 2"]
    assert len(wrong_roles(caplog)) == 1 and caplog.messages.count(CORRECT) == 1


@pytest.mark.parametrize(
    "case", ["the same model", "another role", "pause of an error", "old record"]
)
def test_correction_that_keeps_the_pause(
    world: World,
    looks: Callable[..., None],
    inbox: Messages,
    caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    if case == "pause of an error":
        world.planned()
        world.agents.add("engineer")
        world.agents.add("check")
        world.agents.add("reviewer", "error", "no network")
        world.steps(3)
    else:
        paused(world, "review")
    if case == "old record":
        forget(world, "review", "model")
    until = world.task().not_before
    assert until is not None
    put_back = keep_files(world)
    before = saved_work(world)

    def break_file() -> None:
        if case == "another role":
            (world.roles / "architect.yaml").write_text("agent: [")
        else:
            unknown_effort(world)

    def correct() -> None:
        assert inbox() == [CONFIG_WAIT]
        put_back()
        if case == "pause of an error":
            change_role(world, "reviewer", "claude", "third-model")
        elif case == "old record":
            change_role(world, "reviewer", "codex", "new-model")

    def almost_due() -> None:
        world.clock.time = until - timedelta(seconds=1)

    def due() -> None:
        assert saved_work(world) == before
        world.clock.time = until
        world.agents.add("reviewer", summary=APPROVE)

    looks(break_file, nothing, correct, almost_due, due)

    assert world.task().state == "merged"
    assert inbox() == [CONFIG_WAIT]
    assert len(wrong_roles(caplog)) == 1 and caplog.messages.count(CORRECT) == 1


def test_changed_mistake_and_a_new_wait_during_one_pause(
    world: World,
    looks: Callable[..., None],
    inbox: Messages,
    caplog: pytest.LogCaptureFixture,
) -> None:
    paused(world, "review")
    put_back = keep_files(world)

    def another_mistake() -> None:
        assert len(wrong_roles(caplog)) == 1
        put_back()
        (world.roles / "engineer.yaml").write_text("agent: [")

    def correct() -> None:
        assert len(wrong_roles(caplog)) == 2 and inbox() == [CONFIG_WAIT]
        put_back()

    def break_again() -> None:
        unknown_effort(world)

    looks(break_again, another_mistake, correct, break_again)

    assert inbox() == [CONFIG_WAIT, CONFIG_WAIT]
    assert caplog.messages.count(CORRECT) == 1
    assert world.task().not_before == FAR


def test_pause_ends_while_the_roles_stay_wrong(
    world: World,
    looks: Callable[..., None],
    inbox: Messages,
    caplog: pytest.LogCaptureFixture,
) -> None:
    paused(world, "review")
    put_back = keep_files(world)
    before = saved_work(world)

    def due() -> None:
        assert inbox() == [CONFIG_WAIT]  # Told long before the pause ends.
        world.clock.time = FAR

    def correct() -> None:
        assert saved_work(world) == before and inbox() == [CONFIG_WAIT]
        put_back()
        world.agents.add("reviewer", summary=APPROVE)

    looks(lambda: unknown_effort(world), due, nothing, correct)

    assert world.task().state == "merged"
    assert inbox() == [CONFIG_WAIT] and len(wrong_roles(caplog)) == 1


def test_wrong_role_during_a_pause_without_a_message_or_a_loop(
    world: World,
    looks: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    save_notify(world, ["false"])
    paused(world, "review")

    # The message fails, and then the loop stops during the wait.
    looks(lambda: unknown_effort(world), nothing)

    assert [m for m in caplog.messages if "was not sent" in m] == [
        "message config_wait was not sent: exit code 1"
    ]
    change_role(world, "reviewer", *NEW_REVIEWER)
    world.restart()
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)
    assert world.task().state == "publish" and world.clock.time < FAR


def test_cancel_while_the_roles_are_wrong_during_a_pause(
    world: World, looks: Callable[..., None], inbox: Messages
) -> None:
    paused(world, "review")
    put_back = keep_files(world)
    calls = len(world.agents.calls)

    looks(lambda: unknown_effort(world), world.cancel, put_back)

    assert world.task().state == "cancelled" and len(world.agents.calls) == calls
    assert inbox() == [CONFIG_WAIT]


def test_paused_publication_is_told_and_still_goes_on(
    world: World, looks: Callable[..., None], inbox: Messages
) -> None:
    approved(world, {"src/a.py": "task"})
    until = world.clock.time + timedelta(minutes=30)
    assert world.store.update(world.task(), not_before=until)

    def due() -> None:
        assert world.task().state == "publish" and inbox() == [CONFIG_WAIT]
        world.clock.time = until

    looks((world.roles / "reviewer.yaml").unlink, due)

    assert world.task().state == "merged"
    assert inbox() == [CONFIG_WAIT]


def test_wrong_role_with_an_empty_queue_is_not_told(
    world: World,
    looks: Callable[..., None],
    inbox: Messages,
    caplog: pytest.LogCaptureFixture,
) -> None:
    looks(lambda: unknown_effort(world), nothing)

    assert inbox() == [] and wrong_roles(caplog) == []


def test_wrong_configuration_stops_the_looks_at_prs_and_the_digest(
    world: World, looks: Callable[..., None], inbox: Messages
) -> None:
    brought_to_wait(world)
    put_back = keep_files(world)
    digests: list[list[Path]] = []

    def written() -> list[Path]:
        return sorted((world.state / "digests").glob("*"))

    def break_file() -> None:
        world.config_file.write_text("repo: [")
        world.github.pulls[1]["state"] = "closed"
        world.clock.time += timedelta(days=7)
        digests.append(written())

    def correct() -> None:
        assert world.task().state == "waits_merge" and written() == digests[0]
        put_back()

    looks(break_file, nothing, correct)

    assert world.task().state == "cancelled"
    assert written() != digests[0]


@pytest.mark.parametrize(
    ("notify", "warning"),
    [
        (None, None),
        (["false", "MARKER"], "exit code 1"),
        (["/bin/sh", "-c", "sleep 20; true", "MARKER"], "did not finish in 0.3 s"),
    ],
)
def test_wait_goes_on_without_a_message(
    world: World,
    looks: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    notify: list[str] | None,
    warning: str | None,
) -> None:
    save_notify(world, notify)
    world.loop = Orchestrator(
        world.config_file,
        world.store,
        world.github,
        lambda config: (
            NotifyCommand(config.notify_command, limit_s=0.3)
            if config.notify_command
            else None
        ),
    )
    put_back = keep_files(world)

    looks(lambda: world.config_file.write_text("repo: ["), nothing, put_back)

    sent = [m for m in caplog.messages if "was not sent" in m]
    expected = [f"message config_wait was not sent: {warning}"] if warning else []
    assert sent == expected
    assert CORRECT in caplog.messages and "MARKER" not in caplog.text


@pytest.mark.parametrize(
    "mistake", ["not YAML", "role not YAML", "no sandbox", "overlap"]
)
def test_mistake_that_only_run_meets(
    world: World, looks: Callable[..., None], inbox: Messages, mistake: str
) -> None:
    """The files become wrong after the checks of the loop, and run() fails."""
    world.add()
    put_back = keep_files(world)

    def break_and_fail() -> None:
        world.agents.before = nothing
        MISTAKES[mistake][0](world)
        raise ValueError("run() refuses the files")

    def correct() -> None:
        task = world.task()
        assert (task.state, task.attempt, task.not_before) == ("analyze", 0, None)
        assert world.runs() == 0 and len(world.agents.calls) == 1
        put_back()
        world.agents.add("analyst", summary=QUESTIONS)

    world.agents.before = break_and_fail

    looks(correct)

    assert world.task().state == "needs_owner"
    assert inbox() == [CONFIG_WAIT, NEEDS_OWNER]


def test_check_that_run_refused_keeps_the_commit_of_the_platform(
    world: World, looks: Callable[..., None]
) -> None:
    world.planned()
    world.agents.add("engineer")
    world.steps(1)
    put_back = keep_files(world)
    saved: list[Task] = []

    def break_and_fail() -> None:
        world.agents.before = nothing
        world.config_file.write_text("repo: [")
        raise RunError("run() failed")

    def correct() -> None:
        saved.append(world.task())
        assert len(saved[0].platform_commits) == 1
        put_back()
        world.agents.add("check")
        world.agents.add("reviewer", summary=APPROVE)

    world.agents.before = break_and_fail

    looks(correct)

    task = world.task()
    assert (task.state, task.attempt) == ("merged", 0)
    assert task.platform_commits == saved[0].platform_commits
    assert task.head_sha == saved[0].head_sha


@pytest.mark.parametrize("error", [RunError("another run is active"), TypeError("bug")])
def test_error_of_run_with_correct_files_is_handled_as_before(
    world: World, inbox: Messages, error: Exception
) -> None:
    world.add()
    world.agents.before = raising(error)

    if isinstance(error, TypeError):
        with pytest.raises(TypeError, match="bug"):
            world.loop.step()
    else:
        assert world.loop.step()
        assert world.task().not_before is not None
    assert inbox() == []


def test_other_destination_met_after_run_is_no_pause(world: World) -> None:
    world.add()

    def move_and_fail() -> None:
        change_config(world, "repo", "/elsewhere")
        raise RunError("run() failed")

    world.agents.before = move_and_fail

    with pytest.raises(RunError, match="restart the loop"):
        world.loop.step()

    assert (world.task().not_before, world.task().note) == (None, None)


def test_other_destination_during_a_wait_ends_the_loop(
    world: World, run_loop: Callable[..., tuple[int, str]], inbox: Messages
) -> None:
    good = world.config_file.read_text()

    def move() -> None:
        world.config_file.write_text(good)
        change_config(world, "repo", "/elsewhere")

    actions = [lambda: world.config_file.write_text("repo: ["), move]

    def idle() -> None:
        actions.pop(0)()

    code, output = run_loop(idle)

    assert code == 1 and "restart the loop" in output
    assert inbox() == [CONFIG_WAIT, LOOP_ERROR]


@pytest.mark.parametrize(
    ("status", "state"), [("ok", "design"), ("limit", "analyze"), ("error", "analyze")]
)
def test_result_is_saved_if_the_files_became_wrong_during_the_run(
    world: World, status: Status, state: State
) -> None:
    world.add()
    world.agents.add("analyst", status, SPEC)
    world.agents.during = lambda: world.config_file.write_text("repo: [")

    world.steps(1)

    assert (world.task().state, world.runs()) == (state, 1)
    assert (world.task().not_before is None) == (status == "ok")
    with pytest.raises(ConfigError, match="cannot read the configuration"):
        world.loop.step()


def test_proven_work_is_published_while_the_roles_are_wrong(
    world: World, looks: Callable[..., None], inbox: Messages
) -> None:
    approved(world, {"src/a.py": "new\n"})
    (world.roles / "engineer.yaml").unlink()

    looks()

    assert world.task().state == "merged"
    assert inbox() == [CONFIG_WAIT]


@pytest.mark.parametrize("pull", ["new", "open"])
def test_publishing_that_needs_a_moved_base_does_not_start_with_wrong_roles(
    world: World,
    looks: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    pull: str,
) -> None:
    if pull == "open":
        returned_to_publish(world)
    else:
        approved(world, {"src/a.py": "new\n"})
    world.github.move_base()
    before = world.task(), world.store.timeline(1), world.runs()
    put_back = keep_files(world)
    (world.roles / "engineer.yaml").unlink()

    def correct() -> None:
        assert (world.task(), world.store.timeline(1), world.runs()) == before
        put_back()
        world.agents.add("check")
        world.agents.add("reviewer", summary=APPROVE)

    looks(nothing, nothing, correct)

    # The maintainer merges an update of an open PR that they sent back.
    assert world.task().state == ("merged" if pull == "new" else "waits_merge")
    assert len(world.task().base_moves) == 1
    assert len([m for m in caplog.messages if m.startswith(WAITS)]) == 1


def test_returned_work_on_the_same_base_is_published_with_wrong_roles(
    world: World, looks: Callable[..., None]
) -> None:
    returned_to_publish(world)
    head = world.task().head_sha
    (world.roles / "engineer.yaml").unlink()

    looks()

    assert world.task().state == "waits_merge"
    assert world.github.pushed[PULL_BRANCH] == head


@pytest.mark.parametrize(
    ("error", "raised", "words"),
    [
        (MissingBranch("main was deleted"), Stop, "no longer exists"),
        (RunError("fetch: no network"), RunError, "no network"),
    ],
    ids=["deleted", "unreachable"],
)
def test_publishing_without_a_readable_base_needs_no_roles(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    raised: type[Exception],
    words: str,
) -> None:
    approved(world, {"src/a.py": "new\n"})
    monkeypatch.setattr(world.github, "fetch", raising(error))
    with pytest.raises(raised, match=words):
        world.loop.publisher.carries_moved_base(world.task())

    # Publishing meets the problem of the base itself: the work must not wait
    # for a correction of the roles first.
    assert world.loop._publishing_carries(world.task()) is False


def test_base_that_moves_after_the_start_of_publishing_waits_after_one_dispatch(
    world: World, looks: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    approved(world, {"src/a.py": "new\n"})
    put_back = keep_files(world)
    (world.roles / "engineer.yaml").unlink()
    merge = world.github.merge

    def merge_on_a_moved_base(*args: Any, **kwargs: Any) -> Merge:
        monkeypatch.setattr(world.github, "merge", merge)
        world.github.move_base()
        return merge(*args, **kwargs)

    monkeypatch.setattr(world.github, "merge", merge_on_a_moved_base)

    def correct() -> None:
        events = world.store.timeline(1)
        dispatched = [
            e for e in events if (e.step, e.cause) == ("publish", "dispatched")
        ]
        assert len(dispatched) == 1 and world.task().state == "publish"
        put_back()
        world.agents.add("check")
        world.agents.add("reviewer", summary=APPROVE)

    looks(nothing, nothing, correct)

    assert world.task().state == "merged"


def returned_to_publish(world: World) -> None:
    """A task with an open PR whose revision has its approval."""
    waiting_pull(world, reviewer="reviewer")
    world.loop.send_back(world.task(), "Add one.")
    world.agents.good()
    world.steps(3)
    assert (world.task().state, world.task().pull) == ("publish", 1)


def test_waiting_pulls_while_the_roles_are_wrong(
    world: World, looks: Callable[..., None]
) -> None:
    world.save_config(reviewer=None)
    open_waiting_pull(world)
    open_waiting_pull(world)
    first = world.task(1)
    world.github.move_base()
    put_back = keep_files(world)
    (world.roles / "engineer.yaml").unlink()
    world.clock.time += timedelta(days=7)

    def correct() -> None:
        assert world.task(1) == first
        assert world.task(2).base_warning is not None
        assert list((world.state / "digests").glob("*"))
        put_back()
        world.agents.add("check")
        world.agents.add("check")

    looks(nothing, correct)

    assert world.task(1).state == "waits_merge"
    assert world.task(1).base_sha == world.github.base


def test_commands_during_a_wait_count_after_it(
    world: World,
    looks: Callable[..., None],
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.add()
    put_back = keep_files(world)
    (world.roles / "engineer.yaml").unlink()

    def commands() -> None:
        assert command("cancel", "1")[0] == 0
        world.add()

    def correct() -> None:
        put_back()
        world.agents.add("analyst", summary=QUESTIONS)

    looks(commands, correct)

    assert [world.task(id).state for id in (1, 2)] == ["cancelled", "needs_owner"]


# What load_roles() refuses like run()


def refusal(world: World) -> str:
    with pytest.raises(RolesError) as error:
        load_roles(load_config(world.config_file), world.config_file)
    return error.value.problem


@pytest.mark.parametrize(
    ("change", "role"), [("entry removed", "analyst"), ("agent changed", "engineer")]
)
def test_role_without_a_sandbox_is_refused(
    world: World, change: str, role: str
) -> None:
    without_sandbox(world, "codex")
    if change == "agent changed":
        # No role had codex before this change.
        save_role(world.roles, "analyst", "claude", [])
        save_role(world.roles, "reviewer", "claude", [], model="claude-b")
        save_role(world.roles, "engineer", "codex", "zones")

    assert refusal(world) == (
        f"role '{role}': the configuration has no sandbox for 'codex'"
    )


@pytest.mark.parametrize("place", ["root", "state", "configuration", "platform"])
def test_host_folder_at_a_protected_place_is_refused(world: World, place: str) -> None:
    folders = {
        "root": world.root,
        "state": world.state,
        "configuration": world.config_file.parent,
        "platform": Path(__file__).parents[2],
    }
    folder = str(folders[place])
    edit_role(world, "engineer", mounts=[folder])

    assert refusal(world) == (
        f"role 'engineer': the host folder {folder} overlaps {folder}"
    )


@pytest.mark.parametrize("how", ["inside", "around", "link"])
def test_host_folder_that_overlaps_the_state_folder_is_refused(
    world: World, tmp_path: Path, how: str
) -> None:
    link = tmp_path / "link"
    link.symlink_to(world.state)
    folder = {"inside": world.state / "tasks", "around": tmp_path, "link": link}[how]
    save_role(world.roles, "check", "shell", [])
    edit_role(world, "engineer", mounts=[str(folder)])

    assert "role 'engineer': the host folder" in refusal(world)


def test_workflow_rules_refuse_a_write_mount_first(world: World) -> None:
    job = {"write": ["src"], "write_mounts": [str(world.root)]}
    edit_role(world, "check", **job)
    # The rules of the workflow come first: a check must not write.
    assert "must be a shell without write" in refusal(world)


def test_host_folder_apart_and_a_broken_unused_role_are_allowed(
    world: World, tmp_path: Path
) -> None:
    edit_role(world, "engineer", mounts=[str(tmp_path / "data")])
    (world.roles / "unused.yaml").write_text("agent: [")

    assert load_roles(load_config(world.config_file), world.config_file)


@pytest.mark.parametrize("tag", ["!!bool foo", '!!int ""', "!!timestamp foo"])
def test_role_value_that_yaml_cannot_build(world: World, tag: str) -> None:
    (world.roles / "engineer.yaml").write_text(f"agent: {tag}")

    with pytest.raises(ValueError, match="role 'engineer': YAML cannot build a value"):
        read_role(world.roles, "engineer")


@pytest.mark.parametrize(
    "mistake", ["no sandbox", "overlap", "configuration in the project"]
)
def test_start_refuses_what_run_would_refuse(
    world: World,
    run_loop: Callable[..., tuple[int, str]],
    capfd: pytest.CaptureFixture[str],
    inbox: Messages,
    mistake: str,
) -> None:
    make, words = MISTAKES[mistake]
    make(world)
    capfd.readouterr()

    code = main(["--config", str(world.config_file), "status"])

    status = capfd.readouterr().out
    assert code == 0 and "no step that needs them starts" in status
    assert words.removeprefix("the roles cannot be used: ") in status
    assert "`run` stops" not in status

    code, output = run_loop()

    assert code == 1 and "Error: the roles cannot be used" in output
    assert inbox() == [LOOP_ERROR]


def test_send_back_is_refused_while_the_roles_are_wrong(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_github(world, monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Add one."))
    brought_to_wait(world)
    before = world.task(), world.store.timeline(1)
    put_back = keep_files(world)
    without_sandbox(world, "shell")

    code, output = command("send-back", "1")

    assert code == 1 and "no sandbox for 'shell'" in output
    assert "Correct the roles or config.yaml" in output
    assert (world.task(), world.store.timeline(1)) == before

    put_back()
    monkeypatch.setattr(sys, "stdin", io.StringIO("Add one."))
    assert command("send-back", "1")[0] == 0
    assert world.task().state == "implement"


def test_pull_changed_during_a_wait_is_not_carried_forward(
    world: World, looks: Callable[..., None]
) -> None:
    head = waiting_pull(world)
    world.github.move_base()
    put_back = keep_files(world)
    (world.roles / "engineer.yaml").unlink()

    def change_and_correct() -> None:
        world.github.pushed[PULL_BRANCH] = commit(world.root, head, "other")
        put_back()

    looks(change_and_correct)

    assert world.task().state == "needs_owner"
    assert world.github.merges == []


def test_failed_check_is_saved_if_the_files_became_wrong_during_it(
    world: World,
) -> None:
    world.planned()
    world.agents.add("engineer")
    world.steps(1)
    world.agents.add("check", "failed", "red")
    world.agents.during = lambda: (world.roles / "check.yaml").write_text("agent: [")

    world.steps(1)

    task = world.task()
    assert (task.state, task.attempt) == ("implement", 1)
    assert task.feedback is not None and "red" in task.feedback
    with pytest.raises(RolesError, match="role 'check'"):
        world.loop.step()


def test_start_after_a_stop_during_a_wait(
    world: World, run_loop: Callable[..., tuple[int, str]], inbox: Messages
) -> None:
    world.add()
    # It waits for the maintainer, so the loop has nothing to do and sleeps.
    assert world.store.update(world.task(), state="needs_owner")
    before = world.task(), world.store.timeline(1)
    put_back = keep_files(world)

    def break_file() -> None:
        world.config_file.write_text("repo: [")

    def stop() -> None:
        raise KeyboardInterrupt

    actions: list[Action] = [break_file, stop]

    def idle() -> None:
        actions.pop(0)()

    assert run_loop(idle)[0] == 0
    assert run_loop()[0] == 1
    assert (world.task(), world.store.timeline(1)) == before

    put_back()
    assert run_loop(stop)[0] == 0
    assert inbox() == [CONFIG_WAIT]


def test_start_log_leaves_the_sleep_of_other_threads(
    world: World,
    start_log: Callable[[], str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ready: Path,
) -> None:
    code_roles(world, "claude-a", "claude-b")  # A warning to return.
    other = World(tmp_path / "other", monkeypatch, ready)  # Its own state folder.
    monkeypatch.setattr(machine, "IDLE_S", 0.001)
    slept: list[str] = []

    def sleep() -> None:
        time.sleep(0.001)
        slept.append("thread")
        # One idle look, so one sleep. The next look ends the loop.
        looks = iter([False])
        monkeypatch.setattr(other.loop, "_look", lambda: next(looks))
        with pytest.raises(StopIteration):
            other.loop.work()
        slept.append("another loop")

    # The loop checks the store while start_log controls its sleep.
    def sleep_in_another_thread() -> None:
        thread = threading.Thread(target=sleep)
        thread.start()
        thread.join()

    monkeypatch.setattr(world.store, "check", sleep_in_another_thread)

    first, second = start_log(), start_log()

    assert slept == ["thread", "another loop"] * 2
    assert "claude-a" in first and first == second


def test_loop_does_not_merge_with_a_wrong_merge_rule(
    world: World, looks: Callable[..., None], inbox: Messages
) -> None:
    ready_to_publish(world)
    before = world.task(), world.runs()
    save_merge_rule(world, "automatic")

    def correct() -> None:
        assert inbox() == [CONFIG_WAIT]
        assert (world.task(), world.runs()) == before
        assert (world.github.pushed, world.github.merges) == ({}, [])
        save_merge_rule(world, "manual")

    looks(correct)

    assert world.task().state == "waits_merge"
    assert list(world.github.pulls) == [1]
    assert world.github.merges == []
