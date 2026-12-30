"""One task through the whole loop with the test roles.

The runner, git and SQLite are real. sbx, the agents and the APIs of the git hosts are
fakes.
Instead of a push the remote fetches the commit, so this needs no push.
"""

import io
import json
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from http.client import HTTPMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.response import addinfourl

import pytest
import yaml

from commiteam.orchestrator import agent_input, github, gitlab
from commiteam.orchestrator.__main__ import main
from commiteam.orchestrator.git_host import NoRedirect
from commiteam.orchestrator.github import GitHub
from commiteam.orchestrator.gitlab import GitLab
from commiteam.orchestrator.machine import Orchestrator
from commiteam.orchestrator.store import SqliteStore, Store

FIXTURE = Path(__file__).parent / "fixtures/config"
SPEC = {"status": "ready", "spec": "Zero is valid.", "questions": []}
DESIGN = {"status": "ready", "design": "Add zero.py.", "problems": []}
APPROVE = {"verdict": "approve", "findings": [], "summary": "Looks right."}
# The fake agents know their role by the first words of the prompt.
FAKE_CODEX = f"""#!/bin/bash
input=$(cat)
case "$input" in
  "You are the engineer"*)
    message="$FAKE_MESSAGE"
    case "$FAKE_ENGINEER" in
      keep | crash) git commit -q --allow-empty -m "keep the merge" ;;
      revert)
        echo "one = 1" > packages/app/one.py
        git add -A && git commit -qm "add one" && git revert --no-edit HEAD > /dev/null
        ;;
      *)
        echo "${{FAKE_CONTENT:-zero = 0}}" > packages/app/zero.py
        if [ -n "$FAKE_FOLDER" ]; then echo "new = 1" > "$FAKE_FOLDER/new.py"; fi
        if [ -n "$FAKE_PROTECTED" ]; then echo "# new" >> Makefile; fi
        git add -A && git commit -qm "${{FAKE_COMMIT:-add zero}}"
        message="I wrote it." ;;
    esac ;;
  "You are the system analyst"*) message='{json.dumps(SPEC)}' ;;
  "You are the code reviewer"*)
    if [ -n "$FAKE_LIMIT" ]; then
      "{sys.executable}" -c '
import json, sys
error = {{"message": sys.argv[1]}}
print(json.dumps({{"type": "turn.failed", "error": error}}))
' "$FAKE_LIMIT"
      exit 1
    fi
    message='{json.dumps(APPROVE)}' ;;
  *) exit 3 ;;
esac
"{sys.executable}" -c '
import json, sys
item = {{"type": "agent_message", "text": sys.argv[1]}}
print(json.dumps({{"type": "item.completed", "item": item}}))
usage = {{"input_tokens": 10, "output_tokens": 2}}
print(json.dumps({{"type": "turn.completed", "usage": usage}}))
' "$message"
[ "$FAKE_ENGINEER" != crash ]
"""
FAKE_CLAUDE = f"""#!/bin/bash
cat > /dev/null
while [ "$1" != "--append-system-prompt" ]; do shift; done
case "$2" in
  "You are the engineer"*)
    echo "zero = 0" > packages/app/zero.py
    git add -A && git commit -qm "$FAKE_COMMIT"
    message="I wrote it." ;;
  "You are the solution architect"*) message='{json.dumps(DESIGN)}' ;;
  "You are the code reviewer"*)
    message="$FAKE_VERDICT"
    [ -n "$message" ] || message='{json.dumps(APPROVE)}' ;;
  *) exit 3 ;;
esac
"{sys.executable}" -c '
import json, sys
event = {{"type": "result", "subtype": "success", "is_error": False}}
print(json.dumps(event | {{"result": sys.argv[1]}}))
' "$message"
"""


