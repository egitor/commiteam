"""Fixtures for several test files."""

import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def real_config() -> Path:
    """The config.yaml of a real project. Only the tests with real sandboxes use it:
    they need its sandbox images, and these exist only on the host."""
    value = os.environ.get("COMMITEAM_CONFIG")
    if not value:
        pytest.fail("Set COMMITEAM_CONFIG to the config.yaml of a real project.")
    return Path(value).expanduser()


@pytest.fixture
def berlin_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The code takes the local zone of the Mac, so a test with local times sets
    it."""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def fake_sbx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the fake sbx on PATH. Return the folder with its state. Other fakes can
    go into the folder "bin" next to it."""
    state, commands = tmp_path / "fake", tmp_path / "bin"
    (state / "boxes").mkdir(parents=True)
    commands.mkdir()
    fake = Path(__file__).with_name("fake_sbx.py")
    script = commands / "sbx"
    script.write_text(f'#!/bin/bash\nexec "{sys.executable}" "{fake}" "$@"\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(commands), prepend=":")
    monkeypatch.setenv("FAKE_SBX", str(state))
    return state
