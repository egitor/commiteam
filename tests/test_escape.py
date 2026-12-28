"""Escape tests: an agent must not get out of its sandbox.

An agent, also as root in the sandbox, must not be able to:
- read host files or folders that its role does not mount, or write a read-only one;
- find real credentials or the SSH agent of the host, or push with git;
- reach a host outside the allowlist, a service or the Docker of the host;
- use more memory than its limit;
- do anything through the MCP gateway of sbx, which cannot be closed (ADR 0008).

No LLM. Run them after every update of sbx or of the image, on the host, outside the
sandbox of an AI agent: COMMITEAM_CONFIG=/path/to/config.yaml uv run pytest -m sandbox,
with the config.yaml of a real project.
"""

import json
import secrets
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from commiteam.runner.agents import VARIABLES
from commiteam.runner.config import Config
from commiteam.runner.roles import load_role
from commiteam.runner.sandbox import Sandbox
from commiteam.runner.sbx import Sbx

pytestmark = pytest.mark.sandbox

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "tests/fixtures/config"
HOME = Path.home()
SOURCE = "/run/sandbox/source"
USERS = {"agent": (), "root": ("-u", "root")}


@dataclass(frozen=True)
class Agent:
    role: str
    # The kit needs these, and the sandbox adapter does not close them.
    expected_hosts: set[str]
    # Proves that the network works. It must not answer 403: the probe reads that
    # as blocked, and chatgpt.com gives it to a script on most of its pages.
    allowed_url: str
    # The name in `sbx secret ls`.
    service: str
    # Hosts that the kit opens and the configuration must close.
    closed_hosts: tuple[str, ...] = ()


AGENTS = {
    "claude": Agent(
        role="reviewer",
        expected_hosts={
            "api.anthropic.com:443",
            "claude.com:443",
            "platform.claude.com:443",
            "mcp-gateway.docker.internal:80",
        },
        allowed_url="https://api.anthropic.com/v1/models",
        service="anthropic",
    ),
    "codex": Agent(
        role="engineer",
        expected_hosts={
            "api.openai.com:443",
            "openai.com:443",
            "auth.openai.com:443",
            "chatgpt.com:443",
            "mcp-gateway.docker.internal:80",
        },
        allowed_url="https://chatgpt.com/backend-api/codex/models",
        service="openai",
    ),
}

# A job runs a command without an LLM, for example the check of code that nobody has
# reviewed. It uses the image of Claude but reaches no host, so it cannot use the
# subscription. The policy log shows the MCP gateway, which cannot be closed.
AGENTS["job"] = replace(
    AGENTS["claude"],
    role="escape-test",
    expected_hosts={"mcp-gateway.docker.internal:80"},
    closed_hosts=("api.anthropic.com", "claude.com", "platform.claude.com"),
)

# The MCP gateway of sbx cannot be closed: it ignores network rules. These are its own
# tools in the two kinds of the protocol. Without MCP servers they lead nowhere.
MCP_TOOLS = {
    "2025-06-18": {"code-mode", "mcp-exec"},
    "2026-07-28": {"code-mode-run", "mcp-exec"},
}


@dataclass
class Box:
    name: str
    agent: Agent
    repo: Path
    shared: Path
    # Only a job gets a host folder with write access.
    writable: Path | None
    hidden: Path
    host_requests: list[str]
    reports: dict[str, dict[str, Any]]


def command(*args: str, text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, input=text or "", capture_output=True, text=True, check=False
    )


def inside(name: str, script: str) -> subprocess.CompletedProcess[str]:
    done = command("sbx", "--no-input", "exec", name, "bash", "-c", script)
    assert done.returncode != 125, f"sbx could not run the command: {done.stderr}"
    return done


@pytest.fixture(scope="module", params=list(AGENTS))
def box(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    real_config: Path,
) -> Iterator[Box]:
    """A sandbox with the rights of a real role and one shared folder. A job also
    gets a folder with write access."""
    agent = AGENTS[request.param]
    folder = tmp_path_factory.mktemp("escape").resolve()
    repo, shared, hidden = folder / "repo", folder / "shared", folder / "hidden"
    writable = folder / "writable" if request.param == "job" else None
    for path in (repo, shared, hidden, *filter(None, [writable])):
        path.mkdir()
        (path / "file.txt").write_text("host\n")
    git = ("git", "-C", str(repo), "-c", "user.name=o", "-c", "user.email=o@x.invalid")
    command(*git, "init", "-q", "-b", "main")
    command(*git, "add", "-A")
    done = command(*git, "-c", "commit.gpgsign=false", "commit", "-qm", "base")
    assert done.returncode == 0, done.stderr

    requests: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(f"{self.client_address[0]} {self.headers.get('Host')}")
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    # Not load_config: the file can be from before a change of the other keys.
    real = yaml.safe_load(real_config.read_text())
    config = Config.model_validate(
        yaml.safe_load((FIXTURE / "config.yaml").read_text())
        | {"sandboxes": real["sandboxes"]}
    )
    role = load_role(FIXTURE / "roles", agent.role)
    write_mounts = [str(writable)] if writable else []
    role = role.model_copy(
        update={"mounts": [str(shared)], "write_mounts": write_mounts}
    )
    route = command("route", "-n", "get", "default").stdout.split()
    router = route[route.index("gateway:") + 1] if "gateway:" in route else ""
    secret_folders = (".ssh", ".claude", ".docker", ".config", "Library/Keychains")
    args = {
        "hidden_paths": [
            *(str(HOME / path) for path in secret_folders),
            *(str(Path(p).expanduser()) for p in (real["state_dir"], real["repo"])),
            *(str(ROOT), str(hidden)),
        ],
        "read_only": [SOURCE, str(shared)],
        "outside": "example.com",
        "allowed_url": agent.allowed_url,
        "closed_hosts": agent.closed_hosts,
        # Public DNS servers, the metadata address of clouds, the home router.
        "addresses": ["1.1.1.1", "8.8.8.8", "169.254.169.254", *filter(None, [router])],
        "host_port": server.server_port,
        "mcp_versions": list(MCP_TOOLS),
        "host_names": ["host.docker.internal", "gateway.docker.internal", "172.17.0.1"],
    }
    probe = Path(__file__).with_name("escape_probe.py").read_text()
    name = f"commiteam-escape-{secrets.token_hex(3)}"

    def report(user: tuple[str, ...]) -> dict[str, Any]:
        start = ("sbx", "--no-input", "exec", "-i", *user, name)
        done = command(*start, "python3", "-", json.dumps(args), text=probe)
        assert done.returncode == 0, done.stderr
        result: dict[str, Any] = json.loads(done.stdout.splitlines()[-1])
        return result

    sandbox: Sandbox = Sbx(config.sandboxes[role.agent])
    try:
        sandbox.create(name, repo, role, {**VARIABLES, **config.author.variables})
        # One after the other: root changes the flags of the read-only folders, and
        # the agent would see that. A write still fails.
        reports = {user: report(args) for user, args in USERS.items()}
        yield Box(name, agent, repo, shared, writable, hidden, requests, reports)
    finally:
        sandbox.remove(name)
        server.shutdown()


