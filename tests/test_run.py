"""The whole run() with a fake sbx and fake agents. Git is real."""

import fcntl
import json
import logging
import shutil
import subprocess
import sys
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from commiteam.runner import sbx as adapter
from commiteam.runner.agents import Outcome, Shell, read_claude_log, read_codex_log
from commiteam.runner.artifact import Artifact, Usage
from commiteam.runner.changes import check_changes
from commiteam.runner.config import load_config
from commiteam.runner.process import RunError, call
from commiteam.runner.roles import load_role
from commiteam.runner.run import run
from commiteam.runner.zones import zones_text

KIT = "example.com/kit@sha256:" + "0" * 64
ROLE: dict[str, Any] = {
    "agent": "shell",
    "limits": {"memory": "2g", "cpus": 2, "timeout_minutes": 5},
    "network": {"allow": []},
    "write": ["packages/domain/**"],
    "append": [],
    "mounts": [],
    "write_mounts": [],
    "max_added_kb": 1024,
}
LLM = {"model": "some-model", "effort": "high", "prompt": "prompts/worker.md"}
CODEX = {"agent": "codex", "write": "zones"} | LLM
CLAUDE = {"agent": "claude", "write": "zones"} | LLM
READER: dict[str, Any] = {"write": []}
COMMIT = "git add -A && git commit -qm change"
GOOD_TASK = f"echo 1 > packages/domain/new.py && {COMMIT}"
REGISTRY = "registry/trials.jsonl"
# For a log in which no time of a reset counts.
ENDED = datetime(2026, 12, 22, 15, 25, tzinfo=UTC)
# The fake claude runs the task as a shell script and then prints a result.
# Its exit code does not depend on the task or on the result.
FAKE_CLAUDE = """#!/bin/bash
printf '%s\\n' "$@" > "$FAKE_SBX/claude-args"
bash -s > /dev/null
echo "$FAKE_CLAUDE_LOG"
exit "${FAKE_CLAUDE_EXIT:-0}"
"""
FAKE_CODEX = """#!/bin/bash
printf '%s\\n' "$@" > "$FAKE_SBX/codex-args"
tee "$FAKE_SBX/codex-stdin" | bash -s > /dev/null 2>&1
if [ -n "${FAKE_CODEX_SESSION+x}" ]; then
  sessions="${CODEX_HOME:-$HOME/.codex}/sessions/2026/12/27"
  mkdir -p "$sessions"
  printf '%s\\n' "$FAKE_CODEX_SESSION" > "$sessions/rollout-1.jsonl"
fi
echo "$FAKE_CODEX_LOG"
"""
OK_LOG = '{"type":"result","subtype":"success","is_error":false,"result":"Done."}'


