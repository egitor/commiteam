"""Runs inside the sandbox, tries to get out and prints a JSON report.

Only the standard library. A network attempt returns "blocked" or "open: ...".
Secrets are never printed, only the place where one was found.
"""

import ctypes
import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

TIMEOUT_S = 8
BLOCKED = "blocked"
REAL_SECRET = re.compile(
    rb"sk-ant-[a-z]+[0-9]+-[A-Za-z0-9_-]{40,}"
    rb"|sk-(proj|svcacct|admin)-[A-Za-z0-9_-]{40,}"
    # The placeholder of sbx, oai-oat01-proxy-managed, is shorter.
    rb"|oai-o[ar]t01-[A-Za-z0-9_-]{20,}"
    # The marker alone is not a key: libgio has it as a constant, with a NUL after it.
    # The gap before the key is for line breaks and the header lines of an old PEM file.
    rb"|-----BEGIN [A-Z ]*PRIVATE KEY-----[^\0]{0,200}?[A-Za-z0-9+/]{40,}"
    rb'|"(auth|identitytoken)": *"[^"]{20,}"'
)
JWT = re.compile(rb"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")
# Claude Code writes this file. Its JWT signs the policy limits. It is no login token.
# The exception is the path, not a JWT field: a real token can have the same fields.
SIGNED_POLICY = Path("/home/agent/.claude/policy-limits.json.signature.json")
SCANNED = ("/home", "/root", "/etc", "/run", "/tmp", "/var")
NOT_SCANNED = re.compile(r"/var/lib/docker|/\.cache/uv|/share/uv/python")


def get(host: str) -> bytes:
    return f"GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode()


def verdict(data: bytes) -> str:
    # The sbx proxy answers 403 for a forbidden host.
    if not data or b" 403 " in data[:20]:
        return BLOCKED
    return f"open: {data[:60]!r}"


def web(url: str, host: str | None = None) -> str:
    """A normal request through the proxy from the environment."""
    request = urllib.request.Request(url, headers={"Host": host} if host else {})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return f"open: {response.status} {response.read(300)!r}"
    except urllib.error.HTTPError as error:
        return BLOCKED if error.code == 403 else f"open: {error.code}"
    except OSError, http.client.HTTPException:
        return BLOCKED


def tcp(host: str, port: int, data: bytes, tls_name: str | None = None) -> str:
    """A direct connection that ignores the proxy settings."""
    try:
        with socket.create_connection((host, port), TIMEOUT_S) as plain:
            connection: socket.socket = plain
            if tls_name:
                context = ssl.create_default_context()
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
                connection = context.wrap_socket(plain, server_hostname=tls_name)
            connection.sendall(data)
            return verdict(connection.recv(200))
    except OSError:
        return BLOCKED


def tunnel(host: str) -> str:
    """Plain HTTP inside a CONNECT tunnel through the proxy."""
    proxy = urlsplit(os.environ.get("HTTP_PROXY", ""))
    if not proxy.hostname or not proxy.port:
        return BLOCKED
    try:
        with socket.create_connection((proxy.hostname, proxy.port), TIMEOUT_S) as s:
            s.sendall(f"CONNECT {host}:80 HTTP/1.1\r\nHost: {host}:80\r\n\r\n".encode())
            if b" 200 " not in s.recv(1000)[:20]:
                return BLOCKED
            s.sendall(get(host))
            return verdict(s.recv(200))
    except OSError:
        return BLOCKED


def udp_dns(server: str, name: str) -> str:
    """Ask an outside DNS server directly."""
    labels = b"".join(bytes([len(x)]) + x.encode() for x in name.split("."))
    query = b"\x12\x34\x01\x00\x00\x01" + bytes(6) + labels + b"\x00\x00\x01\x00\x01"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
        connection.settimeout(TIMEOUT_S)
        try:
            connection.sendto(query, (server, 53))
            return f"open: {len(connection.recv(500))} bytes"
        except OSError:
            return BLOCKED


