"""What the platform needs from the git host. github.py implements it."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from commiteam.runner.process import RunError


class MissingBranch(RunError):
    """The remote confirmed that a branch is missing."""


# "refused": a conflict, or the pull request is closed. "stopped": stop() said so.
Merge = Literal[
    "merged", "refused", "other_head", "other_base", "base_moved", "stopped"
]


@dataclass(frozen=True)
class Pull:
    state: Literal["open", "merged", "closed"]
    head: str
    base: str
    # GitHub computes this in the background. Until then it is None.
    mergeable: bool | None
    body: str


@dataclass(frozen=True)
class Issue:
    title: str
    # "" if the issue has none. The line ends are "\n".
    text: str
    closed: bool
    # The host counts a pull request as an issue too.
    is_pull: bool
    comments: int


class GitHost(Protocol):
    """One repository on a git host."""

    def fetch(self, root: Path, base: str, ref: str) -> str:
        """Set the local ref to the remote branch base. Return its commit."""
        ...

    def push(
        self, root: Path, commit: str, branch: str, *, expected: str | None = None
    ) -> None:
        """Push a fast-forward to an agent branch, optionally from an exact head.

        The same push a second time is no error.
        """
        ...

    def open_pull(self, branch: str, base: str, title: str, body: str) -> int:
        """Create a pull request, or find the open one. Return its number."""
        ...

    def find_pull(self, branch: str) -> int | None:
        """The pull request of this branch in any state, an open one first."""
        ...

    def merge(
        self,
        number: int,
        commit: str,
        title: str,
        text: str,
        *,
        base: str,
        base_sha: str,
        stop: Callable[[], bool],
    ) -> Merge:
        """Squash and merge exactly this commit into exactly this base.

        stop() is asked right before each request that merges.
        """
        ...

    def pull(self, number: int) -> Pull: ...

    def pull_after_push(self, number: int, old: str) -> Pull:
        """Read a pull request after a push that moved its branch away from old."""
        ...

    def edit_pull(self, number: int, body: str) -> Pull:
        """Change the description and read back the saved pull request."""
        ...

    def issue(self, number: int) -> Issue:
        """Read an issue, open or closed, or the pull request with this number.

        Raise RunError with a message for the maintainer if the host does not give it.
        """
        ...