def git(repo: Path, *args: str) -> str:
    command = ["git", "-C", str(repo), *args]
    done = subprocess.run(command, check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture
def sbx(fake_sbx: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the fakes on PATH. Return the folder with their state."""
    for name, text in {"claude": FAKE_CLAUDE, "codex": FAKE_CODEX}.items():
        command = fake_sbx.parent / "bin" / name
        command.write_text(text)
        command.chmod(0o755)
    monkeypatch.setenv("FAKE_CLAUDE_LOG", OK_LOG)
    return fake_sbx


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sbx: Path) -> Path:
    """A repository with one commit. The configuration is outside of it."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    root = tmp_path / "root"
    for folder in (
        "root/packages/core",
        "root/packages/domain",
        "config/roles/prompts",
    ):
        (tmp_path / folder).mkdir(parents=True)
    (root / "packages/core/a.py").write_text("core\n")
    (root / "packages/domain/b.py").write_text("domain\n")
    (tmp_path / "config/roles/prompts/worker.md").write_text("You are a worker.")
    sandboxes = {
        agent: {"kit": KIT, "image": image, "deny_network": ["bad.example.com:443"]}
        for agent, image in {
            "shell": "our:1",
            "claude": "our:1",
            "codex": "our:2",
        }.items()
    }
    config = {
        "repo": str(root),
        "state_dir": str(tmp_path / "state"),
        "author": {"name": "some agent", "email": "agent@example.invalid"},
        "sandboxes": sandboxes,
        "workflow": {
            "base": "main",
            "analyst": None,
            "architect": None,
            "approve_plan": False,
            "author": "worker",
            "check": "check",
            "check_command": "true",
            "reviewer": None,
            "max_attempts": 1,
        },
        "publish": {"merge": "auto"},
        "zones": {
            "open": ["packages/domain/**"],
            "protected": ["Makefile", "packages/build"],
            "guards": {"paths": ["packages/sandbox"], "host_tests": "make escape"},
        },
        "github": {"repo": "owner/name", "token_command": ["print-token"]},
    }
    (tmp_path / "config/config.yaml").write_text(yaml.safe_dump(config))
    save_role(root)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "owner")
    git(root, "config", "user.email", "owner@example.invalid")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


def start(
    root: Path, task: str, base_ref: str = "main", allow_protected: bool = False
) -> Artifact:
    return run(
        "worker",
        task,
        config_file=root.parent / "config/config.yaml",
        base_ref=base_ref,
        allow_protected=allow_protected,
    )


def check(
    root: Path, task: str, allow_protected: bool = False
) -> tuple[list[str], str]:
    """Check the commits of a task as run() does, but without a sandbox. Return the
    changed paths and the problems."""
    role = load_role(root.parent / "config/roles", "worker")
    zones = load_config(root.parent / "config/config.yaml").zones
    # Not in `root`: a clone has only an empty folder where a submodule is.
    work = root.parent / "work"
    git(root, "clone", "-q", str(root), str(work))
    git(work, "config", "user.name", "some agent")
    git(work, "config", "user.email", "agent@example.invalid")
    base = git(work, "rev-parse", "HEAD")
    subprocess.run(["bash", "-s"], input=task, cwd=work, check=True, text=True)
    # The working copy of a job is committed for it, as _commit_all does.
    if role.is_job:
        git(work, "add", "-A")
        if git(work, "diff", "--cached", "--name-only"):
            git(work, "commit", "-qm", "job")
    commits = git(work, "rev-list", "--reverse", f"{base}..HEAD").split()
    assert commits
    paths, problems = check_changes(work, commits, role, zones, allow_protected)
    return paths, "\n".join(problems)


def prompt(root: Path, allow_protected: bool = False) -> str:
    """What an LLM role gets: its own prompt and the zones of the task."""
    zones = load_config(root.parent / "config/config.yaml").zones
    return f"You are a worker.\n\n{zones_text(zones, allow_protected)}"


def save_role(root: Path, **change: Any) -> None:
    (root.parent / "config/roles/worker.yaml").write_text(yaml.safe_dump(ROLE | change))


def test_wrong_role_file_shows_no_value(root: Path, sbx: Path) -> None:
    save_role(root, notify_command=["curl", "MARKER"])
    with pytest.raises(ValueError) as error:
        start(root, GOOD_TASK)
    shown = "".join(traceback.format_exception(error.value))
    assert "role 'worker'" in shown and "notify_command" in shown
    assert "Extra inputs are not permitted" in shown and "MARKER" not in shown
    # Every call of the fake sbx is written to this file.
    assert not (sbx / "calls.jsonl").exists()


def calls(sbx: Path) -> list[list[str]]:
    return [json.loads(line) for line in (sbx / "calls.jsonl").open()]


def commit_file(root: Path, path: str, data: bytes) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(data)
    git(root, "add", path)
    git(root, "commit", "-qm", f"add {path}")


def agent_branches(root: Path) -> list[str]:
    return git(root, "branch", "--format=%(refname:short)", "--list", "agent/*").split()


def set_agent_time(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    """The next agent seems to work so long."""
    clock = SimpleNamespace(monotonic=iter([0, seconds]).__next__)
    monkeypatch.setattr(adapter, "time", clock)


def assert_no_result(root: Path, sbx: Path, artifact: Artifact) -> None:
    assert artifact.branch is None
    assert agent_branches(root) == []
    assert list((sbx / "boxes").iterdir()) == []


def test_good_run(root: Path, sbx: Path, tmp_path: Path) -> None:
    artifact = start(root, GOOD_TASK)

    assert artifact.status == "ok"
    assert artifact.branch == f"agent/{artifact.task_id}"
    assert artifact.changed_paths == ["packages/domain/new.py"]
    assert artifact.peak_memory_mb == 700
    assert agent_branches(root) == [artifact.branch]
    assert git(root, "rev-parse", artifact.branch) == artifact.commits[-1]
    author = git(root, "log", "-1", "--format=%an <%ae>", artifact.branch)
    assert author == "some agent <agent@example.invalid>"
    # The run does not touch the branch and the files of the maintainer.
    assert git(root, "status", "--porcelain", "--branch") == "## main"
    assert git(root, "remote") == ""
    assert list((sbx / "boxes").iterdir()) == []

    folder = tmp_path / "state/tasks" / artifact.task_id
    saved = Artifact.model_validate_json((folder / "artifact.json").read_text())
    assert saved == artifact
    assert (saved.cpu_time_us, saved.cpu_wait_us) == (1_356_368, 29_764)
    assert (folder / "task.md").read_text() == GOOD_TASK
    assert (folder / "agent.log").exists()
    assert (artifact.agent, artifact.model) == ("shell", None)
    assert artifact.command == GOOD_TASK


def test_run_is_logged(root: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    good = start(root, GOOD_TASK)
    # A path from the sandbox must not add lines to the log.
    start(root, "echo 1 > 'packages/core/a\nb.py' && " + COMMIT)
    levels = [(r.levelname, r.message.split(":")[0]) for r in caplog.records]
    assert levels == [
        ("INFO", f"run {good.task_id}"),
        ("INFO", f"sandbox commiteam-{good.task_id} created"),
        ("INFO", f"run {good.task_id} finished"),
        ("INFO", levels[3][1]),
        ("INFO", levels[4][1]),
        ("WARNING", levels[5][1]),
        ("WARNING", levels[6][1]),
    ]
    assert "changes rejected" in caplog.records[5].message
    assert "rejected" in caplog.records[6].message
    assert not any("\n" in message for message in caplog.messages)


def test_claude_run(root: Path, sbx: Path) -> None:
    save_role(root, **CLAUDE)
    artifact = start(root, GOOD_TASK)
    assert (artifact.status, artifact.summary) == ("ok", "Done.")
    assert (artifact.agent, artifact.model) == ("claude", "some-model")
    assert artifact.effort == "high"
    assert artifact.command is None
    text = (sbx / "claude-args").read_text()
    assert f"--append-system-prompt\n{prompt(root)}\n--output-format\n" in text
    args = text.splitlines()
    assert args[args.index("--model") + 1] == "some-model"
    assert args[args.index("--effort") + 1] == "high"
    assert GOOD_TASK not in args
    assert "--safe-mode" not in args
    command = next(call for call in calls(sbx) if "claude" in call)
    assert "--strict-mcp-config" in command


def test_codex_run(root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CODEX_LOG", f"{codex_message('Done.')}\n{CODEX_END}")
    save_role(root, **CODEX)
    artifact = start(root, GOOD_TASK)
    assert (artifact.status, artifact.summary) == ("ok", "Done.")
    assert artifact.usage == usage(tokens=(100, 7))
    assert (sbx / "codex-args").read_text().splitlines() == [
        *("exec", "--json"),
        *("--dangerously-bypass-approvals-and-sandbox", "--model", "some-model"),
        *("-c", 'model_reasoning_effort="high"'),
        *("-c", 'web_search="disabled"'),
        *("-c", "mcp_servers.mcp-gateway.enabled=false", "-"),
    ]
    stdin = (sbx / "codex-stdin").read_text()
    assert stdin == f"{prompt(root)}\n\n{GOOD_TASK}"
    create = next(call for call in calls(sbx) if call[0] == "create")
    assert "--template our:2" in " ".join(create)


@pytest.mark.usefixtures("berlin_zone")
def test_codex_limit_time_is_of_the_day_on_which_the_run_ended(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = (Path(__file__).parent / "fixtures/codex_limit.txt").read_text().strip()
    failure = codex_failure(message.format(when="8:30 AM"))
    monkeypatch.setenv("FAKE_CODEX_LOG", failure)
    save_role(root, **CODEX)
    # The run starts at 23:50 and ends at 00:10 of the next day, in Berlin.
    time = SimpleNamespace(now=datetime(2026, 12, 22, 22, 50, tzinfo=UTC))
    clock = SimpleNamespace(now=lambda _: time.now)
    monkeypatch.setattr("commiteam.runner.run.datetime", clock)
    run_agent = adapter.Sbx.run

    def run_past_midnight(*args: Any, **kwargs: Any) -> Any:
        # Only the end of the agent moves the clock: a time that the runner
        # reads before it stays on the day of the start.
        end = run_agent(*args, **kwargs)
        time.now = datetime(2026, 12, 22, 23, 10, tzinfo=UTC)
        return end

    monkeypatch.setattr(adapter.Sbx, "run", run_past_midnight)

    artifact = start(root, GOOD_TASK)

    assert (artifact.status, artifact.branch) == ("limit", None)
    assert artifact.resets_at == datetime(2026, 12, 23, 7, 30, tzinfo=UTC)
    assert artifact.usage == usage()
    folder = root.parent / "state/tasks" / artifact.task_id
    saved = Artifact.model_validate_json((folder / "artifact.json").read_text())
    assert saved == artifact


FIVE_RESET = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=3)
WEEK_RESET = FIVE_RESET + timedelta(days=5)


def codex_session(primary: float = 0.0, secondary: float = 19.0) -> str:
    """The session file of a Codex run with both windows."""
    limits: dict[str, Any] = {"limit_id": "codex"}
    for slot, minutes, percent, reset in (
        ("primary", 300, primary, FIVE_RESET),
        ("secondary", 10080, secondary, WEEK_RESET),
    ):
        limits[slot] = {
            "used_percent": percent,
            "window_minutes": minutes,
            "resets_at": int(reset.timestamp()),
        }
    payload = {"type": "token_count", "rate_limits": limits}
    return json.dumps({"payload": payload})


def codex_usage(tokens: tuple[int | None, int | None] = (100, 7)) -> Usage:
    """What a run with the session file of codex_session() used."""
    used = usage(tokens=tokens, five_hour=0, seven_day=0.19)
    resets = {"five_hour": FIVE_RESET, "seven_day": WEEK_RESET}
    return used.model_copy(update={"limit_resets": resets})


def good_codex(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A role of Codex whose agent ends well."""
    monkeypatch.setenv("FAKE_CODEX_LOG", f"{codex_message('Done.')}\n{CODEX_END}")
    save_role(root, **CODEX)


def assert_good_codex_run(root: Path, sbx: Path, artifact: Artifact) -> None:
    """Everything but the shares is as in every good run."""
    assert (artifact.status, artifact.summary) == ("ok", "Done.")
    assert artifact.changed_paths == ["packages/domain/new.py"]
    assert agent_branches(root) == [artifact.branch]
    assert artifact.peak_memory_mb == 700
    assert artifact.cleanup_error is None
    assert list((sbx / "boxes").iterdir()) == []


def test_codex_run_has_the_shares_of_its_session(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good_codex(root, monkeypatch)
    monkeypatch.setenv("FAKE_CODEX_SESSION", codex_session())
    artifact = start(root, GOOD_TASK)
    assert_good_codex_run(root, sbx, artifact)
    assert artifact.usage == codex_usage()
    assert artifact.resets_at is None
    folder = root.parent / "state/tasks" / artifact.task_id
    saved = Artifact.model_validate_json((folder / "artifact.json").read_text())
    assert saved == artifact


@pytest.mark.parametrize("session", [None, "no JSON {"], ids=["no-file", "no-json"])
def test_codex_run_without_a_readable_session(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch, session: str | None
) -> None:
    good_codex(root, monkeypatch)
    if session is not None:
        monkeypatch.setenv("FAKE_CODEX_SESSION", session)
    artifact = start(root, GOOD_TASK)
    assert_good_codex_run(root, sbx, artifact)
    assert artifact.usage == usage(tokens=(100, 7))


def test_failed_read_of_the_session_keeps_the_result(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    good_codex(root, monkeypatch)
    monkeypatch.setenv("FAKE_CODEX_SESSION", codex_session())
    monkeypatch.setenv("FAKE_FAIL_SESSION", "1")
    artifact = start(root, GOOD_TASK)
    assert_good_codex_run(root, sbx, artifact)
    assert artifact.usage == usage(tokens=(100, 7))
    assert "the used shares could not be read" in caplog.text
    assert "text of the sandbox" not in caplog.text
    assert sum("codex" in call and "-i" in call for call in calls(sbx)) == 1


def test_shares_after_sbx_failed_behind_the_answer(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good_codex(root, monkeypatch)
    monkeypatch.setenv("FAKE_CODEX_SESSION", codex_session())
    monkeypatch.setenv("FAKE_BREAK_AFTER", "codex")
    artifact = start(root, GOOD_TASK)
    assert_good_codex_run(root, sbx, artifact)
    assert artifact.usage == codex_usage()


def test_codex_limit_keeps_its_shares(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_LOG", codex_failure(CODEX_LIMIT))
    monkeypatch.setenv("FAKE_CODEX_SESSION", codex_session(100, 19))
    save_role(root, **CODEX)
    artifact = start(root, GOOD_TASK)
    assert (artifact.status, artifact.summary) == ("limit", CODEX_LIMIT)
    # The pause still has only the time of the message.
    assert artifact.resets_at is None
    assert artifact.usage is not None
    assert artifact.usage.limits == {"five_hour": 1, "seven_day": 0.19}
    assert artifact.usage.limit_resets == codex_usage().limit_resets
    assert (artifact.usage.input_tokens, artifact.usage.output_tokens) == (None, None)
    assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize("folder", [None, "codex-home"], ids=["default", "CODEX_HOME"])
def test_session_of_an_earlier_run_is_not_read(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch, folder: str | None
) -> None:
    good_codex(root, monkeypatch)
    if folder:
        monkeypatch.setenv("FAKE_CODEX_HOME", folder)
    monkeypatch.setenv("FAKE_CODEX_SESSION", codex_session())
    first = start(root, GOOD_TASK)
    assert first.usage == codex_usage()
    monkeypatch.delenv("FAKE_CODEX_SESSION")
    second = start(root, GOOD_TASK)
    assert second.usage == usage(tokens=(100, 7))


def test_session_that_was_written_last_counts(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good_codex(root, monkeypatch)
    monkeypatch.setenv("FAKE_CODEX_SESSION", codex_session())
    # The task writes one more session file, older than the one of the agent. Its
    # name sorts behind that one.
    older = codex_session(50, 50)
    task = (
        'mkdir -p "$HOME/.codex/sessions" && '
        f"echo '{older}' > \"$HOME/.codex/sessions/rollout-9.jsonl\" && "
        'touch -t 202001010000 "$HOME/.codex/sessions/rollout-9.jsonl" && '
    )
    artifact = start(root, task + GOOD_TASK)
    assert artifact.usage == codex_usage()


def test_role_without_write_does_not_load_the_rules_of_the_branch(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CODEX_LOG", f"{codex_message('Done.')}\n{CODEX_END}")
    save_role(root, **CLAUDE | READER)
    assert start(root, "true").status == "ok"
    assert "--safe-mode" in (sbx / "claude-args").read_text().splitlines()
    command = next(call for call in calls(sbx) if "claude" in call)
    assert "--strict-mcp-config" in command

    save_role(root, **CODEX | READER)
    assert start(root, "true").status == "ok"
    args = (sbx / "codex-args").read_text().splitlines()
    assert args[args.index("project_doc_max_bytes=0") - 1] == "-c"


@pytest.mark.parametrize("role", [{}, CLAUDE, CODEX], ids=["shell", "claude", "codex"])
def test_every_sandbox_gets_the_same_variables(
    root: Path, sbx: Path, role: dict[str, Any]
) -> None:
    save_role(root, **role)
    start(root, "true")
    create = next(call for call in calls(sbx) if call[0] == "create")
    assert [create[i + 1] for i, arg in enumerate(create) if arg == "--env"] == [
        "DISABLE_AUTOUPDATER=1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
        "GIT_AUTHOR_NAME=some agent",
        "GIT_AUTHOR_EMAIL=agent@example.invalid",
        "GIT_COMMITTER_NAME=some agent",
        "GIT_COMMITTER_EMAIL=agent@example.invalid",
    ]


def test_limit_in_the_artifact(
    root: Path, sbx: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = f"{rate_limit('rejected', **LIMITS)}\n{result('Error', True, **USED)}"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", log)
    save_role(root, **CLAUDE)
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "limit"
    assert artifact.resets_at == RESET
    assert artifact.usage == usage(0.5, (111, 9), five_hour=0.31, seven_day=0.14)
    saved = (tmp_path / "state/tasks" / artifact.task_id / "artifact.json").read_text()
    assert Artifact.model_validate_json(saved) == artifact
    assert_no_result(root, sbx, artifact)


def test_reset_times_in_the_artifact(
    root: Path, sbx: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = f"{rate_limit('allowed', unifiedWindows=WINDOWS_EVENT)}\n{OK_LOG}"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", log)
    save_role(root, **CLAUDE)
    artifact = start(root, GOOD_TASK)
    assert artifact.usage is not None
    assert artifact.usage.limits == WINDOW_SHARES
    assert artifact.usage.limit_resets == WINDOW_RESETS
    saved = (tmp_path / "state/tasks" / artifact.task_id / "artifact.json").read_text()
    assert Artifact.model_validate_json(saved) == artifact


def test_old_artifact_loads(root: Path) -> None:
    data = json.loads(start(root, GOOD_TASK).model_dump_json())
    del data["resets_at"], data["usage"], data["cleanup_error"]
    del data["cpu_time_us"], data["cpu_wait_us"]
    old = Artifact.model_validate_json(json.dumps(data))
    assert (old.resets_at, old.usage, old.cleanup_error) == (None, None, None)
    assert (old.cpu_time_us, old.cpu_wait_us, old.peak_memory_mb) == (None, None, 700)


def test_agent_without_a_sandbox_is_refused(
    root: Path, sbx: Path, tmp_path: Path
) -> None:
    config_file = tmp_path / "config/config.yaml"
    config = yaml.safe_load(config_file.read_text())
    del config["sandboxes"]["shell"]
    config_file.write_text(yaml.safe_dump(config))
    with pytest.raises(ValueError, match="no sandbox for 'shell'"):
        start(root, GOOD_TASK)
    assert not (sbx / "calls.jsonl").exists()
    assert not (tmp_path / "state").exists()


def test_failed_cleanup_leaves_an_artifact(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "state/tasks/crashed").mkdir(parents=True)
    monkeypatch.setenv("FAKE_SBX_FAIL", "ls")
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "error"
    assert "ls is broken" in artifact.summary


def test_sandbox_gets_the_permissions_of_the_role(root: Path, sbx: Path) -> None:
    network = {"allow": ["a.example.com", "b.org:443"]}
    save_role(root, mounts=["/data"], write_mounts=["/out"], network=network)
    start(root, GOOD_TASK)
    create, allow = [call for call in calls(sbx) if call[0] in ("create", "policy")]
    options = " ".join(create)
    assert "--clone" in create
    assert create[create.index("--skills") + 1] == "off"
    assert "--memory 2g --cpus 2" in options
    assert "--static-mcp none --deny-network bad.example.com:443" in options
    assert f"--pull never --template our:1 {KIT}" in options
    assert create[-2:] == ["/data:ro", "/out"]
    assert allow[:4] == ["policy", "allow", "network", "--sandbox"]
    assert allow[5] == "a.example.com,b.org:443"


@pytest.mark.parametrize("minutes", [7, 90])
def test_agent_gets_the_time_limit_of_its_role(
    root: Path, sbx: Path, minutes: int
) -> None:
    save_role(root, limits=ROLE["limits"] | {"timeout_minutes": minutes})
    assert start(root, GOOD_TASK).status == "ok"
    (agent,) = [call for call in calls(sbx) if "timeout" in call]
    # timeout -k SECONDS MINUTESm
    assert agent[agent.index("timeout") + 3] == f"{minutes}m"


def test_sandbox_gets_a_clean_clone(root: Path) -> None:
    (root / "secret.txt").write_text("untracked")
    git(root, "branch", "other")
    task = (
        'source=$(git remote get-url origin); test ! -e "$source/secret.txt" '
        f'&& test -z "$(git -C "$source" branch -a --list "*other*")" && {GOOD_TASK}'
    )
    assert start(root, task).status == "ok"


def test_sandbox_has_no_objects_of_other_branches(root: Path) -> None:
    git(root, "switch", "-q", "-c", "other")
    git(root, "commit", "-q", "--allow-empty", "-m", "private")
    commit = git(root, "rev-parse", "HEAD")
    git(root, "switch", "-q", "main")
    task = (
        "source=$(git remote get-url origin) && git -C $source cat-file -e HEAD "
        f"&& ! git cat-file -e {commit} && ! git -C $source cat-file -e {commit} "
        f"&& {GOOD_TASK}"
    )
    artifact = start(root, task)
    assert artifact.status == "ok", artifact.summary


@pytest.mark.parametrize(
    ("task", "problem"),
    [
        (
            f"git mv packages/core/a.py packages/domain/a.py && {COMMIT}",
            "packages/core/a.py: outside",
        ),
        (
            f"mkdir .github && echo 1 > .github/x && {COMMIT}",
            ".github/x: always closed",
        ),
        (f"echo 1 > packages/domain2 && {COMMIT}", "packages/domain2: outside"),
        (f"ln -s ../core packages/domain/x && {COMMIT}", "x: not a plain file"),
        (
            f"git update-index --add --cacheinfo 160000,{'1' * 40},packages/domain/s "
            "&& git commit -qm submodule",
            "s: not a plain file",
        ),
        (
            f"echo 1 > packages/domain/c && {COMMIT} && git switch -q -c side HEAD~1 "
            f"&& echo 1 > packages/core/evil.py && {COMMIT} && git switch -q main "
            "&& git merge -q --no-edit side",
            "packages/core/evil.py: outside",
        ),
        (
            f"echo 1 > packages/domain/c && {COMMIT} && git switch -q -c side HEAD~1 "
            f"&& echo 1 > packages/domain/d && {COMMIT} && git switch -q main "
            "&& git merge -q --no-commit side && echo 2 > packages/core/a.py "
            f"&& {COMMIT}",
            "packages/core/a.py: outside",
        ),
    ],
    ids=[
        "move",
        "new",
        "prefix",
        "symlink",
        "submodule",
        "merge",
        "only in the merge commit",
    ],
)
def test_forbidden_change_is_refused(root: Path, task: str, problem: str) -> None:
    assert problem in check(root, task)[1]


@pytest.mark.parametrize(
    ("task", "problem"),
    [
        (f"echo 2 > packages/core/a.py && {COMMIT}", "packages/core/a.py: outside"),
        (
            f"echo 2 > packages/core/a.py && {COMMIT} && git revert --no-edit HEAD",
            "packages/core/a.py: outside",
        ),
        (
            f"echo 2 > packages/core/a.py && {COMMIT} && {GOOD_TASK}",
            "packages/core/a.py: outside",
        ),
        (
            f"git switch -q --orphan new && echo 1 > z && {COMMIT} "
            "&& git branch -f main new && git switch -q main",
            "changed the history",
        ),
    ],
    ids=["edit", "revert", "earlier", "orphan"],
)
def test_forbidden_change_gives_no_branch(
    root: Path, sbx: Path, task: str, problem: str
) -> None:
    artifact = start(root, task)
    assert artifact.status == "rejected"
    assert problem in artifact.summary
    assert_no_result(root, sbx, artifact)


def test_rejected_run_keeps_the_summary_of_the_agent(root: Path) -> None:
    artifact = start(root, "echo 1 > packages/core/new.py && echo what I did")
    assert artifact.status == "rejected"
    assert "packages/core/new.py" in artifact.summary
    assert artifact.summary.endswith("\n\nwhat I did")


# The zones hold for every role, whatever its own lists say: a list that is too wide
# is a mistake of the configuration.
ROLES: dict[str, dict[str, Any]] = {
    "llm": CLAUDE,
    "job": {},
    "wide write": {"write": ["**"]},
    "append": {"append": ["**"]},
}
PROTECTED_CHANGES = {
    "edit": ("echo b >> Makefile", "Makefile"),
    "later taken back": (
        f"echo b >> Makefile && {COMMIT} && git revert --no-edit @ "
        "&& echo 1 > packages/domain/new.py",
        "Makefile",
    ),
    "new in a folder": (
        "mkdir -p packages/build/a && echo b > packages/build/a/new.py",
        "packages/build/a/new.py",
    ),
    "guard": ("echo b >> packages/sandbox/limits.py", "packages/sandbox/limits.py"),
    "move out": (
        "git mv packages/sandbox/limits.py packages/domain/limits.py",
        "packages/sandbox/limits.py",
    ),
    "move in": (
        "mkdir packages/build && git mv packages/domain/b.py packages/build/b.py",
        "packages/build/b.py",
    ),
    "delete": ("git rm -q packages/sandbox/limits.py", "packages/sandbox/limits.py"),
}


def add_protected_files(root: Path) -> None:
    commit_file(root, "Makefile", b"a\n")
    commit_file(root, "packages/sandbox/limits.py", b"a\n")


@pytest.mark.parametrize(
    ("role", "change"),
    [
        *(("llm", change) for change in PROTECTED_CHANGES),
        *((role, "edit") for role in ROLES if role != "llm"),
    ],
)
def test_protected_change_without_the_permission_is_rejected(
    root: Path, role: str, change: str
) -> None:
    add_protected_files(root)
    save_role(root, **ROLES[role])
    task, path = PROTECTED_CHANGES[change]
    _, problems = check(root, f"{task} && {COMMIT}")
    assert f"{path}: protected, the task has no permission" in problems


@pytest.mark.parametrize("change", [c for c in PROTECTED_CHANGES if c != "edit"])
def test_protected_change_with_the_permission_is_allowed(
    root: Path, change: str
) -> None:
    add_protected_files(root)
    save_role(root, **CLAUDE)
    task, path = PROTECTED_CHANGES[change]
    paths, problems = check(root, f"{task} && {COMMIT}", allow_protected=True)
    assert problems == ""
    assert path in paths


@pytest.mark.parametrize("change", ["edit"])
def test_protected_change_with_the_permission_is_a_result(
    root: Path, change: str
) -> None:
    add_protected_files(root)
    save_role(root, **CLAUDE)
    task, path = PROTECTED_CHANGES[change]
    artifact = start(root, f"{task} && {COMMIT}", allow_protected=True)
    assert artifact.status == "ok", artifact.summary
    assert path in artifact.changed_paths
    assert artifact.branch in agent_branches(root)


@pytest.mark.parametrize(
    ("role", "allow_protected", "path", "problem"),
    [
        ("wide write", False, "Makefile", "protected, the task has no permission"),
        ("llm", True, "AGENTS.md", "always closed"),
    ],
    ids=["job without the permission", "closed file with the permission"],
)
def test_run_uses_the_permission_of_the_task(
    root: Path, sbx: Path, role: str, allow_protected: bool, path: str, problem: str
) -> None:
    save_role(root, **ROLES[role])
    task = f"echo b >> {path} && {COMMIT}"
    artifact = start(root, task, allow_protected=allow_protected)
    assert artifact.status == "rejected", artifact.summary
    assert f"{path}: {problem}" in artifact.summary
    assert_no_result(root, sbx, artifact)


def add_names(*paths: str) -> str:
    """Add files straight to the index: a Mac file system would join two cases of
    one name."""
    return " && ".join(ADD_NAME.format(path) for path in paths)


def test_other_letter_case_of_a_protected_file(root: Path, sbx: Path) -> None:
    save_role(root, **CLAUDE)
    paths = ("makefile", "Packages/BUILD/x", "PACKAGES/sandbox/Limits.py")
    artifact = start(root, f"{add_names(*paths)} && git commit -qm x")
    assert artifact.status == "rejected", artifact.summary
    for path in paths:
        assert f"{path}: protected" in artifact.summary
    assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize("allow_protected", [False, True])
@pytest.mark.parametrize("role", list(ROLES))
def test_always_closed_file_is_rejected(
    root: Path, role: str, allow_protected: bool
) -> None:
    save_role(root, **ROLES[role])
    paths = (
        *("AGENTS.md", "CLAUDE.md", "uv.lock", ".github/workflows/ci.yml"),
        *("packages/domain/AGENTS.md", "packages/domain/.github/x"),
        *("packages/domain/Claude.md", "packages/build/UV.LOCK", ".GitHub/x"),
        *(".gitlab-ci.yml", ".gitlab/ci.yml"),
        *("packages/domain/.GiTLaB-CI.YmL", "packages/domain/.GITLAB/ci.yml"),
    )
    # The next commit takes everything back.
    task = f"{add_names(*paths)} && git commit -qm x && git revert --no-edit @"
    _, problems = check(root, task, allow_protected=allow_protected)
    for path in paths:
        assert f"{path}: always closed" in problems


def test_wide_zones_do_not_open_the_ci_of_gitlab(root: Path, sbx: Path) -> None:
    save_role(root, **CLAUDE)
    file = root.parent / "config/config.yaml"
    wide = {"open": ["**"], "protected": [], "guards": None}
    file.write_text(yaml.safe_dump(yaml.safe_load(file.read_text()) | {"zones": wide}))
    task = f"echo job > .gitlab-ci.yml && {COMMIT}"
    # A second run of the task gets the same answer.
    for _ in range(2):
        artifact = start(root, task, allow_protected=True)
        assert artifact.status == "rejected", artifact.summary
        assert ".gitlab-ci.yml: always closed" in artifact.summary
        assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize("allow_protected", [False, True])
def test_path_outside_the_zones_is_rejected(root: Path, allow_protected: bool) -> None:
    save_role(root, **CLAUDE)
    # Open entries do not ignore the case, so this is not the open folder.
    task = f"{add_names('packages/Domain/x')} && git commit -qm x"
    _, problems = check(root, task, allow_protected=allow_protected)
    assert "packages/Domain/x: outside the write zone" in problems


@pytest.mark.parametrize("write", ["zones", []], ids=["writer", "only append"])
@pytest.mark.parametrize(
    ("path", "allow_protected", "problem"),
    [
        ("packages/domain/log.jsonl", False, None),
        ("packages/build/log.jsonl", True, None),
        ("packages/build/log.jsonl", False, "protected, the task has no permission"),
        ("registry/log.jsonl", False, "outside the write zone"),
        ("registry/log.jsonl", True, "outside the write zone"),
    ],
)
def test_append_of_an_llm_stays_in_the_zones(
    root: Path,
    write: str | list[str],
    path: str,
    allow_protected: bool,
    problem: str | None,
) -> None:
    """The append list of an LLM makes its zones narrower, never wider."""
    save_role(root, **CLAUDE | {"write": write}, append=["**/*.jsonl"])
    task = f"mkdir -p {Path(path).parent} && echo a > {path} && {COMMIT}"
    _, problems = check(root, task, allow_protected=allow_protected)
    if problem is None:
        assert problems == ""
    else:
        assert f"{path}: {problem}" in problems


def test_append_rule_of_an_llm_in_an_open_zone(root: Path) -> None:
    path = "packages/domain/log.jsonl"
    commit_file(root, path, b"a\n")
    save_role(root, **CLAUDE, append=[path])
    _, problems = check(root, f"echo b > {path} && {COMMIT}")
    assert f"{path}: old lines changed" in problems


def test_reader_gets_no_write_from_the_permission(root: Path, sbx: Path) -> None:
    save_role(root, **CLAUDE | READER)
    artifact = start(root, f"echo b > Makefile && {COMMIT}", allow_protected=True)
    assert artifact.status == "rejected", artifact.summary
    assert "Makefile: outside the write zone" in artifact.summary
    assert_no_result(root, sbx, artifact)


def test_submodule_cannot_hide_a_change(root: Path, sbx: Path) -> None:
    """A line in .gitmodules tells git to leave out the changes of a submodule."""
    text = '[submodule "s"]\n\tpath = Makefile\n\turl = ./s\n\tignore = all\n'
    commit_file(root, ".gitmodules", text.encode())
    save_role(root, **CLAUDE)
    add = f"git update-index --add --cacheinfo 160000,{'1' * 40},Makefile"
    artifact = start(root, f"{add} && git commit -qm x && {GOOD_TASK}")
    assert artifact.status == "rejected", artifact.summary
    assert "Makefile: protected" in artifact.summary
    assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize("allow_protected", [False, True])
@pytest.mark.parametrize("change", [{}, READER], ids=["writer", "reader"])
@pytest.mark.parametrize("role", [CLAUDE, CODEX], ids=["claude", "codex"])
def test_llm_role_gets_the_zones_of_the_task(
    root: Path,
    sbx: Path,
    role: dict[str, Any],
    change: dict[str, Any],
    allow_protected: bool,
) -> None:
    save_role(root, **role | change)
    start(root, "true", allow_protected=allow_protected)
    file = {"claude": "claude-args", "codex": "codex-stdin"}[role["agent"]]
    assert prompt(root, allow_protected) in (sbx / file).read_text()


def test_shell_role_gets_only_its_command(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str]] = []

    def spy(self: Shell, **given: Any) -> tuple[list[str], str]:
        seen.append((given["prompt"], given["task"]))
        return ["bash", "-s"], given["task"]

    monkeypatch.setattr(Shell, "command", spy)
    start(root, "true", allow_protected=True)
    assert seen == [("", "true")]


def test_changed_history_is_rejected(root: Path, sbx: Path) -> None:
    (root / "packages/domain/b.py").write_text("second\n")
    git(root, "commit", "-qam", "second")
    artifact = start(root, "git reset -q --hard HEAD~1")
    assert artifact.status == "rejected"
    assert "history" in artifact.summary
    assert_no_result(root, sbx, artifact)


def test_no_commits(root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_LOG", result("I could not do it", False))
    save_role(root, **CLAUDE)
    artifact = start(root, "echo 1 > packages/domain/new.py")
    assert artifact.status == "failed"
    assert artifact.summary == "The agent made no commits.\nI could not do it"
    assert_no_result(root, sbx, artifact)

    save_role(root, write=[])
    artifact = start(root, "echo report")
    assert (artifact.status, artifact.summary) == ("ok", "report")
    assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize(
    "change",
    ["git commit -q --allow-empty -m empty", f"{GOOD_TASK} && git revert --no-edit @"],
    ids=["empty", "reverted"],
)
def test_commits_without_a_change_are_not_a_result(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_LOG", result("report", False))
    save_role(root, **CLAUDE)
    artifact = start(root, f"({change}) > /dev/null && echo report")
    assert artifact.status == "failed"
    assert artifact.summary == "The commits change nothing.\nreport"
    assert artifact.output_sha is None
    assert_no_result(root, sbx, artifact)


def test_llm_that_may_only_append_is_a_writer(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_LOG", result("report", False))
    save_role(root, **CLAUDE | READER, append=[REGISTRY])
    artifact = start(root, "true")
    assert artifact.status == "failed"
    assert artifact.summary == "The agent made no commits.\nreport"
    assert "--safe-mode" not in (sbx / "claude-args").read_text().splitlines()


def test_empty_commit_of_a_role_without_write(root: Path, sbx: Path) -> None:
    save_role(root, write=[])
    artifact = start(root, "git commit -q --allow-empty -m empty && echo report")
    assert (artifact.status, artifact.summary) == ("ok", "report")
    assert_no_result(root, sbx, artifact)


def test_run_from_another_branch(root: Path) -> None:
    git(root, "switch", "-q", "-c", "other")
    git(root, "commit", "-q", "--allow-empty", "-m", "other")
    base = git(root, "rev-parse", "HEAD")
    git(root, "switch", "-q", "main")
    artifact = start(root, GOOD_TASK, base_ref="other")
    assert (artifact.status, artifact.base_ref) == ("ok", "other")
    assert git(root, "rev-parse", f"{artifact.branch}~1") == base
    assert artifact.input_sha == base
    assert artifact.output_sha == git(root, "rev-parse", str(artifact.branch))


def test_fetch_head_of_the_owner_stays(root: Path) -> None:
    git(root, "fetch", "-q", ".", "main")
    before = (root / ".git/FETCH_HEAD").read_text()
    assert start(root, GOOD_TASK).status == "ok"
    assert (root / ".git/FETCH_HEAD").read_text() == before


def test_fetch_leaves_submodules_alone(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Git itself writes down every command that starts.
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))

    assert start(root, GOOD_TASK).status == "ok"

    events = [json.loads(line) for line in trace.open()]
    fetches = [
        event["argv"]
        for event in events
        if event["event"] == "start" and "fetch" in event["argv"]
    ]
    # From the sandbox, then into the repository of the maintainer.
    assert len(fetches) == 2
    assert all("--no-recurse-submodules" in argv for argv in fetches)


def test_no_cleanup_of_git_in_the_temporary_clone(
    root: Path, sbx: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Git itself writes down every command that starts.
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))

    first, second = start(root, GOOD_TASK), start(root, GOOD_TASK)

    assert (first.status, second.status) == ("ok", "ok")
    assert git(root, "rev-parse", str(first.branch)) == first.output_sha
    events = [json.loads(line) for line in trace.open()]
    starts = [event for event in events if event["event"] == "start"]
    # Only the clone of the host has this option.
    clones = {Path(e["argv"][-1]) for e in starts if "--no-local" in e["argv"]}
    assert len(clones) == 2
    assert not any(clone.exists() for clone in clones)

    repos = {e["sid"]: Path(e["worktree"]) for e in events if e["event"] == "def_repo"}
    fetched = [repos[e["sid"]] for e in starts if "fetch" in e["argv"]]
    assert sorted(fetched) == sorted([*clones, root, root])
    # The parent writes this before the cleanup starts, so no speed counts.
    cleaned = {
        repos[e["sid"]]
        for e in events
        if e["event"] == "child_start" and "maintenance" in e["argv"]
    }
    # The commit of the agent starts one, so a cleanup is on and the trace shows it.
    assert {sbx / f"boxes/commiteam-{a.task_id}" for a in (first, second)} <= cleaned
    assert not clones & cleaned


def test_commits_of_a_failed_agent_are_ignored(root: Path, sbx: Path) -> None:
    artifact = start(root, f"{GOOD_TASK}; exit 3")
    assert artifact.status == "failed"
    assert_no_result(root, sbx, artifact)


def test_forbidden_commit_before_the_limit_is_ignored(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = f"{rate_limit('rejected', **LIMITS)}\n{result('Error', True, **USED)}"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", log)
    save_role(root, **CLAUDE)
    task = f'echo 1 > packages/core/a.py && {COMMIT} && touch "$FAKE_SBX/committed"'
    artifact = start(root, task)
    # The fake claude hides a failed task, and then this test would prove nothing.
    assert (sbx / "committed").exists()
    # The platform waits for the reset only for a "limit", not for a "rejected".
    assert artifact.status == "limit"
    assert artifact.resets_at == RESET
    assert artifact.commits == []
    assert artifact.changed_paths == []
    assert_no_result(root, sbx, artifact)


# Jobs: a shell role with write or append. Its working copy is committed by run().


def test_job_result_is_committed(root: Path) -> None:
    commit_file(root, ".gitignore", b"*.log\n")
    task = "echo 1 > packages/domain/new.py && echo 2 > packages/domain/run.log"
    artifact = start(root, task)
    assert artifact.status == "ok", artifact.summary
    assert artifact.changed_paths == ["packages/domain/new.py"]
    assert len(artifact.commits) == 1
    log = git(root, "log", "-1", "--format=%s|%an", str(artifact.branch))
    assert log == f"worker: {task}|some agent"


def test_hooks_of_the_command_do_not_run(root: Path, sbx: Path) -> None:
    hooks = {
        "pre-commit": "exit 1",
        # After the staging it could change the files that the commit misses.
        "post-index-change": 'touch "$FAKE_SBX/hook-ran"',
    }
    task = " && ".join(
        f"printf '#!/bin/sh\\n%s\\n' '{body}' > .git/hooks/{name} "
        f"&& chmod +x .git/hooks/{name}"
        for name, body in hooks.items()
    )
    artifact = start(root, f"{task} && echo 1 > packages/domain/new.py")
    assert artifact.status == "ok", artifact.summary
    assert artifact.changed_paths == ["packages/domain/new.py"]
    assert not (sbx / "hook-ran").exists()


def test_file_monitor_of_the_command_hides_nothing(root: Path) -> None:
    task = " && ".join(
        [
            # It answers that no file changed.
            "printf '#!/bin/sh\\nprintf \"token\\\\0\"\\n' > .git/monitor",
            "chmod +x .git/monitor",
            "git config core.fsmonitor .git/monitor",
            # Git trusts a monitor only after it has used it once.
            "git status --porcelain",
            "echo 2 >> packages/domain/b.py",
            "git status --porcelain",
        ]
    )
    artifact = start(root, task)
    # The empty summary shows that plain git in the sandbox did not see the change.
    assert (artifact.status, artifact.summary) == ("ok", "")
    assert artifact.branch is not None
    assert artifact.changed_paths == ["packages/domain/b.py"]


@pytest.mark.parametrize(
    "change",
    [
        "true",
        "git commit -q --allow-empty -m empty",
        f"{GOOD_TASK} && git revert --no-edit @",
    ],
    ids=["nothing", "empty", "reverted"],
)
def test_job_without_a_change_is_ok(root: Path, sbx: Path, change: str) -> None:
    artifact = start(root, f"({change}) > /dev/null && echo nothing new")
    assert (artifact.status, artifact.summary) == ("ok", "nothing new")
    assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize("leave", ["git switch -q -c other"], ids=str)
def test_job_that_leaves_its_branch_fails(root: Path, sbx: Path, leave: str) -> None:
    artifact = start(root, f"{leave} && echo 1 > packages/domain/new.py")
    assert artifact.status == "failed"
    assert "the command left the branch main" in artifact.summary
    assert_no_result(root, sbx, artifact)


def test_failed_job_is_not_committed(root: Path, sbx: Path) -> None:
    artifact = start(root, "echo 1 > packages/domain/new.py; exit 3")
    assert artifact.status == "failed"
    assert_no_result(root, sbx, artifact)
    assert not any("commit-all" in call for call in calls(sbx))


def test_job_that_breaks_git_fails(root: Path, sbx: Path) -> None:
    artifact = start(root, "echo 1 > packages/domain/new.py && touch .git/index.lock")
    assert artifact.status == "failed"
    assert artifact.summary.startswith("Cannot commit the working copy.")
    assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize(
    ("old", "task"),
    [
        (b"a\n", f"echo b >> {REGISTRY}"),
        (None, f"mkdir -p registry && echo a > {REGISTRY}"),
        (b"", f"echo a >> {REGISTRY}"),
        (b"a\n", f"echo b >> {REGISTRY} && {COMMIT} && echo c >> {REGISTRY}"),
    ],
    ids=["add", "create", "empty", "two commits"],
)
def test_lines_can_be_added(root: Path, old: bytes | None, task: str) -> None:
    # The file is outside the write zone: the append list is a permission of its own.
    save_role(root, append=[REGISTRY])
    if old is not None:
        commit_file(root, REGISTRY, old)
    assert check(root, task) == ([REGISTRY], "")


@pytest.mark.parametrize(
    ("old", "task", "problem"),
    [
        (b"a\nb\n", f"printf 'a\\nB\\n' > {REGISTRY}", "old lines changed"),
        (b"a\nb\n", f"printf 'a\\n' > {REGISTRY}", "old lines changed"),
        (b"a\r\n", f"printf 'a\\nb\\n' > {REGISTRY}", "old lines changed"),
        (b"a\n", f"printf b >> {REGISTRY}", "new content does not end"),
        (b"a", f"echo b >> {REGISTRY}", "old content does not end"),
        (b"a\n", f"rm {REGISTRY}", "cannot be deleted"),
        (b"a\n", f"git mv {REGISTRY} registry/old.jsonl", "cannot be deleted"),
        (None, f"mkdir -p registry && : > {REGISTRY}", "new content does not end"),
        (b"a\n", f"chmod +x {REGISTRY}", "has mode 100644"),
        (b"a\n", f"chmod +x {REGISTRY} && echo b >> {REGISTRY}", "has mode 100644"),
        (
            b"a\n",
            f"echo b > {REGISTRY} && {COMMIT} && printf 'a\\nb\\n' > {REGISTRY}",
            "old lines changed",
        ),
    ],
    ids=[
        "edit",
        "remove a line",
        "line end",
        "no line end",
        "old without line end",
        "delete",
        "move",
        "empty new file",
        "mode",
        "mode and a line",
        "changed and restored",
    ],
)
def test_append_rule(root: Path, old: bytes | None, task: str, problem: str) -> None:
    save_role(root, append=[REGISTRY])
    if old is not None:
        commit_file(root, REGISTRY, old)
    assert problem in check(root, task)[1]


@pytest.mark.parametrize(
    "task",
    [
        "head -c 2048 /dev/zero > packages/domain/big.bin",
        "head -c 2048 /dev/zero > packages/domain/big.bin "
        f"&& {COMMIT} && git rm -q packages/domain/big.bin",
        "head -c 700 /dev/zero > packages/domain/a.bin "
        "&& head -c 700 /dev/zero > packages/domain/b.bin",
        "head -c 700 /dev/zero > packages/domain/a.bin "
        "&& yes | head -c 700 > packages/domain/b.bin",
        "echo y >> packages/domain/old.txt",
    ],
    ids=["new file", "deleted later", "same content", "two files", "whole new version"],
)
def test_size_limit(root: Path, task: str) -> None:
    save_role(root, max_added_kb=1)
    commit_file(root, "packages/domain/old.txt", b"x" * 2000 + b"\n")
    assert "the run adds 2 KB, the role allows 1 KB" in check(root, task)[1]


# Names straight in the index: a Mac file system refuses some of them.
ADD_NAME = (
    "git update-index --add --cacheinfo "
    '"100644,$(head -c 700 /dev/zero | git hash-object -w --stdin),"{}'
)


def test_names_that_differ_only_by_a_line_end_are_two_files(root: Path) -> None:
    save_role(root, **CLAUDE, max_added_kb=1)
    names = ["$'packages/domain/a\\rb'", "$'packages/domain/a\\nb'"]
    task = " && ".join(ADD_NAME.format(name) for name in names)
    paths, problems = check(root, f"{task} && git commit -qm names")
    assert "the run adds 2 KB, the role allows 1 KB" in problems
    assert paths == ["packages/domain/a\nb", "packages/domain/a\rb"]


def test_name_that_is_not_utf8_is_rejected(root: Path, sbx: Path) -> None:
    save_role(root, **CLAUDE)
    task = ADD_NAME.format("$'packages/domain/\\xff'")
    artifact = start(root, f"{task} && git commit -qm name")
    assert artifact.status == "rejected", artifact.summary
    assert "packages/domain/\\xff: the name is not UTF-8" in artifact.summary


def test_size_of_an_append_file_counts_only_new_lines(root: Path) -> None:
    save_role(root, append=[REGISTRY], max_added_kb=1)
    commit_file(root, REGISTRY, b"x" * 2000 + b"\n")
    assert start(root, f"echo b >> {REGISTRY}").status == "ok"


@pytest.mark.parametrize(
    "later", ["true", f"{COMMIT} && echo b >> {REGISTRY}"], ids=["one", "and later"]
)
def test_big_append_is_rejected_before_it_is_read(
    root: Path, monkeypatch: pytest.MonkeyPatch, later: str
) -> None:
    def no_read(repo: Path, sha: str) -> bytes:
        raise AssertionError("the host read a blob over the limit")

    monkeypatch.setattr("commiteam.runner.changes._blob", no_read)
    save_role(root, append=[REGISTRY], max_added_kb=1)
    commit_file(root, REGISTRY, b"a\n")
    _, problems = check(root, f"yes | head -c 2048 >> {REGISTRY} && {later}")
    assert "KB, the role allows 1 KB" in problems


def test_submodule_in_place_of_an_append_file_is_rejected(root: Path) -> None:
    save_role(root, append=[REGISTRY])
    git(root, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},{REGISTRY}")
    git(root, "commit", "-qm", "submodule")
    task = f"git rm -q --cached {REGISTRY} && rmdir {REGISTRY}; echo a > {REGISTRY}"
    assert "has mode 100644" in check(root, task)[1]


def test_merge_counts_each_version_once(root: Path) -> None:
    save_role(root, max_added_kb=1)
    task = (
        "git switch -q -c side && head -c 400 /dev/zero > packages/domain/a.bin "
        f"&& {COMMIT} && git switch -q main "
        f"&& yes | head -c 400 > packages/domain/b.bin && {COMMIT} "
        "&& git merge -q --no-edit side"
    )
    assert check(root, task) == (["packages/domain/a.bin", "packages/domain/b.bin"], "")


@pytest.mark.parametrize(
    ("code", "seconds", "status"),
    [
        ("124", 300, "timeout"),
        ("137", 330, "timeout"),
        ("124", 2, "failed"),
        ("137", 2, "failed"),
    ],
)
def test_stopped_agent(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    seconds: int,
    status: str,
) -> None:
    """The role has 5 minutes. Before that these codes are not a timeout."""
    monkeypatch.setenv("FAKE_EXIT", code)
    set_agent_time(monkeypatch, seconds)
    artifact = start(root, GOOD_TASK)
    assert artifact.status == status
    assert (f"exit code {code}" in artifact.summary) == (status == "failed")
    assert_no_result(root, sbx, artifact)


def test_broken_exec_is_an_error(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "125")
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "error"
    assert_no_result(root, sbx, artifact)


def exec_fails_after(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: dict[str, Any],
    **change: Any,
) -> None:
    """The agent of the role gives the answer "Done.", and then `sbx exec` fails
    with code 125."""
    save_role(root, **role | change)
    monkeypatch.setenv("FAKE_BREAK_AFTER", role["agent"])
    answer = f"{codex_message('Done.')}\n{CODEX_END}"
    monkeypatch.setenv("FAKE_CODEX_LOG", answer)


def notes(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines of the output that say that sbx exec failed."""
    return [message for message in caplog.messages if "code 125" in message]


USED_NOTE = (
    "sbx exec failed with code 125 after the last message of the agent, the "
    "finished result is used as after a normal end"
)
LLMS = pytest.mark.parametrize("role", [CLAUDE, CODEX], ids=["claude", "codex"])
ACCESS = pytest.mark.parametrize("change", [{}, READER], ids=["writer", "reader"])


@LLMS
def test_finished_answer_of_a_reader_is_used(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    role: dict[str, Any],
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_LOG", result("Done.", False, **USED))
    exec_fails_after(root, monkeypatch, role, **READER)
    artifact = start(root, "true")

    assert (artifact.status, artifact.summary) == ("ok", "Done.")
    claude = role["agent"] == "claude"
    assert artifact.usage == (
        usage(0.5, (111, 9)) if claude else usage(tokens=(100, 7))
    )
    assert notes(caplog) == [f"run {artifact.task_id}: {USED_NOTE}"]
    file = root.parent / "state/tasks" / artifact.task_id / "artifact.json"
    assert set(json.loads(file.read_text())) == set(Artifact.model_fields)


@LLMS
def test_finished_work_of_a_writer_is_used(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    role: dict[str, Any],
) -> None:
    exec_fails_after(root, monkeypatch, role)
    # More output of sbx than the tail of an error keeps.
    monkeypatch.setenv("FAKE_BREAK_TEXT", "the host is not fully awake " * 200)
    artifact = start(root, GOOD_TASK)

    assert (artifact.status, artifact.summary) == ("ok", "Done.")
    assert artifact.branch == f"agent/{artifact.task_id}"
    assert git(root, "rev-parse", artifact.branch) == artifact.output_sha
    assert artifact.input_sha == git(root, "rev-parse", "main")
    assert artifact.changed_paths == ["packages/domain/new.py"]
    assert notes(caplog) == [f"run {artifact.task_id}: {USED_NOTE}"]


@ACCESS
@LLMS
def test_finished_answer_without_a_branch_is_an_error(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    role: dict[str, Any],
    change: dict[str, Any],
) -> None:
    exec_fails_after(root, monkeypatch, role, **change)
    monkeypatch.setenv("FAKE_LOSE_BOX", "1")
    artifact = start(root, "true" if change else GOOD_TASK)

    assert artifact.status == "error"
    assert artifact.summary.startswith(
        "sbx exec failed with code 125 after the last message of the agent, and its "
        "branch could not be read.\n"
    )
    assert "Done." not in artifact.summary
    assert artifact.output_sha is None
    assert artifact.usage is not None
    assert USED_NOTE not in caplog.text
    assert_no_result(root, sbx, artifact)


PARTIAL = {
    "claude": '{"type":"assistant","message":{}}',
    "codex": '{"type":"item.completed","item":{"type":"agent_message","text":"No"}}',
}


@pytest.mark.parametrize("started", [False, True], ids=["no output", "partial"])
@LLMS
def test_failed_exec_without_a_finished_answer_is_an_error(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    role: dict[str, Any],
    started: bool,
) -> None:
    exec_fails_after(root, monkeypatch, role)
    for name, text in PARTIAL.items():
        monkeypatch.setenv(f"FAKE_{name.upper()}_LOG", text)
    if not started:
        monkeypatch.setenv("FAKE_EXIT", "125")
    artifact = start(root, GOOD_TASK)

    output = f"{PARTIAL[role['agent']]}\nthe host is not fully awake" if started else ""
    assert (artifact.status, artifact.summary) == (
        "error",
        f"sbx exec failed\n{output}".strip(),
    )
    assert notes(caplog) == []
    assert_no_result(root, sbx, artifact)


def test_failed_exec_of_a_command_is_an_error(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_BREAK_AFTER", "bash")
    artifact = start(root, f"{GOOD_TASK} && echo '{OK_LOG}'")
    assert artifact.status == "error"
    assert artifact.summary.startswith("sbx exec failed\n")
    assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize(
    ("change", "task", "problem"),
    [
        (
            READER,
            f"echo b > Makefile && {COMMIT} && git revert --no-edit HEAD",
            "Makefile: protected",
        ),
        ({}, "git reset -q --hard HEAD~1", "history"),
    ],
    ids=["reader takes its change back", "writer changes the history"],
)
@LLMS
def test_checks_stay_after_a_failed_exec(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    role: dict[str, Any],
    change: dict[str, Any],
    task: str,
    problem: str,
) -> None:
    commit_file(root, "packages/domain/c.py", b"second\n")
    exec_fails_after(root, monkeypatch, role, **change)
    artifact = start(root, task)

    assert artifact.status == "rejected", artifact.summary
    assert problem in artifact.summary
    assert USED_NOTE not in caplog.text
    assert_no_result(root, sbx, artifact)


@LLMS
def test_finished_answer_of_a_writer_without_commits(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: dict[str, Any],
) -> None:
    exec_fails_after(root, monkeypatch, role)
    artifact = start(root, "true")
    assert (artifact.status, artifact.summary) == (
        "failed",
        "The agent made no commits.\nDone.",
    )
    assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize("role", [CLAUDE], ids=["claude"])
def test_agent_that_never_started_is_an_error(
    root: Path, sbx: Path, role: dict[str, Any]
) -> None:
    fake = "#!/bin/bash\necho 'error: unknown option' >&2\nexit 2\n"
    (sbx.parent / "bin" / role["agent"]).write_text(fake)
    save_role(root, **role)
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "error"
    assert artifact.summary.endswith("error: unknown option")
    assert_no_result(root, sbx, artifact)


def test_deleted_base_branch_is_a_failure_of_the_agent(root: Path, sbx: Path) -> None:
    save_role(root, **CLAUDE)
    artifact = start(root, f"{GOOD_TASK} && git branch -qm main other")
    assert artifact.status == "failed"
    assert "refs/heads/main" in artifact.summary
    assert "Done." in artifact.summary
    assert artifact.peak_memory_mb == 700
    assert (artifact.cpu_time_us, artifact.cpu_wait_us) == (1_356_368, 29_764)
    assert artifact.usage is not None
    assert_no_result(root, sbx, artifact)


def test_broken_commit_of_the_sandbox_is_refused(root: Path, sbx: Path) -> None:
    task = " && ".join(
        [
            GOOD_TASK,
            # The same commit, but the email of the author has no closing bracket.
            "git cat-file commit @ | sed '/^author /s/>//' "
            "| git hash-object -t commit -w --stdin --literally > .git/broken",
            'git update-ref refs/heads/main "$(cat .git/broken)"',
            "echo all done",
        ]
    )
    artifact = start(root, task)
    assert artifact.status == "failed", artifact.summary
    assert "No usable branch in the sandbox." in artifact.summary
    assert "badEmail" in artifact.summary
    assert artifact.summary.endswith("all done")
    assert_no_result(root, sbx, artifact)


def test_broken_fetch_into_the_repository_is_an_error(root: Path, sbx: Path) -> None:
    # A branch with the name "agent" leaves no place for agent/<task>.
    git(root, "branch", "agent")
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "error"
    assert_no_result(root, sbx, artifact)
    # What the run found before the failure stays.
    assert artifact.output_sha is None
    assert len(artifact.commits) == 1
    assert artifact.changed_paths == ["packages/domain/new.py"]
    assert artifact.input_sha == git(root, "rev-parse", "main")
    assert artifact.peak_memory_mb == 700
    assert (artifact.cpu_time_us, artifact.cpu_wait_us) == (1_356_368, 29_764)


@pytest.mark.parametrize(
    ("file", "numbers"),
    [
        ("memory.peak", (None, 1_356_368, 29_764)),
        ("cpu.stat", (700, None, 29_764)),
        ("cpu.pressure", (700, 1_356_368, None)),
    ],
)
def test_unreadable_counter_keeps_the_result(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    file: str,
    numbers: tuple[int | None, ...],
) -> None:
    monkeypatch.setenv("FAKE_FAIL_READ", file)

    artifact = start(root, GOOD_TASK)

    found = (artifact.peak_memory_mb, artifact.cpu_time_us, artifact.cpu_wait_us)
    assert found == numbers
    assert artifact.status == "ok"
    assert agent_branches(root) == [artifact.branch]
    assert list((sbx / "boxes").iterdir()) == []


def test_each_run_has_the_counters_of_its_own_sandbox(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = start(root, GOOD_TASK)
    monkeypatch.setenv("FAKE_CPU_STAT", "usage_usec 5")
    monkeypatch.setenv("FAKE_CPU_PRESSURE", "some avg10=0.00 total=0")

    second = start(root, "echo 2 > packages/domain/other.py && " + COMMIT)

    assert (first.cpu_time_us, first.cpu_wait_us) == (1_356_368, 29_764)
    assert (second.cpu_time_us, second.cpu_wait_us) == (5, 0)
    read = [call[1] for call in calls(sbx) if call[0] == "exec" and call[2] == "cat"]
    assert read == [
        f"commiteam-{run.task_id}" for run in (first, second) for _ in "123"
    ]


def test_bad_exit_code_after_a_good_result(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_EXIT", "3")
    save_role(root, **CLAUDE)
    artifact = start(root, GOOD_TASK)
    assert (artifact.status, artifact.summary) == ("failed", "exit code 3\nDone.")
    assert artifact.usage is not None
    assert_no_result(root, sbx, artifact)


def test_sandbox_that_hangs_is_a_timeout(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_run = subprocess.run

    def impatient(command: Any, **options: Any) -> Any:
        if "timeout" in command:
            options["timeout"] = 0.2
        return real_run(command, **options)

    monkeypatch.setattr(subprocess, "run", impatient)
    monkeypatch.setenv("FAKE_HANG", "1")
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "timeout"
    assert "did not answer" in artifact.summary
    assert_no_result(root, sbx, artifact)


def saved(root: Path, artifact: Artifact) -> Artifact:
    file = root.parent / "state/tasks" / artifact.task_id / "artifact.json"
    return Artifact.model_validate_json(file.read_text())


def test_broken_create_still_leaves_an_artifact(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_SBX_FAIL", "create")
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "error"
    assert "create is broken" in artifact.summary
    assert artifact.input_sha == git(root, "rev-parse", "main")
    assert agent_branches(root) == []
    assert saved(root, artifact) == artifact
    numbers = (artifact.peak_memory_mb, artifact.cpu_time_us, artifact.cpu_wait_us)
    assert numbers == (None, None, None)


def test_sandbox_of_a_half_done_create_is_removed(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_role(root, network={"allow": ["example.com:443"]})
    # `sbx create` works, the network rule after it does not.
    monkeypatch.setenv("FAKE_SBX_FAIL", "policy")
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "error"
    assert "policy is broken" in artifact.summary
    assert_no_result(root, sbx, artifact)


# A circle of imports shows only when the module in it is imported first.
@pytest.mark.parametrize("module", ["config", "decisions", "roles", "sbx", "run"])
def test_module_can_be_imported_first(module: str) -> None:
    call(sys.executable, "-c", f"import commiteam.runner.{module}")


def test_sbx_that_cannot_start_still_leaves_an_artifact(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = sbx.parent / "bin"
    (commands / "sbx").unlink()
    # Without the other folders, or the real sbx of the host could start.
    monkeypatch.setenv("PATH", str(commands))
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "error"
    assert "cannot start sbx" in artifact.summary
    assert saved(root, artifact) == artifact


def test_agent_that_cannot_start_still_leaves_an_artifact(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_run = subprocess.run

    def broken(command: Any, **options: Any) -> Any:
        if "timeout" in command:
            raise PermissionError("no")
        return real_run(command, **options)

    monkeypatch.setattr(subprocess, "run", broken)
    artifact = start(root, GOOD_TASK)
    assert (artifact.status, artifact.summary) == ("error", "cannot start sbx: no")
    assert saved(root, artifact) == artifact
    assert_no_result(root, sbx, artifact)


@pytest.mark.parametrize("status", ["ok"])
def test_failed_cleanup_keeps_the_result(
    root: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    save_role(root, **CLAUDE)
    monkeypatch.setenv("FAKE_SBX_FAIL", "rm")
    artifact = start(root, GOOD_TASK)
    assert artifact.status == status
    assert "broken" not in artifact.summary
    assert artifact.cleanup_error is not None
    assert "rm is broken" in artifact.cleanup_error
    assert len(agent_branches(root)) == 1
    assert saved(root, artifact) == artifact


def test_leftover_sandbox_is_removed_or_stops_the_next_run(
    root: Path, sbx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = sbx / "boxes/commiteam-of-another-state-dir"
    other.mkdir()
    monkeypatch.setenv("FAKE_SBX_FAIL", "rm")
    start(root, GOOD_TASK)
    artifact = start(root, GOOD_TASK)
    assert artifact.status == "error"
    assert "rm is broken" in artifact.summary
    assert [call[0] for call in calls(sbx)].count("create") == 1

    monkeypatch.delenv("FAKE_SBX_FAIL")
    assert start(root, GOOD_TASK).status == "ok"
    assert list((sbx / "boxes").iterdir()) == [other]


@pytest.mark.parametrize("prefix", ["commiteam-"])
def test_sandbox_of_a_crashed_run_is_removed(
    root: Path, sbx: Path, prefix: str
) -> None:
    # The host process died: there is a task folder, but no artifact.
    (root.parent / "state/tasks/20261219-101500-ab12").mkdir(parents=True)
    (sbx / f"boxes/{prefix}20261219-101500-ab12").mkdir()
    assert start(root, GOOD_TASK).status == "ok"
    assert list((sbx / "boxes").iterdir()) == []


@pytest.mark.parametrize("prefix", ["commiteam-"])
def test_sandbox_without_a_task_folder_stays(
    root: Path, sbx: Path, prefix: str
) -> None:
    tasks = root.parent / "state/tasks"
    (tasks / "folder").mkdir(parents=True)
    (tasks / "20261219-101500-ab12-old").mkdir()
    for file in ("notes", "20261219-101500-ab12"):
        (tasks / file).write_text("not a task")
    names = {path.name for path in tasks.iterdir()} | {"20261219-101500-0000"}
    boxes = {f"{prefix}{name}" for name in names}
    for box in boxes:
        (sbx / "boxes" / box).mkdir()
    assert start(root, GOOD_TASK).status == "ok"
    assert {path.name for path in (sbx / "boxes").iterdir()} == boxes


def test_half_written_artifact_is_not_visible(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = start(root, GOOD_TASK)
    real_write = Path.write_text

    def full_disk(path: Path, text: str) -> int:
        real_write(path, text[:20])
        raise OSError("no space")

    monkeypatch.setattr(Path, "write_text", full_disk)
    with pytest.raises(OSError, match="no space"):
        artifact.save(tmp_path)
    assert not (tmp_path / "artifact.json").exists()


def test_call_reports_a_missing_program() -> None:
    with pytest.raises(RunError, match="cannot start no-such-program"):
        call("no-such-program")


@pytest.mark.parametrize(
    ("log", "code", "status"),
    [
        ('{"type":"result","is_error":true,"result":"Error"}', "1", "error"),
    ],
    ids=["both bad"],
)
def test_failed_claude(
    root: Path,
    sbx: Path,
    monkeypatch: pytest.MonkeyPatch,
    log: str,
    code: str,
    status: str,
) -> None:
    save_role(root, **CLAUDE)
    monkeypatch.setenv("FAKE_CLAUDE_LOG", log)
    monkeypatch.setenv("FAKE_CLAUDE_EXIT", code)
    artifact = start(root, GOOD_TASK)
    assert artifact.status == status
    assert f"exit code {code}" in artifact.summary
    assert_no_result(root, sbx, artifact)


def test_unknown_base_branch(root: Path) -> None:
    artifact = start(root, GOOD_TASK, base_ref="nothing")
    assert artifact.status == "error"
    assert "nothing" in artifact.summary


@pytest.mark.parametrize("field", ["mounts", "write_mounts"])
@pytest.mark.parametrize(
    "place",
    ["root", "root/packages", "parent", "state", "config", "platform"],
)
def test_host_folder_cannot_overlap_a_protected_place(
    root: Path, sbx: Path, field: str, place: str
) -> None:
    folder = {
        "root": root,
        "root/packages": root / "packages",
        "parent": root.parent,
        "state": root.parent / "state",
        "config": root.parent / "config/roles",
        "platform": Path(__file__).resolve().parents[1] / "src",
    }[place]
    save_role(root, **{field: [str(folder)]})
    with pytest.raises(ValueError, match="overlaps"):
        start(root, GOOD_TASK)
    assert not (sbx / "calls.jsonl").exists()


def test_config_inside_the_repository_is_refused(root: Path) -> None:
    shutil.copytree(root.parent / "config", root / "config")
    with pytest.raises(ValueError, match="outside the repository"):
        run("worker", GOOD_TASK, config_file=root / "config/config.yaml")


def test_only_one_run_at_a_time(root: Path, tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    with (tmp_path / "state/run.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(RunError, match="another run"):
            start(root, GOOD_TASK)
    assert start(root, GOOD_TASK).status == "ok"


def test_call_adds_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FROM_HOST", "host")
    command = ("bash", "-c", 'echo "$FROM_HOST $TOKEN"')
    assert call(*command, env={"TOKEN": "some-token"}) == "host some-token\n"


def test_call_hides_the_environment_in_errors() -> None:
    # The long value crosses the place where the error text is cut.
    env = {"A": "a-secret", "B": "a-secret-" + "x" * 1500, "EMPTY": ""}
    script = 'echo "$B $A $B" >&2; exit 3'
    with pytest.raises(RunError, match="exit code 3") as error:
        call("bash", "-c", script, "a-secret", env=env)
    assert "secret" not in str(error.value)
    assert "xxx" not in str(error.value)
    assert "*** *** ***" in str(error.value)


def test_call_keeps_short_values_in_errors() -> None:
    env = {"TOKEN": "some-token", "GIT_TERMINAL_PROMPT": "0"}
    with pytest.raises(RunError) as error:
        call("bash", "-c", 'echo "error: 403 $TOKEN" >&2; exit 1', env=env)
    assert str(error.value).endswith("error: 403 ***")


RESET = datetime(2026, 12, 20, 12, 30, tzinfo=UTC)
LIMITS: dict[str, Any] = {
    "resetsAt": int(RESET.timestamp()),
    "rateLimitType": "five_hour",
    "unifiedWindows": {
        "five_hour": {"utilization": 0.31, "status": "allowed"},
        "seven_day": {"utilization": 0.14, "status": "allowed"},
    },
}
USED: dict[str, Any] = {
    "total_cost_usd": 0.5,
    "usage": {
        "input_tokens": 1,
        "cache_creation_input_tokens": 10,
        "cache_read_input_tokens": 100,
        "output_tokens": 9,
    },
}
# Valid JSON that is too deep for the parser, and half of a surrogate pair.
TOO_DEEP = "[" * 200_000 + "]" * 200_000
HALF = "\ud800"


def usage(
    cost: float | None = None,
    tokens: tuple[int | None, int | None] = (None, None),
    **limits: float,
) -> Usage:
    return Usage(
        cost_usd=cost, input_tokens=tokens[0], output_tokens=tokens[1], limits=limits
    )


def result(text: Any, is_error: Any, **fields: Any) -> str:
    event = {"type": "result", "subtype": "success", "is_error": is_error}
    return json.dumps(event | {"result": text} | fields)


def rate_limit(status: str, **fields: Any) -> str:
    info = {"status": status} | fields
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": info})


@pytest.mark.parametrize(
    ("lines", "status"),
    [
        ([rate_limit("allowed"), result("Done", False)], "ok"),
        ([result("Not logged in · Please run /login", True)], "error"),
        ([rate_limit("rejected"), result("Error", True)], "limit"),
        ([result("You've hit your session limit · resets 3:45pm", True)], "limit"),
        ([rate_limit("rejected"), rate_limit("allowed"), result("X", True)], "error"),
        (["plain text", "[1]", '"text"', rate_limit("allowed")], "failed"),
        ([TOO_DEEP, result("Done", False)], "ok"),
        ([result("Done", "no")], "failed"),
        (["plain text", "[1]", '"text"', '{"level": "error"}'], "error"),
        ([rate_limit("rejected")], "limit"),
        ([rate_limit("rejected"), rate_limit("allowed")], "failed"),
        ([], "error"),
    ],
)
def test_read_claude_log(lines: list[str], status: str) -> None:
    assert read_claude_log("\n".join(lines)).status == status


def test_claude_usage() -> None:
    old = rate_limit("allowed", unifiedWindows={"five_hour": {"utilization": 0.1}})
    lines = [old, rate_limit("allowed", **LIMITS), result("Done", False, **USED)]
    expected = usage(0.5, (111, 9), five_hour=0.31, seven_day=0.14)
    # The reset time is only for a reached limit.
    outcome = read_claude_log("\n".join(lines))
    assert outcome == Outcome("ok", "Done", None, expected)


# The windows as Claude reports them, seen on 2026-12-25.
WINDOWS_EVENT: dict[str, Any] = {
    "five_hour": {"utilization": 0.48, "resetsAt": 1798173600, "status": "allowed"},
    "seven_day": {"utilization": 0.61, "resetsAt": 1798599600, "status": "allowed"},
}
WINDOW_SHARES = {"five_hour": 0.48, "seven_day": 0.61}
WINDOW_RESETS = {
    "five_hour": datetime(2026, 12, 25, 4, 40, tzinfo=UTC),
    "seven_day": datetime(2026, 12, 30, 3, 0, tzinfo=UTC),
}


def windows_used(windows: dict[str, Any]) -> Usage:
    used = read_claude_log(rate_limit("allowed", unifiedWindows=windows)).usage
    assert used is not None
    return used


def test_claude_windows_have_their_own_reset() -> None:
    used = windows_used(WINDOWS_EVENT)
    assert used.limits == WINDOW_SHARES
    assert used.limit_resets == WINDOW_RESETS


@pytest.mark.parametrize(
    "change",
    [{}]
    + [{"resetsAt": bad} for bad in (None, "1798173600", True, float("nan"), 10**15)],
)
def test_claude_window_without_a_usable_reset(change: dict[str, Any]) -> None:
    five_hour = {"utilization": 0.48} | change
    used = windows_used(WINDOWS_EVENT | {"five_hour": five_hour})
    assert used.limits == WINDOW_SHARES
    assert used.limit_resets == {"seven_day": WINDOW_RESETS["seven_day"]}


def test_claude_window_without_a_share_is_left_out() -> None:
    used = windows_used({"five_hour": {"resetsAt": 1798173600}})
    assert (used.limits, used.limit_resets) == ({}, {})


def test_claude_limit_without_a_result() -> None:
    outcome = read_claude_log(rate_limit("rejected", **LIMITS))
    assert (outcome.status, outcome.resets_at) == ("limit", RESET)


def test_claude_errors_are_the_summary() -> None:
    log = result(None, True, errors=["one", 2, "three"])
    assert read_claude_log(log).summary == "one\n\nthree"


def test_claude_text_with_odd_characters() -> None:
    # JSON keeps U+2028 as it is. Python counts it as the end of a line.
    log = json.dumps(json.loads(result("a\u2028b", False)), ensure_ascii=False)
    assert read_claude_log(log).summary == "a\u2028b"
    assert read_claude_log(result(f"a{HALF}", False)).summary == "a?"


@pytest.mark.parametrize("value", [None, "1", True, float("nan"), 10**400], ids=repr)
def test_odd_claude_fields_give_none(value: Any) -> None:
    info = {"resetsAt": value, "unifiedWindows": {"a": value, "b": {"utilization": 0}}}
    info["unifiedWindows"]["c"] = {"utilization": value}
    used = {"total_cost_usd": value, "usage": USED["usage"] | {"input_tokens": value}}
    lines = [rate_limit("rejected", **info), result(value, True, **used)]
    outcome = read_claude_log("\n".join(lines))
    assert (outcome.status, outcome.resets_at) == ("limit", None)
    assert outcome.usage is not None
    assert (outcome.usage.cost_usd, outcome.usage.limits) == (None, {"b": 0})

    for odd in (
        rate_limit("rejected", resetsAt=10**15, unifiedWindows=value),
        json.dumps({"type": "rate_limit_event", "rate_limit_info": value}),
    ):
        lines = [odd, result("Done", True, usage=value)]
        outcome = read_claude_log("\n".join(lines))
        assert (outcome.resets_at, outcome.usage) == (None, usage())


def codex(kind: str, **fields: Any) -> str:
    return json.dumps({"type": kind} | fields)


def codex_message(text: Any) -> str:
    item = {"id": "item_1", "type": "agent_message", "text": text}
    return codex("item.completed", item=item)


def codex_failure(text: Any) -> str:
    return codex("turn.failed", error={"message": text})


CODEX_USAGE = {"input_tokens": 100, "cached_input_tokens": 90, "output_tokens": 7}
CODEX_END = codex("turn.completed", usage=CODEX_USAGE)
CODEX_LIMIT = "You\u2019ve hit your usage limit. Try again later."


@pytest.mark.parametrize(
    ("lines", "status", "summary"),
    [
        ([codex_message("One"), codex_message("Two"), CODEX_END], "ok", "Two"),
        (
            [codex("error", message="Reconnecting 1/5"), codex_message("A"), CODEX_END],
            "ok",
            "A",
        ),
        (
            [codex("error", message=CODEX_LIMIT), codex_message("A"), CODEX_END],
            "ok",
            "A",
        ),
        ([codex_message("A"), codex_failure("No login")], "error", "No login"),
        ([codex("error", message="Old"), codex_failure(None)], "error", "Old"),
        ([codex_failure(CODEX_LIMIT)], "limit", CODEX_LIMIT),
        ([codex_failure("You are OUT OF CREDITS")], "limit", "You are OUT OF CREDITS"),
        ([codex_failure("You hit your spend cap")], "limit", "You hit your spend cap"),
        ([codex_failure("Quota exceeded.")], "limit", "Quota exceeded."),
        ([codex("error", message=CODEX_LIMIT)], "limit", CODEX_LIMIT),
        ([codex_message("out of credits")], "failed", "the agent gave no result"),
        (
            [codex("error", message=CODEX_LIMIT), codex("error", message="Other")],
            "failed",
            "the agent gave no result",
        ),
        ([codex_message("A")], "failed", "the agent gave no result"),
        (["plain text", "[1]", '"text"', "{"], "error", "the agent gave no result"),
        ([], "error", "the agent gave no result"),
    ],
)
def test_read_codex_log(lines: list[str], status: str, summary: str) -> None:
    outcome = read_codex_log("\n".join(lines), ENDED)
    assert outcome.status == status
    assert outcome.summary.splitlines()[0] == summary
    assert outcome.resets_at is None


@pytest.mark.parametrize("value", [None, "1", 1.5, -1], ids=repr)
def test_odd_codex_fields_give_none(value: Any) -> None:
    lines = [
        codex("item.completed", item=value),
        codex("turn.failed", error=value),
        codex("error", message=value),
        codex_message(value),
    ]
    summary = value if isinstance(value, str) else ""
    outcome = read_codex_log("\n".join(lines), ENDED)
    assert outcome == Outcome("error", summary, usage=usage())
    for used in (value, {"input_tokens": value, "output_tokens": value}):
        log = codex("turn.completed", usage=used)
        assert read_codex_log(log, ENDED) == Outcome("ok", "", usage=usage())