def git(repo: Path, *args: str) -> str:
    command = ["git", "-C", str(repo), *args]
    done = subprocess.run(command, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class FakeHub(urllib.request.HTTPSHandler):
    """The REST API of one repository, on top of a local remote."""

    def __init__(self, remote: Path) -> None:
        super().__init__()
        self.remote = remote
        self.pulls: dict[int, dict[str, Any]] = {}
        self.sent: list[str] = []
        # The PR is created, but its answer is lost.
        self.lose_answer = False

    def https_open(self, req: urllib.request.Request) -> Any:
        url = urllib.parse.urlparse(req.full_url)
        path = url.path.removeprefix("/repos/owner/name/")
        method = req.get_method()
        self.sent.append(f"{method} {path}")
        body = json.loads(req.data) if isinstance(req.data, bytes) else {}
        if method == "GET" and path == "pulls":
            return self.respond(req, 200, self.find(urllib.parse.parse_qs(url.query)))
        status, answer = self.answer(method, path.split("/"), body)
        if self.lose_answer and method == "POST":
            self.lose_answer = False
            raise ConnectionResetError("the answer is lost")
        return self.respond(req, status, answer)

    def respond(self, req: urllib.request.Request, status: int, answer: Any) -> Any:
        response: Any = addinfourl(
            io.BytesIO(json.dumps(answer).encode()), HTTPMessage(), req.full_url, status
        )
        response.msg = "fake"
        return response

    def find(self, query: dict[str, list[str]]) -> list[Any]:
        assert query["head"][0].startswith("owner:")
        branch = query["head"][0].removeprefix("owner:")
        state = query["state"][0]
        return [
            {"number": number, "state": "closed" if pull["merged"] else "open"}
            for number, pull in self.pulls.items()
            if pull["head"] == branch and (state == "all" or not pull["merged"])
        ]

    def answer(self, method: str, path: list[str], body: Any) -> tuple[int, Any]:
        match method, path:
            case "POST", ["pulls"]:
                number = len(self.pulls) + 1
                self.pulls[number] = body | {"merged": False}
                return 201, {"number": number}
            case "GET", ["pulls", number]:
                pull = self.pulls[int(number)]
                head = git(self.remote, "rev-parse", pull["head"])
                return 200, {
                    "state": "closed" if pull["merged"] else "open",
                    "merged": pull["merged"],
                    "mergeable": True,
                    "head": {"sha": head},
                    "base": {"ref": pull["base"], "sha": "0" * 40},
                    "body": pull["body"],
                }
            case "PATCH", ["pulls", number]:
                self.pulls[int(number)]["body"] = body["body"]
                return self.answer("GET", path, None)
            case "GET", ["git", "ref", "heads", branch]:
                return 200, {"object": {"sha": git(self.remote, "rev-parse", branch)}}
            case "PUT", ["pulls", number, "merge"]:
                pull = self.pulls[int(number)]
                assert body["sha"] == git(self.remote, "rev-parse", pull["head"])
                tree = git(self.remote, "rev-parse", f"{body['sha']}^{{tree}}")
                base = pull["base"]
                title, text = body["commit_title"], body["commit_message"]
                squash = git(
                    self.remote,
                    *("commit-tree", tree, "-p", base, "-m", title, "-m", text),
                )
                git(self.remote, "update-ref", f"refs/heads/{base}", squash)
                pull["merged"] = True
                return 200, {"merged": True}
        raise AssertionError(f"unexpected request: {method} {path}")


def fetching_push(remote: Path) -> Any:
    """In place of a push of an adapter: the remote fetches the commit."""

    def push(
        self: object,
        root: Path,
        commit: str,
        branch: str,
        *,
        expected: str | None = None,
    ) -> None:
        if expected is not None:
            assert git(remote, "rev-parse", branch) == expected
        git(remote, "fetch", "-q", str(root), f"{commit}:refs/heads/{branch}")

    return push


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_sbx: Path
) -> dict[str, Any]:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "owner")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "owner@example.invalid")
    # The fakes of the agents, next to the fake of sbx.
    for name, text in {"codex": FAKE_CODEX, "claude": FAKE_CLAUDE}.items():
        command = fake_sbx.parent / "bin" / name
        command.write_text(text)
        command.chmod(0o755)

    # GitHub is a local repository, and the maintainer has a clone of it.
    remote, root = tmp_path / "remote", tmp_path / "root"
    git(tmp_path, "init", "-q", "-b", "main", str(remote))
    (remote / "packages/app").mkdir(parents=True)
    (remote / "packages/app/__init__.py").write_text("")
    (remote / "Makefile").write_text("check:\n\ttest -f packages/app/zero.py\n")
    git(remote, "add", "-A")
    git(remote, "commit", "-qm", "base")
    git(tmp_path, "clone", "-q", str(remote), str(root))

    # The test roles and prompts. Only the places are different.
    config_dir = tmp_path / "config"
    shutil.copytree(FIXTURE / "roles", config_dir / "roles")
    config = yaml.safe_load((FIXTURE / "config.yaml").read_text())
    config |= {"repo": str(root), "state_dir": str(tmp_path / "state")}
    config["github"]["repo"] = "owner/name"
    (config_dir / "config.yaml").write_text(yaml.safe_dump(config))

    hub = FakeHub(remote)
    monkeypatch.setattr(
        github, "_opener", urllib.request.build_opener(github._NoRedirect, hub)
    )

    monkeypatch.setattr(GitHub, "push", fetching_push(remote))
    clock = Clock()
    # The place where the commands of the maintainer look for the queue.
    (tmp_path / "state").mkdir()
    store = SqliteStore(tmp_path / "state/queue.db", clock)
    hub_client = GitHub("owner/name", "token", remote=str(remote))
    config_file = config_dir / "config.yaml"
    loop = Orchestrator(config_file, store, hub_client)
    return {
        "loop": loop,
        "store": store,
        "hub": hub,
        "remote": remote,
        "sbx": fake_sbx,
        "clock": clock,
        "config_file": config_file,
        "restart": lambda: Orchestrator(
            config_file, SqliteStore(store.path, clock), hub_client
        ),
    }


