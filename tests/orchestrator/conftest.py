"""Fixtures of the tests with the whole loop that several test files use."""

import io
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from commiteam.orchestrator import (
    machine,
)
from commiteam.orchestrator.__main__ import main
from commiteam.orchestrator.store import (
    SqliteStore,
    Task,
)

from .world import (
    CHANGES,
    OWNER_FEEDBACK,
    Messages,
    Output,
    World,
    git,
    inbox_command,
    save_notify,
    use_github,
    use_token,
    waiting_pull,
)


@pytest.fixture(scope="session")
def ready(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The new repository of a world, made once in each process and then copied."""
    root = tmp_path_factory.mktemp("ready") / "root"
    root.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.name", "owner")
        git(root, "config", "user.email", "owner@example.invalid")
        # Cleanup of git in the background would remove files during a copy.
        no_cleanup = ("-c", "maintenance.auto=false")
        git(root, *no_cleanup, "commit", "-q", "--allow-empty", "-m", "base")
    return root


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ready: Path) -> World:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    return World(tmp_path, monkeypatch, ready)


@pytest.fixture
def command(
    world: World, capsys: pytest.CaptureFixture[str]
) -> Callable[..., tuple[int, str]]:
    def command(*args: str) -> tuple[int, str]:
        capsys.readouterr()
        code = main(["--config", str(world.config_file), *args])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return command


@pytest.fixture
def refused_reviews(world: World) -> Task:
    """The check passed, and the reviewer used up the attempts."""
    world.planned()
    for _ in range(3):
        world.agents.add("engineer")
        world.agents.add("check")
        world.agents.add("reviewer", summary=CHANGES)
    world.steps(9)
    task = world.task()
    assert (task.state, task.attempt, task.resume) == ("needs_owner", 3, "implement")
    return task


@pytest.fixture
def output(world: World, capsys: pytest.CaptureFixture[str]) -> Output:
    """Like command, but with stdout and stderr apart: scripts read stdout."""

    def output(*args: str) -> tuple[int, str, str]:
        capsys.readouterr()
        code = main(["--config", str(world.config_file), *args])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return output


@pytest.fixture
def send_back(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., tuple[int, str]]:
    use_token(monkeypatch)
    monkeypatch.setattr(
        "commiteam.orchestrator.__main__.GitHub", lambda *_: world.github
    )
    monkeypatch.setattr(
        "commiteam.orchestrator.__main__.SqliteStore",
        lambda path: SqliteStore(path, world.clock),
    )

    def send(feedback: str = OWNER_FEEDBACK, id: str = "1") -> tuple[int, str]:
        monkeypatch.setattr("sys.stdin", io.StringIO(feedback))
        return command("send-back", id)

    return send


@pytest.fixture
def linked_pull(world: World) -> None:
    """A waiting PR of a task with an issue."""
    world.save_config(reviewer=None)
    world.store.add("Add zero", "Support zero.", issue=9)
    world.agents.plan()
    world.agents.add("engineer", summary="Original work.")
    world.agents.add("check")
    world.steps(5)


@pytest.fixture
def revision(world: World, send_back: Callable[..., tuple[int, str]]) -> None:
    waiting_pull(world)
    assert send_back()[0] == 0
    world.agents.add("engineer", summary="Revised work.")
    world.agents.add("check")
    world.steps(2)


@pytest.fixture
def start_log(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Callable[[], str]:
    """Start the loop with an empty queue and return its warnings."""

    def start() -> str:
        own = threading.get_ident()

        def stop(seconds: float) -> None:
            # Loops of other threads sleep here too. They are not ours to stop.
            if threading.get_ident() == own:
                raise KeyboardInterrupt
            time.sleep(seconds)

        with monkeypatch.context() as patch:
            # Not time.sleep itself: other threads of the process sleep with it.
            patch.setattr(machine, "time", SimpleNamespace(sleep=stop))
            world.restart()
            caplog.clear()
            with pytest.raises(KeyboardInterrupt):
                world.loop.work()
        return "\n".join(
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        )

    return start


@pytest.fixture
def inbox(world: World, tmp_path: Path) -> Messages:
    """The configuration names a command that keeps each message in a file."""
    file = tmp_path / "messages"
    save_notify(world, inbox_command(file))
    return lambda: file.read_text().splitlines() if file.exists() else []


@pytest.fixture
def run_loop(
    world: World,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., tuple[int, str]]:
    """Run the command `run`. When it has nothing to do, it calls idle."""
    use_github(world, monkeypatch)

    def run_loop(idle: Callable[[], object] = lambda: None) -> tuple[int, str]:
        clock = SimpleNamespace(sleep=lambda _: idle())
        monkeypatch.setattr(machine, "time", clock)
        capfd.readouterr()
        code = main(["--config", str(world.config_file), "run"])
        return code, "".join(capfd.readouterr())

    return run_loop


@pytest.fixture
def clocked(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., str]:
    """A command of the maintainer that reads the clock of the world."""
    name = "commiteam.orchestrator.__main__"
    monkeypatch.setattr(f"{name}.SqliteStore", lambda p: SqliteStore(p, world.clock))
    monkeypatch.setattr(f"{name}.utc_now", world.clock)

    def run_command(*args: str) -> str:
        code, output = command(*args)
        assert code == 0, output
        return output

    return run_command
