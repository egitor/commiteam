"""Whole loop: a queue of an older version goes on (store.py)."""

import fcntl
import io
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event, get_ident
from time import sleep

import pytest

from commiteam.orchestrator import (
    store,
)
from commiteam.orchestrator.__main__ import main
from commiteam.orchestrator.store import (
    FORMAT,
)
from commiteam.runner.process import RunError

from .world import NO_SHARES, World, use_token


@pytest.fixture
def older_world(world: World) -> World:
    world.add()
    with closing(sqlite3.connect(world.store.path, autocommit=True)) as connection:
        connection.executescript(
            "DROP TABLE timeline;"
            "ALTER TABLE tasks DROP COLUMN base_warning; PRAGMA user_version = 0;"
        )
    return world


def test_upgrade_waits_for_an_old_loop_to_stop(
    older_world: World,
    command: Callable[..., tuple[int, str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = older_world.store.path
    before = path.read_bytes()
    with (older_world.state / "orchestrator.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, output = command("status")
        assert code == 1
        assert "stop the loop and run the same command again" in output
        assert path.read_bytes() == before
        assert not list(older_world.state.glob("queue.format-*"))

    assert command("status") == (
        0,
        f"{NO_SHARES}1 | analyze | failed attempts 0 | Add zero\n",
    )
    assert command("timeline", "1") == (
        0,
        "Task 1: Add zero\nunknown | unknown | analyze | unrecorded | open\n",
    )
    [copy] = older_world.state.glob("queue.format-0.*.db")
    assert str(copy) in caplog.text


@pytest.mark.parametrize("has_copy", [True, False])
def test_older_command_refuses_newer_queue(
    world: World,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    has_copy: bool,
) -> None:
    world.add()
    path = world.store.path
    copy = path.with_name(f"queue.format-{FORMAT}.20261201T000000000000Z.db")
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        if has_copy:
            with closing(sqlite3.connect(copy)) as target:
                connection.backup(target)
        else:
            connection.execute("ALTER TABLE tasks RENAME TO new_tasks")
        connection.execute(f"PRAGMA user_version = {FORMAT + 1}")
    before = {file: file.read_bytes() for file in world.state.iterdir()}

    monkeypatch.setattr("sys.stdin", io.StringIO("Support one."))
    for args in (["status"], ["add", "Add one"]):
        assert main(["--config", str(world.config_file), *args]) == 1
        stdout, stderr = capsys.readouterr()
        assert stdout == ""
        [line] = stderr.splitlines()
        assert line.startswith(f"Error: the queue {path} is from a newer version")
        assert (str(copy) if has_copy else "there is no copy") in line
    assert {file: file.read_bytes() for file in world.state.iterdir()} == before


def test_two_commands_can_start_an_upgrade_together(
    older_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    calls: list[Path] = []
    save_copy = store._save_copy
    outputs: defaultdict[int, list[str]] = defaultdict(list)

    class ThreadOutput:
        def write(self, text: str) -> int:
            outputs[get_ident()].append(text)
            return len(text)

    def pause_copy(path: Path, found: int) -> Path:
        calls.append(path)
        entered.set()
        assert release.wait(timeout=10)
        return save_copy(path, found)

    def status() -> tuple[int, str]:
        code = main(["--config", str(older_world.config_file), "status"])
        return code, "".join(outputs[get_ident()])

    monkeypatch.setattr(store, "_save_copy", pause_copy)
    monkeypatch.setattr("sys.stdout", ThreadOutput())
    with ThreadPoolExecutor(max_workers=2) as threads:
        first = threads.submit(status)
        try:
            assert entered.wait(timeout=10)
            second = threads.submit(status)
            sleep(0.2)
            assert not second.done()
            with pytest.raises(RunError, match="another loop"):
                older_world.loop.work()
        finally:
            release.set()
        expected = (0, f"{NO_SHARES}1 | analyze | failed attempts 0 | Add zero\n")
        assert first.result(timeout=10) == second.result(timeout=10) == expected

    path = older_world.store.path
    assert calls == [path]
    assert len(list(path.parent.glob("queue.format-0.*.db"))) == 1
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (FORMAT,)


@pytest.mark.parametrize("version", [0, FORMAT])
def test_commands_use_compatible_queue_while_loop_runs(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    version: int,
) -> None:
    path = world.store.path
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute(f"PRAGMA user_version = {version}")
    monkeypatch.setattr("sys.stdin", io.StringIO("Support zero."))
    use_token(monkeypatch)

    with (world.state / "orchestrator.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert command("status") == (0, f"{NO_SHARES}No unfinished tasks.\n")
        assert command("add", "Add zero") == (0, "1\n")
        assert world.task().text == "Support zero."
        assert command("run") == (
            1,
            "Error: another loop already works with this folder\n",
        )

    assert not list(world.state.glob("queue.format-*"))
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (version,)
