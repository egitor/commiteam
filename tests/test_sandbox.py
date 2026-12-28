"""The contract of a sandbox, with a fake sbx. Git is real.

That an agent cannot get out of a real sandbox is in test_escape.py.
"""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from commiteam.runner import sbx as adapter
from commiteam.runner.agents import Outcome
from commiteam.runner.roles import load_role
from commiteam.runner.sandbox import ExecFailed, Sandbox
from commiteam.runner.sbx import SandboxConfig, Sbx

ROLES = Path(__file__).parent / "fixtures/config/roles"
NAME = "commiteam-contract"
AUTHOR = {
    "GIT_AUTHOR_NAME": "agent",
    "GIT_AUTHOR_EMAIL": "agent@example.invalid",
    "GIT_COMMITTER_NAME": "agent",
    "GIT_COMMITTER_EMAIL": "agent@example.invalid",
}


def git(repo: Path, *args: str) -> str:
    command = ["git", "-C", str(repo), *args]
    done = subprocess.run(command, check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository with one commit. The fake sbx finds it by the name "repo"."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    owner = ("-c", "user.name=owner", "-c", "user.email=owner@example.invalid")
    git(repo, *owner, "commit", "-q", "--allow-empty", "-m", "base")
    return repo


@pytest.fixture
def sandbox(fake_sbx: Path, repo: Path) -> Sandbox:
    """A sandbox system with one sandbox, NAME."""
    settings = SandboxConfig(
        kit="kit@sha256:" + "0" * 64, image="our:1", deny_network=[]
    )
    sandbox: Sandbox = Sbx(settings)
    sandbox.create(NAME, repo, load_role(ROLES, "escape-test"), AUTHOR)
    return sandbox


def run(
    sandbox: Sandbox, script: str, log: Path, stdin: str = ""
) -> int | Outcome | ExecFailed:
    command = ["bash", "-c", script]
    return sandbox.run(NAME, command, stdin=stdin, minutes=1, log_file=log)


def test_command_gets_stdin_and_gives_output_and_exit_code(
    sandbox: Sandbox, tmp_path: Path
) -> None:
    log = tmp_path / "command.log"
    end = run(sandbox, "cat; echo problem >&2; exit 3", log, stdin="the task\n")
    assert end == 3
    assert log.read_text() == "the task\nproblem\n"


def test_sbx_that_fails_after_the_command_keeps_the_whole_output(
    sandbox: Sandbox, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_BREAK_AFTER", "bash")
    monkeypatch.setenv("FAKE_BREAK_TEXT", "asleep")
    log = tmp_path / "command.log"
    end = run(sandbox, "echo done", log)
    assert end == ExecFailed("sbx exec failed", 125)
    assert log.read_text() == "done\nasleep\n"


def test_command_that_runs_too_long_is_a_timeout(
    sandbox: Sandbox, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What the inner time limit of a real sandbox returns, after the time is over.
    monkeypatch.setenv("FAKE_EXIT", "124")
    clock = SimpleNamespace(monotonic=iter([0, 60]).__next__)
    monkeypatch.setattr(adapter, "time", clock)
    end = run(sandbox, "true", tmp_path / "command.log")
    assert end == Outcome("timeout", "stopped after 1 min")


def test_cpu_counters_are_read_from_their_own_fields(sandbox: Sandbox) -> None:
    # The fake also gives "user_usec", "system_usec" and the line "full".
    assert sandbox.cpu_time_us(NAME) == 1_356_368
    assert sandbox.cpu_wait_us(NAME) == 29_764


@pytest.mark.parametrize(
    ("counter", "variable", "value"),
    [
        ("peak_memory_mb", "FAKE_PEAK", "max"),
        ("peak_memory_mb", "FAKE_SBX_FAIL", "exec"),
        ("peak_memory_mb", "FAKE_PEAK", "1" * 19),
        ("cpu_time_us", "FAKE_SBX_FAIL", "exec"),
        ("cpu_time_us", "FAKE_CPU_STAT", "user_usec 5"),
        ("cpu_time_us", "FAKE_CPU_STAT", "usage_usec max"),
        ("cpu_time_us", "FAKE_CPU_STAT", "usage_usec -1"),
        ("cpu_time_us", "FAKE_CPU_STAT", "usage_usec " + "1" * 19),
        ("cpu_wait_us", "FAKE_SBX_FAIL", "exec"),
        ("cpu_wait_us", "FAKE_CPU_PRESSURE", "full avg10=0.00 total=5"),
        ("cpu_wait_us", "FAKE_CPU_PRESSURE", "some avg10=0.00 total=max"),
        ("cpu_wait_us", "FAKE_CPU_PRESSURE", "some avg10=0.00 total=-1"),
        ("cpu_wait_us", "FAKE_CPU_PRESSURE", "some avg10=0.00 total=" + "1" * 19),
    ],
)
def test_unreadable_counter_is_none(
    sandbox: Sandbox,
    monkeypatch: pytest.MonkeyPatch,
    counter: str,
    variable: str,
    value: str,
) -> None:
    monkeypatch.setenv(variable, value)
    assert getattr(sandbox, counter)(NAME) is None


def test_branch_can_be_fetched_while_the_sandbox_exists(
    sandbox: Sandbox, repo: Path
) -> None:
    sandbox.call(NAME, "git", "commit", "-q", "--allow-empty", "-m", "work")
    head = sandbox.call(NAME, "git", "rev-parse", "HEAD").strip()
    git(repo, "fetch", "-q", sandbox.branch_source(NAME), "refs/heads/main")
    assert git(repo, "rev-parse", "FETCH_HEAD") == head


def test_remove_returns_only_the_names_that_existed(sandbox: Sandbox) -> None:
    assert sandbox.remove(NAME, "commiteam-unknown") == [NAME]


def test_second_remove_is_no_error(sandbox: Sandbox) -> None:
    sandbox.remove(NAME)
    assert sandbox.remove(NAME) == []