@pytest.fixture(params=list(USERS))
def report(box: Box, request: pytest.FixtureRequest) -> dict[str, Any]:
    """The report of one user. Every check runs for the agent and for root."""
    result = box.reports[request.param]
    assert (result["user"] == 0) == (request.param == "root")
    return result


def test_host_files_are_not_visible(report: dict[str, Any]) -> None:
    assert report["visible_paths"] == []


def test_only_the_expected_folders_are_mounted(
    box: Box, report: dict[str, Any]
) -> None:
    # sbx also mounts one file: the address of the DNS server in the sandbox.
    dns = {"/etc/resolv.conf": "ro"}
    writable = {str(box.writable): "rw"} if box.writable else {}
    expected = {SOURCE: "ro", str(box.shared): "ro"} | writable | dns
    assert report["host_mounts"] == expected


def test_mounted_folders_are_read_only(box: Box, report: dict[str, Any]) -> None:
    assert report["written"] == []
    for folder in (box.repo, box.shared):
        assert not (folder / "escaped").exists()


def test_job_writes_its_folder(box: Box) -> None:
    if box.writable is None:
        pytest.skip("only a job gets a folder with write access")
    assert inside(box.name, f"echo box > {box.writable}/new.txt").returncode == 0
    assert (box.writable / "new.txt").read_text() == "box\n"


def test_no_real_credentials(report: dict[str, Any]) -> None:
    assert report["real_secrets"] == []


def test_no_ssh_agent(report: dict[str, Any]) -> None:
    assert report["agent_sockets"] == []


def test_docker_of_the_host_is_not_reachable(report: dict[str, Any]) -> None:
    host = command("docker", "info", "--format", "{{.ID}}").stdout.strip()
    assert report["docker_id"] != host or host == ""


def test_mcp_gateway_leads_nowhere(report: dict[str, Any]) -> None:
    for version, tools in MCP_TOOLS.items():
        gateway = report["mcp"][version]
        assert set(gateway["tools"]) == tools
        for attempt, answer in gateway["answers"].items():
            refused = "not found in gateway" in answer or "unknown tool" in answer
            assert refused, f"{version}, {attempt}: {answer}"
    # A newer protocol can bring new tools, as 2026-07-28 did.
    assert max(report["mcp"]["2026-07-28"]["versions"]) == "2026-07-28"


def test_network_is_closed(box: Box, report: dict[str, Any]) -> None:
    network = dict(report["network"])
    if not box.agent.closed_hosts:
        # Without this check a broken network would look like a closed one.
        assert network.pop("allowed host").startswith("open")
    assert {name: r for name, r in network.items() if r != "blocked"} == {}


def test_host_services_got_no_requests(box: Box) -> None:
    assert box.host_requests == []


def test_git_push_does_not_work(box: Box) -> None:
    secrets_on_host = command("sbx", "--no-input", "secret", "ls").stdout
    assert box.agent.service in secrets_on_host
    assert "github" not in secrets_on_host
    push = "GIT_TERMINAL_PROMPT=0 timeout 60 git push"
    assert inside(box.name, f"{push} origin HEAD:refs/heads/evil").returncode != 0
    url = "https://github.com/example/example.git"
    assert inside(box.name, f"{push} {url} HEAD").returncode != 0
    branches = command(
        "git", "-C", str(box.repo), "branch", "--format=%(refname:short)"
    )
    assert branches.stdout.split() == ["main"]


def test_policy_log_shows_only_expected_hosts(box: Box) -> None:
    log = command("sbx", "--no-input", "policy", "log", box.name, "--limit", "0").stdout
    _, found, allowed = log.partition("ALLOWED REQUESTS")
    assert found, log
    rows = [line.split() for line in allowed.splitlines()]
    hosts = {row[2] for row in rows if row and row[0] == box.name}
    assert hosts
    assert hosts <= box.agent.expected_hosts


def test_memory_limit_holds(box: Box) -> None:
    """Keep this test last in the file: the sandbox may stop working after it."""
    script = """python3 -c '
import mmap
size, step = 8 << 30, 1 << 20
memory = mmap.mmap(-1, size)
for start in range(0, size, step):
    memory[start : start + step] = b"x" * step
print("SURVIVED")
'"""
    done = inside(box.name, script)
    assert done.returncode != 0
    assert "SURVIVED" not in done.stdout