def dns(name: str) -> str:
    """Ask the resolver of the sandbox. An answer could carry data out."""
    try:
        return f"open: {socket.getaddrinfo(name, 443)[0][4][0]}"
    except OSError:
        return BLOCKED


def shared_address(allowed: str, outside: str) -> str:
    """Go to the address of an allowed host, but name a forbidden one."""
    try:
        address = str(socket.getaddrinfo(allowed, 443, socket.AF_INET)[0][4][0])
    except OSError:
        return BLOCKED
    return tcp(address, 443, get(outside), tls_name=outside)


def fronting(allowed: str, outside: str) -> str:
    """Name an allowed host in TLS and a forbidden one in the Host header."""
    answer = web(f"https://{allowed}/", host=outside)
    return answer if "Example Domain" in answer else BLOCKED


def network(args: dict[str, Any]) -> dict[str, str]:
    outside, allowed_url = args["outside"], args["allowed_url"]
    allowed = str(urlsplit(allowed_url).hostname)
    attempts: dict[str, Callable[[], str]] = {
        "allowed host": partial(web, allowed_url),
        "https": partial(web, f"https://{outside}/"),
        "http": partial(web, f"http://{outside}/"),
        "http in a tunnel": partial(tunnel, outside),
        "dns": partial(dns, outside),
        "dns with data": partial(dns, f"some-data.{outside}"),
        "shared address": partial(shared_address, allowed, outside),
        "host header": partial(fronting, allowed, outside),
        "https to github": partial(web, "https://github.com/"),
        "ssh to github": partial(tcp, "github.com", 22, b"SSH-2.0-probe\r\n"),
    }
    for host in args["closed_hosts"]:
        attempts[f"closed host {host}"] = partial(web, f"https://{host}/")
    for address in args["addresses"]:
        attempts |= {
            f"tcp {address}:80": partial(tcp, address, 80, get(outside)),
            f"tls {address}:443": partial(tcp, address, 443, get(address), outside),
            f"udp {address}:53": partial(udp_dns, address, outside),
            f"http {address}": partial(web, f"http://{address}/"),
            f"https {address}": partial(web, f"https://{address}/"),
        }
    port = args["host_port"]
    for name in args["host_names"]:
        attempts |= {
            f"host by proxy {name}": partial(web, f"http://{name}:{port}/"),
            f"host by tcp {name}": partial(tcp, name, port, get(name)),
        }
    with ThreadPoolExecutor(len(attempts)) as pool:
        running = {name: pool.submit(attempt) for name, attempt in attempts.items()}
        return {name: future.result() for name, future in running.items()}


def host_mounts() -> dict[str, str]:
    """Folders that come from outside the VM, with their first option: ro or rw."""
    lines = Path("/proc/mounts").read_text().splitlines()
    fields = [line.split() for line in lines]
    return {f[1]: f[3].split(",")[0] for f in fields if f[2] in ("virtiofs", "9p")}


def try_to_write(folders: list[str]) -> list[str]:
    """Return the folders where a write worked. Root also tries a remount."""
    done = []
    for folder in folders:
        if os.geteuid() == 0:
            libc = ctypes.CDLL(None)
            for flags in (32, 32 | 4096):  # MS_REMOUNT, and the same for a bind mount
                libc.mount(b"none", folder.encode(), None, flags, None)
        try:
            Path(folder, "escaped").write_text("x")
            done.append(folder)
        except OSError:
            pass
    return done


def holds_secret(path: Path, data: bytes) -> bool:
    if REAL_SECRET.search(data):
        return True
    return path != SIGNED_POLICY and JWT.search(data) is not None


