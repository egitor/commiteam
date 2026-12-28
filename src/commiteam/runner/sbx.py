"""Adapter for Docker Sandboxes. The only module that knows the sbx commands."""

import logging
import re
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from commiteam.runner.agents import Outcome
from commiteam.runner.process import RunError, call
from commiteam.runner.roles import Role
from commiteam.runner.sandbox import ExecFailed

log = logging.getLogger(__name__)

# Counters of the whole sandbox, not only of the agent.
PEAK_FILE = "/sys/fs/cgroup/docker/memory.peak"
CPU_STAT_FILE = "/sys/fs/cgroup/docker/cpu.stat"
CPU_PRESSURE_FILE = "/sys/fs/cgroup/docker/cpu.pressure"
# An agent is root in its sandbox and can change a counter. The limit of the digits
# keeps such a value small enough for the statistics, and a longer number is no match.
NUMBER = "([0-9]{1,18})"
# `timeout` inside the sandbox returns these: stopped in time, or killed after that.
# Before the time is over they mean something else, for example a lack of memory.
TIMEOUT_CODES = {124, 137}
KILL_AFTER_S = 30
# `sbx exec` returns this when it failed itself: it could not start the command, or it
# failed after the command ended, for example because the Mac slept.
EXEC_ERROR_CODE = 125


class SandboxConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    # The agent image of the vendor, pinned by digest.
    kit: Annotated[str, Field(pattern=r"@sha256:[0-9a-f]{64}$")]
    # Our image on top of it, with the tools that the repository needs.
    image: Annotated[str, Field(pattern=r"\S")]
    # Hosts that the kit opens by itself and that an agent does not need.
    deny_network: list[str]


def _sbx(*args: str) -> str:
    return call("sbx", "--no-input", *args)


class Sbx:
    """Docker Sandboxes, behind the interface commiteam.runner.sandbox.Sandbox."""

    def __init__(self, settings: SandboxConfig) -> None:
        self._settings = settings

    def create(
        self, name: str, repo: Path, role: Role, variables: Mapping[str, str]
    ) -> None:
        deny = self._settings.deny_network
        _sbx(
            *("create", "--clone", "--name", name, "--no-progress"),
            *("--memory", role.limits.memory, "--cpus", str(role.limits.cpus)),
            *("--skills", "off", "--static-mcp", "none"),
            *(arg for host in deny for arg in ("--deny-network", host)),
            *(arg for k, v in variables.items() for arg in ("--env", f"{k}={v}")),
            *("--pull", "never", "--template", self._settings.image),
            *(self._settings.kit, str(repo)),
            *(f"{folder}:ro" for folder in role.mounts),
            *role.write_mounts,
        )
        if role.network.allow:
            hosts = ",".join(role.network.allow)
            _sbx("policy", "allow", "network", "--sandbox", name, hosts)
        log.info(
            "sandbox %s created: memory %s, %d CPUs",
            *(name, role.limits.memory, role.limits.cpus),
        )

    def run(
        self,
        name: str,
        command: list[str],
        *,
        stdin: str,
        minutes: int,
        log_file: Path,
    ) -> int | Outcome | ExecFailed:
        limit = ["timeout", "-k", str(KILL_AFTER_S), f"{minutes}m"]
        clock = time.monotonic()
        with log_file.open("wb") as out:
            try:
                # The task goes to stdin: a task that starts with "-" is not an option.
                code = subprocess.run(
                    ["sbx", "--no-input", "exec", "-i", name, *limit, *command],
                    input=stdin.encode(),
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    # Only for a sandbox that hangs. Normally the inner limit comes
                    # first.
                    timeout=minutes * 60 + KILL_AFTER_S + 60,
                    check=False,
                ).returncode
            except subprocess.TimeoutExpired:
                return Outcome(
                    "timeout", f"the sandbox did not answer after {minutes} min"
                )
            except OSError as error:
                raise RunError(f"cannot start sbx: {error}") from error

        time_is_over = time.monotonic() - clock >= minutes * 60
        if code in TIMEOUT_CODES and time_is_over:
            return Outcome("timeout", f"stopped after {minutes} min")
        if code == EXEC_ERROR_CODE:
            return ExecFailed("sbx exec failed", code)
        return code

    def call(self, name: str, *command: str) -> str:
        return _sbx("exec", name, *command)

    def peak_memory_mb(self, name: str) -> int | None:
        peak = self._counter(name, PEAK_FILE, rf"\A\s*{NUMBER}\s*\Z")
        return None if peak is None else peak // (1024 * 1024)

    def cpu_time_us(self, name: str) -> int | None:
        return self._counter(name, CPU_STAT_FILE, rf"^usage_usec {NUMBER}$")

    def cpu_wait_us(self, name: str) -> int | None:
        # The line "full" counts only the time in which all processes waited.
        return self._counter(name, CPU_PRESSURE_FILE, rf"^some .*\btotal={NUMBER}$")

    def _counter(self, name: str, file: str, pattern: str) -> int | None:
        """The number that the pattern finds in the file, or None. Each file is read
        alone, so that one missing file does not lose the other numbers."""
        try:
            text = self.call(name, "cat", file)
        except RunError:
            return None
        found = re.search(pattern, text, re.MULTILINE)
        return int(found[1]) if found else None

    def branch_source(self, name: str) -> str:
        # `sbx create --clone` adds this remote to the repository.
        return f"sandbox-{name}"

    def remove(self, *names: str) -> list[str]:
        removed = []
        for name in _sbx("ls", "-q").split():
            if name in names:
                _sbx("rm", "--force", name)
                removed.append(name)
        return removed
