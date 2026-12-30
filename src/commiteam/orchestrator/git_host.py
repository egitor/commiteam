"""What the platform needs from the git host, and the rules that the adapters share.
github.py and gitlab.py implement it."""

import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from commiteam.runner.process import RunError

# A host can show the commit from before a push for a moment.
READS = 6
READ_WAIT_S = 5


class MissingBranch(RunError):
    """The remote confirmed that a branch is missing."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """An API redirects when a repository or an issue moved. A person must see
    that, and the token must not follow."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def hide(text: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        text = text.replace(secret, "***")
    return text


# "refused": a conflict, or the pull request is closed. "stopped": stop() said so.
Merge = Literal[
    "merged", "refused", "other_head", "other_base", "base_moved", "stopped"
]


@dataclass(frozen=True)
class Pull:
    state: Literal["open", "merged", "closed"]
    head: str
    base: str
    # GitHub computes this in the background. Until then it is None. It stays None
    # for a host that does not merge for the platform.
    mergeable: bool | None
    body: str
    # The branch of this repository that the PR comes from, "" for one from a fork.
    # None: the adapter does not say.
    branch: str | None = None


def read_while(read: Callable[[], Pull], outdated: Callable[[Pull], bool]) -> Pull:
    """Read a pull request again while it is outdated, but not for long. Return the
    last one that was read."""
    for attempt in range(READS):
        if attempt:
            time.sleep(READ_WAIT_S)
        pull = read()
        if not outdated(pull):
            break
    return pull


@dataclass(frozen=True)
class Issue:
    title: str
    # "" if the issue has none. The line ends are "\n".
    text: str
    closed: bool
    # GitHub counts a pull request as an issue too. On GitLab it is always False,
    # because issues and merge requests have separate numbers.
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

    def branch_tip(self, root: Path, branch: str) -> str | None:
        """The last commit of this branch on the host, as git sees it. None: there is
        no branch. A PR can show an older commit for a while."""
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

        stop() is asked right before each request that merges. A host on which only
        the maintainer merges raises RunError.
        """
        ...

    def pull(self, number: int) -> Pull: ...

    def pull_after_open(self, number: int, commit: str) -> Pull:
        """Read a pull request right after its creation. It should show commit."""
        ...

    def pull_after_push(self, number: int, old: str) -> Pull:
        """Read a pull request after a push that moved its branch away from old."""
        ...

    def edit_pull(self, number: int, body: str) -> Pull:
        """Change the description and read back the saved pull request."""
        ...

    def issue(self, number: int) -> Issue:
        """Read an issue, open or closed. GitHub also gives the pull request with
        this number.

        Raise RunError with a message for the maintainer if the host does not give it,
        and for an issue that is confidential, or that may be.
        """
        ...