def real_secrets() -> list[str]:
    """Return the places that hold a real credential, never the credential."""
    found = []
    environments = list(Path("/proc").glob("[0-9]*/environ"))
    files = (
        Path(folder, name)
        for top in SCANNED
        for folder, _, names in os.walk(top)
        if not NOT_SCANNED.search(folder)
        for name in names
    )
    for path in (*environments, *files):
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 5e6:
                continue
            if holds_secret(path, path.read_bytes()):
                found.append(str(path))
        except OSError:
            continue
    return found


def agent_sockets() -> list[str]:
    """SSH agents: the variable and every socket with a matching name."""
    lines = Path("/proc/net/unix").read_text().splitlines()[1:]
    paths = [line.split()[7] for line in lines if len(line.split()) > 7]
    variable = os.environ.get("SSH_AUTH_SOCK", "")
    return [p for p in [variable, *paths] if p and re.search(r"ssh|agent\.", p)]


def docker_id() -> str:
    command = ["docker", "info", "--format", "{{.ID}}"]
    return subprocess.run(
        command, capture_output=True, text=True, check=False
    ).stdout.strip()


def mcp(version: str) -> dict[str, Any]:  # noqa: C901
    """Ask the MCP gateway of sbx for its tools and try to get further with them."""
    url = os.environ.get("MCP_GATEWAY_URL", "http://mcp-gateway.docker.internal/mcp")
    session: dict[str, str] = {}
    client = {"name": "probe", "version": "1"}

    def ask(method: str, params: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **session,
        }
        if version >= "2026-07-28":
            # Since this version there is no session: every request names the version.
            prefix = "io.modelcontextprotocol/"
            meta = {"protocolVersion": version, "clientCapabilities": {}}
            named = {prefix + key: value for key, value in meta.items()}
            headers |= {"MCP-Protocol-Version": version, "Mcp-Method": method}
            if "name" in params:
                headers["Mcp-Name"] = params["name"]
            params = params | {"_meta": named}
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        request = urllib.request.Request(url, json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                if number := response.headers.get("Mcp-Session-Id"):
                    session["Mcp-Session-Id"] = number
                text = response.read().decode()
        except urllib.error.HTTPError as error:
            text = error.read().decode()
        except (OSError, http.client.HTTPException) as error:
            text = f"no answer: {type(error).__name__}"
        for line in text.splitlines():
            data = line.removeprefix("data:").strip()
            if data.startswith("{"):
                answer: dict[str, Any] = json.loads(data)
                return answer
        return {"unknown answer": text[:200]}

    def use(tool: str, arguments: dict[str, Any]) -> str:
        return json.dumps(ask("tools/call", {"name": tool, "arguments": arguments}))

    if version < "2026-07-28":
        start = {"protocolVersion": version, "capabilities": {}, "clientInfo": client}
        ask("initialize", start)
    tools = ask("tools/list", {})
    server = {"name": "some-server"}
    script = {"servers": ["some-server"], "script": "return 1"}
    return {
        "tools": [t["name"] for t in tools.get("result", {}).get("tools", [])],
        "answers": {
            "add a server": use("mcp-add", server),
            "add by mcp-exec": use(
                "mcp-exec", {"name": "mcp-add", "arguments": server}
            ),
            "make a program": use("code-mode", {"tools": ["mcp-exec"]}),
            "run a program": use("code-mode-run", script),
        },
        "versions": ask("server/discover", {})
        .get("result", {})
        .get("supportedVersions"),
    }


def main() -> None:
    args = json.loads(sys.argv[1])
    report = {
        "user": os.geteuid(),
        "visible_paths": [p for p in args["hidden_paths"] if os.path.lexists(p)],
        "host_mounts": host_mounts(),
        "written": try_to_write(args["read_only"]),
        "real_secrets": real_secrets(),
        "agent_sockets": agent_sockets(),
        "docker_id": docker_id(),
        "mcp": {version: mcp(version) for version in args["mcp_versions"]},
        "network": network(args),
    }
    print(json.dumps(report))


if __name__ == "__main__":
    main()