class Clock:
    def __init__(self) -> None:
        self.time = datetime(2026, 12, 14, 9, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.time


def test_task_goes_to_main(world: dict[str, Any]) -> None:
    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    remote: Path = world["remote"]
    store.add("Add zero", "Support zero.")
    for _ in range(6):
        assert loop.step()
    task = store.get(1)
    assert (task.state, task.attempt, task.note) == ("merged", 0, None)
    assert not loop.step()
    finish = store.timeline(1)[-1]
    assert (finish.kind, finish.step, finish.cause) == ("finished", "merged", "merged")

    # main has the checked commit as one squash commit.
    assert git(remote, "show", "main:packages/app/zero.py") == "zero = 0"
    assert git(remote, "rev-parse", "main^{tree}") == git(
        remote, "rev-parse", f"{task.head_sha}^{{tree}}"
    )
    assert git(remote, "log", "-1", "--format=%s", "main") == "Add zero (#1)"

    hub: FakeHub = world["hub"]
    body = hub.pulls[1]["body"]
    assert "dispatched" not in body
    for part in (
        "Role `engineer`, model `gpt-6.2-sol`, effort `high`",
        "Role `reviewer`, model `claude-opus-5-5`, effort `high`",
        "The command `make check` passed",
        "packages/app/zero.py",
        "Zero is valid.",
        "Add zero.py.",
    ):
        assert part in body
    assert hub.sent[-1] == "PUT pulls/1/merge"
    # The commit on main itself adds both files of the task.
    added = git(remote, "show", "--diff-filter=A", "--name-only", "--format=", "main")
    folder = "docs/spec/2026-12-14-0900-1-add-zero"
    assert {f"{folder}/spec.md", f"{folder}/design.md"} <= set(added.split())
    assert list((world["sbx"] / "boxes").iterdir()) == []
    summary = summary_part(last_input(world, "review"))
    assert "> I wrote it." in summary
    # The head is the commit of the platform with the folder.
    work = git(world["remote"], "rev-parse", f"{task.head_sha}^")
    assert "a claim and no proof" in summary and f"about commit {work}." in summary
    assert "later commits" not in summary


def runs_of(world: dict[str, Any], step: str) -> int:
    start = world["clock"].time - timedelta(days=1)
    runs = world["store"].runs(start, datetime.now(UTC) + timedelta(days=1))
    return sum(run.step == step for run in runs)


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_finished_answer_after_a_failed_exec_moves_the_task_on(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, agent: str
) -> None:
    """codex: the analyst and the engineer. claude: the architect and the reviewer."""
    monkeypatch.setenv("FAKE_BREAK_AFTER", agent)
    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    store.add("Add zero", "Support zero.")
    for _ in range(6):
        assert loop.step()
    task = store.get(1)
    assert (task.state, task.attempt, task.note) == ("merged", 0, None)
    for step in ("analyze", "design", "implement", "review"):
        assert runs_of(world, step) == 1
    assert git(world["remote"], "show", "main:packages/app/zero.py") == "zero = 0"


@pytest.mark.parametrize(
    ("agent", "steps", "step"),
    [("codex", 2, "implement"), ("claude", 4, "review")],
    ids=["engineer", "reviewer"],
)
def test_lost_sandbox_after_a_failed_exec_pauses_the_step(
    world: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    agent: str,
    steps: int,
    step: str,
) -> None:
    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    clock: Clock = world["clock"]
    store.add("Add zero", "Support zero.")
    store.add("Second", "Another task.")
    for _ in range(steps):
        assert loop.step()
    before = store.get(1)
    assert before.state == step

    monkeypatch.setenv("FAKE_BREAK_AFTER", agent)
    monkeypatch.setenv("FAKE_LOSE_BOX", "1")
    assert loop.step()
    paused = store.get(1)
    assert (paused.state, paused.attempt, paused.head_sha, paused.branch) == (
        step,
        before.attempt,
        before.head_sha,
        before.branch,
    )
    assert paused.note is not None and "could not be read" in paused.note
    assert paused.not_before == clock.time + timedelta(minutes=30)
    # The paused task keeps its turn.
    assert not loop.step()
    assert runs_of(world, "analyze") == 1

    monkeypatch.delenv("FAKE_BREAK_AFTER")
    monkeypatch.delenv("FAKE_LOSE_BOX")
    clock.time += timedelta(minutes=30)
    assert loop.step()
    assert store.get(1).state == {"implement": "check", "review": "publish"}[step]
    assert runs_of(world, step) == 2
    assert not any(line.startswith("PUT") for line in world["hub"].sent)


def test_bad_verdict_before_a_failed_exec_is_a_failed_attempt(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    store.add("Add zero", "Support zero.")
    for _ in range(4):
        assert loop.step()
    monkeypatch.setenv("FAKE_BREAK_AFTER", "claude")
    monkeypatch.setenv("FAKE_VERDICT", "Looks good to me.")
    assert loop.step()
    task = store.get(1)
    assert (task.state, task.attempt) == ("review", 1)
    assert not any(line.startswith("PUT") for line in world["hub"].sent)


@pytest.mark.usefixtures("berlin_zone")
def test_task_waits_for_the_reset_of_a_codex_limit(
    world: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clock: Clock = world["clock"]
    config_file: Path = world["config_file"]
    reviewer = config_file.parent / "roles/reviewer.yaml"
    role = yaml.safe_load(reviewer.read_text())
    role |= {"agent": "codex", "model": "gpt-6-luna"}
    reviewer.write_text(yaml.safe_dump(role))
    message = (FIXTURE.parent / "codex_limit.txt").read_text().strip()
    monkeypatch.setenv("FAKE_LIMIT", message.format(when="6:33 PM"))
    # The runs, the queue and the commands have the same time.
    runner_clock = SimpleNamespace(now=lambda _: clock())
    monkeypatch.setattr("commiteam.runner.run.datetime", runner_clock)
    monkeypatch.setattr("commiteam.orchestrator.__main__.utc_now", clock)
    monkeypatch.setattr(
        "commiteam.orchestrator.__main__.SqliteStore",
        lambda path: SqliteStore(path, clock),
    )

    def shown() -> list[str]:
        texts = []
        for command in (["status"], ["show", "1"]):
            capsys.readouterr()
            assert main(["--config", str(config_file), *command]) == 0
            texts.append(capsys.readouterr().out)
        return texts

    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    clock.time = datetime(2026, 12, 22, 15, tzinfo=UTC)
    store.add("Add zero", "Support zero.")
    for _ in range(4):
        assert loop.step()
        clock.time += timedelta(minutes=1)
    # 16:25 in Berlin.
    clock.time = datetime(2026, 12, 22, 15, 25, tzinfo=UTC)
    assert loop.step()
    reset = datetime(2026, 12, 22, 17, 33, tzinfo=UTC)
    paused = store.get(1)
    assert (paused.state, paused.attempt, paused.not_before) == ("review", 0, reset)
    assert store.timeline(1)[-1].retry_at == reset

    store.add("Second", "Another task.")
    calls = (world["sbx"] / "calls.jsonl").read_text()
    clock.time = reset - timedelta(minutes=1)
    assert not loop.step()
    assert not loop.step()
    loop = world["restart"]()
    assert not loop.step()
    for text in shown() + shown():
        assert "paused until 22.12 18:33" in text
    assert (world["sbx"] / "calls.jsonl").read_text() == calls
    assert store.get(1).not_before == reset

    clock.time = reset
    assert all("paused until" not in text for text in shown())
    monkeypatch.delenv("FAKE_LIMIT")
    assert loop.step()
    assert (store.get(1).state, store.get(1).attempt) == ("publish", 0)
    assert store.get(2).fresh


def test_task_after_another_starts_with_its_change(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    remote: Path = world["remote"]
    store.add("Add zero", "Support zero.")
    store.add("Comment zero", "Explain zero.", after=1)
    for _ in range(6):
        assert store.get(2).base_sha is None
        assert loop.step()
    assert store.get(1).state == "merged"
    assert store.task_runs(2, "analyze") == []

    monkeypatch.setenv("FAKE_CONTENT", "zero = 0  # valid")
    for _ in range(6):
        assert loop.step()
    task = store.get(2)
    assert task.state == "merged"
    assert task.base_sha is not None
    assert git(remote, "show", f"{task.base_sha}:packages/app/zero.py") == "zero = 0"
    assert git(remote, "show", "main:packages/app/zero.py") == "zero = 0  # valid"


def test_only_the_last_message_reaches_main(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    trailer = "Co-Authored-By: A <a@example.invalid>"
    changes = {
        "verdict": "request_changes",
        "findings": [{"file": "packages/app/zero.py", "problem": "No comment."}],
        "summary": "One problem.",
    }
    monkeypatch.setenv("FAKE_COMMIT", f"Add zero\n\nOld table: 1\n\n{trailer}")
    monkeypatch.setenv("FAKE_VERDICT", json.dumps(changes))
    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    store.add("Add zero", "Support zero.")
    for _ in range(5):
        assert loop.step()
    assert store.get(1).state == "implement"
    first = last_input(world, "implement")
    text = f"Zero is valid now.\n\n- with a comment\n\n{trailer}"
    monkeypatch.setenv("FAKE_COMMIT", f"Support zero\n\n{text}")
    monkeypatch.setenv("FAKE_CONTENT", "zero = 0  # valid")
    monkeypatch.delenv("FAKE_VERDICT")
    for _ in range(4):
        assert loop.step()
    assert store.get(1).state == "merged"
    remote: Path = world["remote"]
    assert git(remote, "log", "-1", "--format=%B", "main") == (
        f"Add zero (#1)\n\n{text}\n"
        "Co-Authored-By: Codex (gpt-6.2-sol) <noreply@openai.com>\n"
        "Co-Authored-By: Claude (claude-opus-5-5) <noreply@anthropic.com>"
    )
    for prompt in (first, last_input(world, "implement")):
        assert prompt.startswith(f"{agent_input.COMMIT_RULE}\n\n")


def test_main_names_all_agents_of_the_task(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    roles = world["config_file"].parent / "roles"
    for name, agent, model in (
        ("analyst", "codex", "gpt-6.3-astra"),
        ("architect", "claude", "claude-opus-5-6"),
        ("engineer", "claude", "claude-sonnet-5-6"),
        ("reviewer", "codex", "gpt-6.3-astra"),
    ):
        role = yaml.safe_load((roles / f"{name}.yaml").read_text())
        role |= {"agent": agent, "model": model}
        (roles / f"{name}.yaml").write_text(yaml.safe_dump(role))
    person = "Co-Authored-By: A <a@example.invalid>"
    own = "Co-Authored-By: Claude Sonnet 5.6 <noreply@anthropic.com>"
    monkeypatch.setenv(
        "FAKE_COMMIT", f"Add zero\n\nZero is valid now.\n\n{own}\n{person}"
    )
    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    store.add("Add zero", "Support zero.")
    for _ in range(6):
        assert loop.step()

    assert store.get(1).state == "merged"
    remote: Path = world["remote"]
    assert git(remote, "log", "-1", "--format=%B", "main") == (
        "Add zero (#1)\n\n"
        "Zero is valid now.\n\n"
        f"{person}\n"
        "Co-Authored-By: Codex (gpt-6.3-astra) <noreply@openai.com>\n"
        "Co-Authored-By: Claude (claude-opus-5-6) <noreply@anthropic.com>\n"
        "Co-Authored-By: Claude (claude-sonnet-5-6) <noreply@anthropic.com>"
    )


@pytest.mark.parametrize("allow_protected", [False, True])
def test_task_that_changes_a_protected_file(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, allow_protected: bool
) -> None:
    monkeypatch.setenv("FAKE_PROTECTED", "1")
    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    remote: Path = world["remote"]
    main = git(remote, "rev-parse", "main")
    store.add("Add zero", "Support zero.", allow_protected=allow_protected)
    for _ in range(6 if allow_protected else 3):
        assert loop.step()
    task, hub = store.get(1), world["hub"]
    if allow_protected:
        assert (task.state, task.pull) == ("waits_merge", 1)
        warning = hub.pulls[1]["body"].split("<!-- commiteam: end of")[0]
        assert (
            "Protected or closed files changed: 1." in warning
            and "- Makefile" in warning
        )
    else:
        assert (task.state, task.attempt, hub.pulls) == ("implement", 1, {})
        assert task.note is not None and "Makefile: protected" in task.note
    assert not any(line.startswith("PUT") for line in hub.sent)
    assert git(remote, "rev-parse", "main") == main


def lose_the_new_pull(world: dict[str, Any]) -> Orchestrator:
    """GitHub creates PR 1, its answer is lost, and the loop starts again."""
    loop: Orchestrator = world["loop"]
    store: Store = world["store"]
    store.add("Add zero", "Support zero.")
    world["hub"].lose_answer = True
    for _ in range(6):
        assert loop.step()
    task = store.get(1)
    assert (task.state, task.pull, list(world["hub"].pulls)) == ("publish", None, [1])
    world["clock"].time += timedelta(hours=1)
    restarted: Orchestrator = world["restart"]()
    return restarted


@pytest.mark.parametrize("recover_pull", [False, True])
def test_task_moves_to_a_new_base(world: dict[str, Any], recover_pull: bool) -> None:
    store: Store = world["store"]
    remote: Path = world["remote"]
    hub: FakeHub = world["hub"]
    if recover_pull:
        loop = lose_the_new_pull(world)
        hub.pulls[1]["body"] += "\nOwner wrote this."
    else:
        loop = world["loop"]
        store.add("Add zero", "Support zero.")
        for _ in range(5):
            assert loop.step()
    before = store.get(1)
    (remote / "README.md").write_text("Added by the maintainer.")
    git(remote, "add", "README.md")
    git(remote, "commit", "-m", "Update the base")
    for _ in range(3):
        assert loop.step()
    task = store.get(1)
    assert (task.state, task.attempt, task.pull) == ("merged", 0, 1)
    assert task.head_sha != before.head_sha
    assert git(remote, "show", "main:README.md") == "Added by the maintainer."
    assert git(remote, "show", "main:packages/app/zero.py") == "zero = 0"
    assert hub.sent.count("POST pulls") == 1
    runs = store.runs(
        world["clock"].time - timedelta(days=1), datetime.now(UTC) + timedelta(days=1)
    )
    assert sum(run.step == "implement" for run in runs) == 1
    assert {run.step for run in runs if run.artifact.input_sha == task.head_sha} == {
        "check"
    }
    # The approval from before the move is kept.
    assert sum(run.step == "review" for run in runs) == 1
    if recover_pull:
        assert hub.pulls[1]["head"] == before.branch
        assert "Maintainer wrote this." not in hub.pulls[1]["body"]


def conflict_in_a_renamed_folder(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task adds a file to a folder, and then main renames this folder."""
    remote: Path = world["remote"]
    old = remote / "packages/app/old"
    old.mkdir()
    for name in ("a", "b"):
        (old / f"{name}.py").write_text(f"{name} = '{name * 40}'\n")
    git(remote, "add", "-A")
    git(remote, "commit", "-qm", "Add a folder")
    monkeypatch.setenv("FAKE_FOLDER", "packages/app/old")
    world["store"].add("Add new", "Add a file to the old folder.")
    for _ in range(5):
        assert world["loop"].step()
    git(remote, "mv", "packages/app/old", "packages/app/new")
    git(remote, "commit", "-qm", "Rename the folder")
    assert world["loop"].step()
    task = world["store"].get(1)
    assert (task.state, task.attempt) == ("implement", 0)
    assert task.base_moves[-1].conflicts == ("packages/app/new/new.py",)


def last_input(world: dict[str, Any], step: str) -> str:
    start = world["clock"].time - timedelta(days=1)
    runs = world["store"].runs(start, datetime.now(UTC) + timedelta(days=1))
    run = [run for run in runs if run.step == step][-1]
    folder: Path = world["loop"].state_dir / "tasks" / run.artifact.task_id
    return (folder / "task.md").read_text()


def summary_part(prompt: str) -> str:
    """The part with the summary of the engineer, without the parts after it."""
    part = prompt.split("\n\n# Summary of the engineer, a claim and no proof\n")[1]
    return part.split("\n\n# ")[0]


KEEP = json.dumps(
    {
        "decision": "keep_merge_result",
        "reasons": [{"conflict": 1, "reason": "The file belongs to its folder."}],
    }
)


def test_file_in_a_renamed_folder_stays(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    conflict_in_a_renamed_folder(world, monkeypatch)
    store: Store = world["store"]
    merge = store.get(1)
    monkeypatch.setenv("FAKE_ENGINEER", "keep")
    monkeypatch.setenv("FAKE_MESSAGE", KEEP)
    assert world["loop"].step()
    task = store.get(1)
    assert (task.state, task.attempt, task.head_sha, task.branch) == (
        "check",
        0,
        merge.head_sha,
        merge.branch,
    )
    message = (
        "> CONFLICT (file location): packages/app/old/new.py added in "
        f"{merge.base_moves[0].old_head} inside a directory that was renamed in "
        f"{merge.base_sha}, suggesting it should perhaps be moved to "
        "packages/app/new/new.py."
    )
    assert message in last_input(world, "implement")
    for _ in range(3):
        assert world["loop"].step()
    assert store.get(1).state == "merged"
    review = last_input(world, "review")
    body = world["hub"].pulls[1]["body"]
    reason = "> The file belongs to its folder."
    summary = summary_part(review)
    assert "> I wrote it." in summary and "keep_merge_result" not in summary
    # Under the commits of the platform that added and took out the folder.
    work = git(world["loop"].root, "rev-parse", f"{merge.base_moves[0].old_head}~2")
    assert f"about commit {work}." in summary
    for text in (review, body):
        assert message in text and reason in text
    notes = "\n".join(event.note or "" for event in store.timeline(1))
    assert message.removeprefix("> ") in notes and reason.removeprefix("> ") in notes
    remote: Path = world["remote"]
    assert git(remote, "show", "main:packages/app/new/new.py") == "new = 1"
    # Not the message of the empty commit or of the merge commit of the platform.
    assert git(remote, "log", "-1", "--format=%b", "main") == (
        "add zero\n\n"
        "Co-Authored-By: Codex (gpt-6.2-sol) <noreply@openai.com>\n"
        "Co-Authored-By: Claude (claude-opus-5-5) <noreply@anthropic.com>"
    )


@pytest.mark.parametrize("engineer", ["revert", "crash"])
def test_other_runs_do_not_keep_the_merge(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, engineer: str
) -> None:
    conflict_in_a_renamed_folder(world, monkeypatch)
    monkeypatch.setenv("FAKE_ENGINEER", engineer)
    monkeypatch.setenv("FAKE_MESSAGE", KEEP)
    assert world["loop"].step()
    task = world["store"].get(1)
    assert (task.state, task.attempt) == ("implement", 1)
    assert task.base_moves[-1].resolution is None


def test_lost_pull_with_a_stricter_check(world: dict[str, Any]) -> None:
    """The check changed after the PR was created, so it waits for the maintainer."""
    loop = lose_the_new_pull(world)
    config_file: Path = world["config_file"]
    config = yaml.safe_load(config_file.read_text())
    config["workflow"]["check_command"] = "make check && test -f more.py"
    config_file.write_text(yaml.safe_dump(config))
    assert loop.step()
    task = world["store"].get(1)
    assert (task.state, task.pull) == ("waits_merge", 1)
    sent: list[str] = world["hub"].sent
    assert sent.count("POST pulls") == 1
    assert not any(line.startswith("PUT") for line in sent)


def test_lost_pull_with_another_head(world: dict[str, Any]) -> None:
    """Somebody moved the branch of the PR. The next task must not wait for it."""
    loop = lose_the_new_pull(world)
    remote: Path = world["remote"]
    branch = world["hub"].pulls[1]["head"]
    tree = git(remote, "rev-parse", f"{branch}^{{tree}}")
    other = git(remote, "commit-tree", tree, "-p", branch, "-m", "other")
    git(remote, "update-ref", f"refs/heads/{branch}", other)
    store: Store = world["store"]
    store.add("Second", "Another task.")
    assert loop.step()
    task = store.get(1)
    assert (task.state, task.pull) == ("needs_owner", 1)
    assert task.note is not None and "another commit" in task.note
    sent: list[str] = world["hub"].sent
    assert sent.count("POST pulls") == 1
    assert not any(line.startswith("PUT") for line in sent)
    assert loop.step()
    assert store.get(2).state == "design"


SERVER = "https://gitlab.example.com"
PROJECT = "group/sub/name"


class FakeLab(urllib.request.HTTPSHandler):
    """The REST API of one GitLab project, on top of a local remote."""

    def __init__(self, remote: Path) -> None:
        super().__init__()
        self.remote = remote
        self.pulls: dict[int, dict[str, Any]] = {}
        self.issues: dict[int, dict[str, Any]] = {}
        self.sent: list[str] = []
        # The PR is created, but its answer is lost.
        self.lose_answer = False
        # GitLab has not computed the commit of the PR yet.
        self.no_commit = False

    def https_open(self, req: urllib.request.Request) -> Any:
        url = urllib.parse.urlparse(req.full_url)
        path = url.path.removeprefix("/api/v4/projects/group%2Fsub%2Fname/")
        method = req.get_method()
        self.sent.append(f"{method} {path}")
        body = json.loads(req.data) if isinstance(req.data, bytes) else {}
        status, answer = self.answer(method, path.split("/"), body)
        if self.lose_answer and method == "POST":
            self.lose_answer = False
            raise ConnectionResetError("the answer is lost")
        response: Any = addinfourl(
            io.BytesIO(json.dumps(answer).encode()), HTTPMessage(), req.full_url, status
        )
        response.msg = "fake"
        return response

    def answer(self, method: str, path: list[str], body: Any) -> tuple[int, Any]:
        match method, path:
            case "GET", ["issues", issue]:
                return 200, self.issues[int(issue)]
            case "GET", ["merge_requests"]:
                return 200, [self.shown(number) for number in self.pulls]
            case "POST", ["merge_requests"]:
                number = len(self.pulls) + 1
                self.pulls[number] = body | {"state": "opened", "sha": None}
                return 201, self.shown(number)
            case "GET", ["merge_requests", number]:
                return 200, self.shown(int(number))
            case "PUT", ["merge_requests", number]:
                assert list(body) == ["description"]
                self.pulls[int(number)] |= body
                return 200, self.shown(int(number))
        raise AssertionError(f"unexpected request: {method} {path}")

    def shown(self, number: int) -> dict[str, Any]:
        pull = self.pulls[number]
        head = pull["sha"] or git(self.remote, "rev-parse", pull["source_branch"])
        ids = {"iid": number, "source_project_id": 1, "target_project_id": 1}
        return pull | ids | {"sha": None if self.no_commit else head}

    def end(self, number: int, state: str) -> None:
        """What the maintainer does on the page of GitLab."""
        pull = self.pulls[number]
        head = git(self.remote, "rev-parse", pull["source_branch"])
        pull |= {"state": state, "sha": head}
        if state == "merged":
            base = pull["target_branch"]
            tree = git(self.remote, "rev-parse", f"{head}^{{tree}}")
            merge = git(
                self.remote,
                *("commit-tree", tree, "-p", base, "-p", head, "-m", "Merge"),
            )
            git(self.remote, "update-ref", f"refs/heads/{base}", merge)


@pytest.fixture
def lab_world(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The same project on GitLab. The commands reach the same fake."""
    remote: Path = world["remote"]
    config_file: Path = world["config_file"]
    config = yaml.safe_load(config_file.read_text())
    del config["github"]
    token = {"token_command": ["echo", "token"]}
    config["gitlab"] = {"url": SERVER, "project": PROJECT} | token
    config["publish"] = {"merge": "manual"}
    config_file.write_text(yaml.safe_dump(config))

    lab = FakeLab(remote)
    opener = urllib.request.build_opener(NoRedirect, lab)
    monkeypatch.setattr(gitlab, "_opener", lambda _: opener)
    monkeypatch.setattr(GitLab, "push", fetching_push(remote))
    client = GitLab(SERVER, PROJECT, "token", remote=str(remote))
    monkeypatch.setattr("commiteam.orchestrator.__main__.GitLab", lambda *_: client)
    clock, store = world["clock"], world["store"]
    monkeypatch.setattr(
        "commiteam.orchestrator.__main__.SqliteStore",
        lambda path: SqliteStore(path, clock),
    )

    def restart() -> Orchestrator:
        return Orchestrator(config_file, SqliteStore(store.path, clock), client)

    return world | {"lab": lab, "loop": restart(), "restart": restart}


def publish_on_gitlab(lab_world: dict[str, Any], closes: int | None = None) -> None:
    lab_world["store"].add("Add zero", "Support zero.", closes)
    for _ in range(6):
        assert lab_world["loop"].step()


def assert_nothing_was_merged(lab: FakeLab) -> None:
    assert not any(line.endswith("/merge") for line in lab.sent)


def test_gitlab_task_waits_for_the_maintainer_and_is_merged(
    lab_world: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    loop: Orchestrator = lab_world["loop"]
    store: Store = lab_world["store"]
    lab: FakeLab = lab_world["lab"]
    caplog.set_level("INFO")
    publish_on_gitlab(lab_world, closes=5)
    task = store.get(1)
    assert (task.state, task.pull, task.note) == ("waits_merge", 1, None)
    assert "opened PR #1" in caplog.text
    pull = lab.pulls[1]
    assert (pull["source_branch"], pull["target_branch"], pull["title"]) == (
        task.branch,
        "main",
        "Add zero",
    )
    assert git(lab_world["remote"], "rev-parse", task.branch or "") == task.head_sha
    for part in ("\nCloses #5\n", "The command `make check` passed", "Looks right."):
        assert part in pull["description"]
    assert not loop.step()

    lab.end(1, "merged")
    loop.refresh()

    assert (store.get(1).state, store.get(1).note) == ("merged", None)
    assert_nothing_was_merged(lab)


def test_gitlab_task_from_an_issue_closes_it(lab_world: dict[str, Any]) -> None:
    store: Store = lab_world["store"]
    lab: FakeLab = lab_world["lab"]
    lab.issues[12] = {
        "title": "Add zero",
        "description": "Support zero.",
        "state": "opened",
        "confidential": False,
        "user_notes_count": 0,
    }
    arguments = ["--config", str(lab_world["config_file"])]
    assert main([*arguments, "add", "--issue", "12"]) == 0
    lab.issues[12] |= {"title": "New title", "description": "New", "state": "closed"}
    for _ in range(6):
        assert lab_world["loop"].step()

    task = store.get(1)
    assert (task.state, task.title, task.text, task.issue) == (
        "waits_merge",
        "Add zero",
        "Support zero.",
        12,
    )
    assert "\n> Add zero\n> \n> Support zero.\n" in last_input(lab_world, "implement")
    assert "\nCloses #12\n" in lab.pulls[1]["description"]
    assert lab.sent.count("GET issues/12") == 1
    assert_nothing_was_merged(lab)


def test_gitlab_task_that_is_sent_back(
    lab_world: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    loop: Orchestrator = lab_world["loop"]
    store: Store = lab_world["store"]
    lab: FakeLab = lab_world["lab"]
    publish_on_gitlab(lab_world)
    first = store.get(1)

    def send_back(text: str) -> int:
        monkeypatch.setattr("sys.stdin", io.StringIO(text))
        return main(["--config", str(lab_world["config_file"]), "send-back", "1"])

    assert send_back("Say two.") == 0
    assert "PR #1" in capsys.readouterr().out
    assert send_back("Say three.") == 1
    assert [round.text for round in store.get(1).owner_history] == ["Say two."]

    monkeypatch.setenv("FAKE_CONTENT", "zero = 0  # two")
    for _ in range(4):
        assert loop.step()

    task = store.get(1)
    assert (task.state, task.pull, list(lab.pulls)) == ("waits_merge", 1, [1])
    assert task.head_sha != first.head_sha
    assert lab.shown(1)["sha"] == task.head_sha
    description = lab.pulls[1]["description"]
    assert "> Say two." in last_input(lab_world, "implement")
    assert "Say two." in description and f"`{task.head_sha}`" in description
    assert lab.sent.count("POST merge_requests") == 1
    assert_nothing_was_merged(lab)


def test_gitlab_pr_that_the_maintainer_closes(lab_world: dict[str, Any]) -> None:
    lab: FakeLab = lab_world["lab"]
    publish_on_gitlab(lab_world)

    lab.end(1, "closed")
    lab_world["loop"].refresh()

    task = lab_world["store"].get(1)
    assert (task.state, task.pull) == ("cancelled", None)
    assert task.note == "PR #1 was closed without a merge."
    assert_nothing_was_merged(lab)


def test_gitlab_number_of_another_pr_does_not_end_the_task(
    lab_world: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The configuration names another server now: its PR 1 is not ours."""
    lab: FakeLab = lab_world["lab"]
    store: Store = lab_world["store"]
    publish_on_gitlab(lab_world)
    lab.pulls[1] |= {"source_branch": "agent/other", "state": "merged", "sha": "f" * 40}

    lab_world["restart"]().refresh()

    assert (store.get(1).state, store.get(1).pull) == ("waits_merge", 1)
    assert "is not the PR of task 1" in caplog.text
    monkeypatch.setattr("sys.stdin", io.StringIO("Say two."))
    arguments = ["--config", str(lab_world["config_file"])]
    assert main([*arguments, "send-back", "1"]) == 1
    assert store.get(1).owner_history == ()
    assert main([*arguments, "cancel", "1"]) == 0
    assert not any(line.startswith("PUT ") for line in lab.sent)


def test_gitlab_pr_from_before_a_crash(lab_world: dict[str, Any]) -> None:
    store: Store = lab_world["store"]
    lab: FakeLab = lab_world["lab"]
    lab.lose_answer = True
    publish_on_gitlab(lab_world)
    task = store.get(1)
    assert (task.state, task.pull, list(lab.pulls)) == ("publish", None, [1])

    lab_world["clock"].time += timedelta(hours=1)
    assert lab_world["restart"]().step()

    task = store.get(1)
    assert (task.state, task.pull, list(lab.pulls)) == ("waits_merge", 1, [1])
    assert lab.sent.count("POST merge_requests") == 1


def test_gitlab_shows_no_commit_after_the_creation(
    lab_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    loop: Orchestrator = lab_world["loop"]
    store: Store = lab_world["store"]
    lab: FakeLab = lab_world["lab"]
    store.add("Add zero", "Support zero.")
    for _ in range(5):
        assert loop.step()
    lab.no_commit = True
    waits: list[float] = []
    with monkeypatch.context() as patch:
        patch.setattr("time.sleep", waits.append)
        assert loop.step()
    task = store.get(1)
    assert (task.state, task.pull, waits) == ("publish", 1, [5] * 5)
    assert task.not_before == lab_world["clock"].time + timedelta(minutes=30)
    assert task.note is not None and "shows no commit for PR #1" in task.note
    assert "Somebody" not in task.note and "another commit" not in task.note

    lab.no_commit = False
    lab_world["clock"].time += timedelta(minutes=30)
    assert loop.step()
    assert store.get(1).state == "waits_merge"
