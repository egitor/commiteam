"""What the runner needs from a sandbox. One interface, one adapter per sandbox."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from commiteam.runner.agents import Outcome
from commiteam.runner.roles import Role


@dataclass(frozen=True)
class ExecFailed:
    """The sandbox system failed while it ran a command. The command can have ended
    before that, so only its output tells."""

    error: str
    code: int


class Sandbox(Protocol):
    """Isolated places for agents. Each one has a name and a clone of a repository."""

    def create(
        self, name: str, repo: Path, role: Role, variables: Mapping[str, str]
    ) -> None:
        """Create it with the rights of the role. After a RunError it can exist, so
        remove it."""

    def run(
        self,
        name: str,
        command: list[str],
        *,
        stdin: str,
        minutes: int,
        log_file: Path,
    ) -> int | Outcome | ExecFailed:
        """Run a command to its end, with its output in log_file. Return its exit
        code, a timeout if it did not come to its own end, or ExecFailed if the
        sandbox system failed: the command may already have ended then."""

    def call(self, name: str, *command: str) -> str:
        """Run a short command without stdin. Return stdout. A failure is a
        RunError."""

    def peak_memory_mb(self, name: str) -> int | None:
        """The most memory that the sandbox used, or None if it cannot be read."""

    def cpu_time_us(self, name: str) -> int | None:
        """The CPU time that the whole sandbox used so far, in microseconds, or None
        if it cannot be read."""

    def cpu_wait_us(self, name: str) -> int | None:
        """The time so far in which at least one process of the sandbox waited for a
        CPU, in microseconds, or None if it cannot be read."""

    def branch_source(self, name: str) -> str:
        """From where git fetches the branch, for a fetch in the `repo` of create().
        It works only while the sandbox runs."""

    def remove(self, *names: str) -> list[str]:
        """Remove those of these sandboxes that exist. Return their names."""
