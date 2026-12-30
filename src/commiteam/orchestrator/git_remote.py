"""git against one repository on a git host. The rules of a fetch and of a push are the
same for every host."""

import re
from collections.abc import Callable
from pathlib import Path

from commiteam.orchestrator.git_host import MissingBranch, hide
from commiteam.runner.process import RunError, call

# Variables of the maintainer that would beat the settings of git_env() or write the
# token into a trace. git looks only if the first two exist, so an empty value is not
# enough.
_UNSET = (
    "GIT_SSL_NO_VERIFY",
    "GIT_CURL_VERBOSE",
    # git sets it for the commands of `git -c` and of an alias. It wins over all other
    # settings.
    "GIT_CONFIG_PARAMETERS",
    "GIT_TRACE_CURL",
    "GIT_TRACE_REDACT",
    "GIT_TRACE2",
    "GIT_TRACE2_EVENT",
    "GIT_TRACE2_PERF",
    "GIT_TRACE2_CONFIG_PARAMS",
    "GIT_TRACE2_ENV_VARS",
)


def git_env(settings: dict[str, str]) -> dict[str, str]:
    """The environment for git with these settings and none of the maintainer. A token
    goes in a setting: arguments are visible in errors and ps."""
    config = settings | {"credential.helper": "", "core.hooksPath": "/dev/null"}
    env = {
        # The settings of the maintainer can rewrite the URL (url.<x>.insteadOf).
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        # An empty value also turns off SSH_ASKPASS and the helper of an editor.
        "GIT_ASKPASS": "",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": str(len(config)),
    }
    for i, (key, value) in enumerate(config.items()):
        env |= {f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value}
    return env


def _commit_of(ref: str, listed: str) -> str | None:
    """The commit of this ref in the output of ls-remote. git also lists a branch
    whose name only ends like the ref."""
    for line in listed.splitlines():
        commit, _, name = line.partition("\t")
        if name == ref:
            return commit
    return None


class GitRemote:
    """The remote repository as git sees it."""

    def __init__(
        self,
        url: str,
        host_name: str,
        env: Callable[[], dict[str, str]],
        secrets: tuple[str, ...],
    ) -> None:
        self._url = url
        self._host_name = host_name
        # Asked before each git process.
        self._env = env
        self._secrets = secrets

    def fetch(self, root: Path, base: str, ref: str) -> str:
        """Set the local ref to the remote branch base. Return its commit."""
        source = f"refs/heads/{base}"
        try:
            self._git(
                root,
                *("fetch", "--quiet", "--no-tags", "--no-recurse-submodules"),
                *("--no-write-fetch-head", "--no-auto-maintenance"),
                *(self._url, f"+{source}:{ref}"),
            )
        except RunError as error:
            try:
                exists = self.branch_tip(root, base)
            except RunError:
                raise error from None
            if not exists:
                raise MissingBranch(
                    f"the branch {base} does not exist on {self._host_name}"
                ) from error
            raise
        return self._git(root, "rev-parse", "--verify", f"{ref}^{{commit}}")

    def branch_tip(self, root: Path, branch: str) -> str | None:
        """The last commit of this branch on the host. None: there is no branch."""
        ref = f"refs/heads/{branch}"
        return _commit_of(ref, self._git(root, "ls-remote", "--heads", self._url, ref))

    def push(
        self, root: Path, commit: str, branch: str, *, expected: str | None = None
    ) -> None:
        """Push a fast-forward to an agent branch, optionally from an exact head."""
        # A refspec has its own syntax: "+" forces, an empty commit deletes the branch
        # and ":" starts another target.
        if not re.fullmatch(r"agent/[\w./-]+", branch, re.ASCII):
            raise ValueError(f"not an agent branch: {branch!r}")
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
            raise ValueError(f"not a full commit id: {commit!r}")
        ref = f"refs/heads/{branch}"
        lease: tuple[str, ...] = ()
        if expected is not None:
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", expected):
                raise ValueError(f"not a full expected commit id: {expected!r}")
            # An explicit lease guards the old ref, but also allows rewrites.
            self._git(root, "merge-base", "--is-ancestor", expected, commit)
            lease = (f"--force-with-lease={ref}:{expected}",)
        self._git(
            root,
            *("push", "--quiet", "--no-follow-tags", "--recurse-submodules=no"),
            *lease,
            *(self._url, f"{commit}:{ref}"),
        )

    def _git(self, root: Path, *args: str) -> str:
        env = self._env()
        try:
            return call("git", "-C", str(root), *args, env=env, unset=_UNSET).strip()
        except RunError as error:
            # call() hides whole values of env, not the token alone.
            raise RunError(hide(str(error), self._secrets)) from None
