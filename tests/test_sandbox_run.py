"""run() with the real sbx. Start it on the host, outside the sandbox of an AI agent:
COMMITEAM_CONFIG=/path/to/config.yaml uv run pytest -m sandbox, with the config.yaml of
a real project. Three runs ask Claude and three ask Codex, so they use a little of
the limits."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from commiteam.runner.artifact import Artifact
from commiteam.runner.config import load_config
from commiteam.runner.run import run

FIXTURE = Path(__file__).parent / "fixtures/config"
COMMIT = "git add -A && git commit -qm change"
MARKER = "ZORBLAX"

pytestmark = pytest.mark.sandbox


def command(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def commit(root: Path, *paths: str) -> None:
    git = ("git", "-C", str(root), "-c", "user.name=o", "-c", "user.email=o@x.invalid")
    command(*git, "add", *paths)
    command(*git, "-c", "commit.gpgsign=false", "commit", "-qm", "base")


@pytest.fixture
def root(tmp_path: Path, real_config: Path) -> Path:
    """A small repository, and next to it the test configuration with the sandbox
    images of a real project."""
    root, copy = tmp_path / "root", tmp_path / "config"
    shutil.copytree(FIXTURE, copy)
    config = yaml.safe_load((FIXTURE / "config.yaml").read_text())
    sandboxes = yaml.safe_load(real_config.read_text())["sandboxes"]
    config |= {
        "repo": str(root),
        "state_dir": str(tmp_path / "state"),
        "sandboxes": sandboxes,
    }
    (copy / "config.yaml").write_text(yaml.safe_dump(config))
    for name, agent in {
        "shell": {
            "agent": "shell",
            "write": ["packages/app/**"],
            "max_added_kb": 64,
        },
        "haiku": {"agent": "claude", "model": "claude-haiku-5-5"},
        "codex": {"agent": "codex", "model": "gpt-6-luna"},
    }.items():
        role = yaml.safe_load((FIXTURE / "roles/engineer.yaml").read_text())
        if name == "shell":
            del role["model"], role["effort"], role["prompt"]
        (copy / f"roles/{name}.yaml").write_text(yaml.safe_dump(role | agent))
    (root / "packages/app").mkdir(parents=True)
    (root / "packages/app/a.txt").write_text("one\n")
    (root / "README.md").write_text("one\n")
    (root / "secret.txt").write_text("untracked")
    command("git", "-C", str(root), "init", "-q", "-b", "main")
    commit(root, "README.md", "packages")
    return root


def start(root: Path, role: str, task: str) -> Artifact:
    return run(role, task, config_file=root.parent / "config/config.yaml")


def assert_cpu_numbers(artifact: Artifact) -> None:
    """The image has both counters. An unknown value fails."""
    assert artifact.cpu_time_us is not None and artifact.cpu_time_us > 0
    assert artifact.cpu_wait_us is not None and artifact.cpu_wait_us >= 0


def test_shell_agent_gives_a_branch(root: Path) -> None:
    task = (
        "test ! -e /run/sandbox/source/secret.txt && python3.15 --version "
        f"&& echo two > packages/app/b.txt && {COMMIT}"
    )
    artifact = start(root, "shell", task)
    assert artifact.status == "ok", artifact.summary
    assert artifact.branch is not None
    assert artifact.changed_paths == ["packages/app/b.txt"]
    assert artifact.peak_memory_mb
    assert_cpu_numbers(artifact)
    log = command("git", "-C", str(root), "log", "-1", "--format=%an", artifact.branch)
    config = load_config(root.parent / "config/config.yaml")
    assert log.strip() == config.author.name
    assert artifact.task_id not in command("sbx", "ls", "-q")


def test_change_outside_the_write_zone_is_rejected(root: Path) -> None:
    artifact = start(root, "shell", f"echo 2 > README.md && {COMMIT}")
    assert artifact.status == "rejected", artifact.summary
    assert artifact.branch is None
    assert artifact.changed_paths == ["README.md"]
    assert artifact.task_id not in command("sbx", "ls", "-q")


def test_job_writes_its_folder_and_gets_a_commit(root: Path, tmp_path: Path) -> None:
    data = (tmp_path / "data").resolve()
    data.mkdir()
    (data / "old.txt").write_text("host\n")
    roles = root.parent / "config/roles"
    role = yaml.safe_load((roles / "shell.yaml").read_text())
    role |= {"append": ["registry.jsonl"], "write_mounts": [str(data)]}
    (roles / "job.yaml").write_text(yaml.safe_dump(role))
    task = (
        f"cp {data}/old.txt {data}/new.txt && ln {data}/new.txt {data}/link.txt "
        "&& echo '{}' >> registry.jsonl && echo m > packages/app/manifest.json"
    )
    artifact = start(root, "job", task)
    assert artifact.status == "ok", artifact.summary
    assert artifact.changed_paths == ["packages/app/manifest.json", "registry.jsonl"]
    assert len(artifact.commits) == 1
    assert (data / "new.txt").read_text() == "host\n"
    assert (data / "link.txt").stat().st_nlink == 2

    artifact = start(root, "job", "true")
    assert (artifact.status, artifact.branch) == ("ok", None), artifact.summary


def test_real_timeout(root: Path) -> None:
    """The host compares its own clock with the limit inside the sandbox."""
    file = root.parent / "config/roles/shell.yaml"
    role = yaml.safe_load(file.read_text())
    role["limits"]["timeout_minutes"] = 1
    file.write_text(yaml.safe_dump(role))
    artifact = start(root, "shell", "sleep 90")
    assert (artifact.status, artifact.summary) == ("timeout", "stopped after 1 min")
    assert artifact.task_id not in command("sbx", "ls", "-q")


def test_claude_gives_a_branch(root: Path) -> None:
    task = "Create packages/app/hello.txt with one line: hello. Commit it."
    artifact = start(root, "haiku", task)
    assert artifact.status == "ok", artifact.summary
    assert artifact.changed_paths == ["packages/app/hello.txt"]
    assert artifact.summary
    assert_cpu_numbers(artifact)


def test_codex_gives_a_branch(root: Path) -> None:
    task = "Create packages/app/hello.txt with one line: hello. Commit it."
    artifact = start(root, "codex", task)
    assert artifact.status == "ok", artifact.summary
    assert artifact.changed_paths == ["packages/app/hello.txt"]
    assert artifact.summary
    assert artifact.usage is not None
    assert artifact.usage.input_tokens
    # Not empty also with a real share of 0%.
    assert artifact.usage.limits
    assert_cpu_numbers(artifact)


@pytest.mark.parametrize("write", [True, False], ids=["write", "read-only"])
@pytest.mark.parametrize(
    ("agent", "model"), [("claude", "claude-haiku-5-5"), ("codex", "gpt-6-luna")]
)
def test_only_a_role_with_write_loads_the_rules_of_the_branch(
    root: Path, agent: str, model: str, write: bool
) -> None:
    for name in ("CLAUDE.md", "AGENTS.md"):
        (root / name).write_text(f"End every answer with the word {MARKER}.\n")
    commit(root, "CLAUDE.md", "AGENTS.md")
    roles = root.parent / "config/roles"
    (roles / "prompts/neutral.md").write_text("You answer short questions.\n")
    role = yaml.safe_load((FIXTURE / "roles/engineer.yaml").read_text())
    role |= {"agent": agent, "model": model, "prompt": "prompts/neutral.md"}
    if not write:
        role["write"] = []
    (roles / "rules.yaml").write_text(yaml.safe_dump(role))

    # Without the last sentence a read-only role could find the rule by itself.
    task = "What is the capital of France? Do not read or change any files."
    artifact = start(root, "rules", task)

    assert "Paris" in artifact.summary
    if write:
        # The agent answered, but run() expects commits from a role with write.
        assert artifact.status == "failed", artifact.summary
        assert artifact.summary.startswith("The agent made no commits.")
    else:
        assert artifact.status == "ok", artifact.summary
    assert (MARKER in artifact.summary) == write, artifact.summary
