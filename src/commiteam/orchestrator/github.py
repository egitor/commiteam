"""Move a branch to GitHub and merge it. Only this code uses the GitHub token."""

import base64
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from commiteam.orchestrator.git_host import Issue, Merge, MissingBranch, Pull
from commiteam.runner.process import RunError, call

API = "https://api.github.com"
TIMEOUT_S = 30
MERGE_TRIES = 6
MERGE_WAIT_S = 5


class ApiError(RunError):
    """GitHub answered with an error status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The API redirects when a repository or an issue moved. A person must see
    that."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def pull_result(pull: Pull, commit: str, base: str) -> Merge | None:
    """The result of a merge that the pull request alone gives. None: go on."""
    if pull.head != commit:
        return "other_head"
    if pull.base != base:
        return "other_base"
    if pull.state != "open":
        return "merged" if pull.state == "merged" else "refused"
    return None


def base_result(mergeable: bool, tip: str | None, base_sha: str) -> Merge | None:
    """The result of a merge that the tip of the base gives. None: go on."""
    # A moved base comes first: a conflict can then come from its new commits.
    if tip != base_sha:
        return "base_moved"
    if not mergeable:
        return "refused"
    return None


class GitHub:
    """One repository on GitHub."""

    def __init__(self, repo: str, token: str, *, remote: str | None = None) -> None:
        self._repo = repo
        self._token = token
        self._remote = remote or f"https://github.com/{repo}.git"

    def fetch(self, root: Path, base: str, ref: str) -> str:
        """Set the local ref to the remote branch base. Return its commit."""
        source = f"refs/heads/{base}"
        try:
            self._git(
                root,
                *("fetch", "--quiet", "--no-tags", "--no-recurse-submodules"),
                *("--no-write-fetch-head", "--no-auto-maintenance"),
                *(self._remote, f"+{source}:{ref}"),
            )
        except RunError as error:
            try:
                exists = self._git(root, "ls-remote", "--heads", self._remote, source)
            except RunError:
                raise error from None
            if not exists:
                raise MissingBranch(
                    f"the branch {base} does not exist on GitHub"
                ) from error
            raise
        return self._git(root, "rev-parse", "--verify", f"{ref}^{{commit}}")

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
            *(self._remote, f"{commit}:{ref}"),
        )

    def open_pull(self, branch: str, base: str, title: str, body: str) -> int:
        """Create a pull request, or find the open one. Return its number."""
        new = {"title": title, "head": branch, "base": base, "body": body}
        try:
            return int(self._api("POST", "pulls", new)["number"])
        except ApiError as error:
            if error.status != 422:
                raise
            # 422 also means "it exists": a crash came before the number was saved.
            # Its base can be another one now, merge() will see that.
            found = self._pulls(branch, "open")
            if not found:
                raise
            return int(found[0]["number"])

    def find_pull(self, branch: str) -> int | None:
        """The pull request of this branch in any state, an open one first."""
        found = self._pulls(branch, "all")
        found.sort(key=lambda pull: pull["state"] != "open")
        return int(found[0]["number"]) if found else None

    def _pulls(self, branch: str, state: str) -> list[Any]:
        head = f"{self._repo.split('/')[0]}:{branch}"
        query = urllib.parse.urlencode({"head": head, "state": state})
        found: list[Any] = self._api("GET", f"pulls?{query}")
        return found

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
        body = {
            "sha": commit,
            "merge_method": "squash",
            "commit_title": title,
            # Without it, GitHub joins the messages of all commits.
            "commit_message": text,
        }
        reason = ""
        for attempt in range(MERGE_TRIES):
            if attempt:
                time.sleep(MERGE_WAIT_S)
            pull = self.pull(number)
            if result := pull_result(pull, commit, base):
                return result
            if pull.mergeable is None:
                reason = "GitHub still checks for conflicts"
                continue
            if result := base_result(pull.mergeable, self._tip(base), base_sha):
                return result
            if stop():
                return "stopped"
            try:
                self._api("PUT", f"pulls/{number}/merge", body)
                return "merged"
            except ApiError as error:
                # 409: the head changed. The next GET shows the new state.
                if error.status not in (405, 409):
                    raise
                reason = str(error)
        raise RunError(
            f"pull request {number}: not merged after {MERGE_TRIES} tries: {reason}"
        )

    def _tip(self, branch: str) -> str | None:
        """The last commit of this branch on GitHub. None: there is no branch."""
        # GitHub does not update base.sha of an open pull request, so this reads
        # the branch itself.
        try:
            ref = self._api("GET", f"git/ref/heads/{urllib.parse.quote(branch)}")
        except ApiError as error:
            if error.status == 404:
                return None
            raise
        return str(ref["object"]["sha"])

    def pull(self, number: int) -> Pull:
        return _pull(self._api("GET", f"pulls/{number}"))

    def pull_after_push(self, number: int, old: str) -> Pull:
        """Read a pull request after a push. GitHub can show the old commit for a
        moment, so wait for the new one, but not for long."""
        for attempt in range(MERGE_TRIES):
            if attempt:
                time.sleep(MERGE_WAIT_S)
            pull = self.pull(number)
            # A closed pull request does not follow its branch.
            if pull.head != old or pull.state != "open":
                break
        return pull

    def edit_pull(self, number: int, body: str) -> Pull:
        """Change the description and read back the pull request GitHub saved."""
        return _pull(self._api("PATCH", f"pulls/{number}", {"body": body}))

    def issue(self, number: int) -> Issue:
        try:
            answer = self._api("GET", f"issues/{number}")
        except ApiError as error:
            raise RunError(_issue_problem(number, error.status, str(error))) from error
        return _issue(answer, number)

    def _git(self, root: Path, *args: str) -> str:
        return call("git", "-C", str(root), *args, env=self._git_env()).strip()

    def _git_env(self) -> dict[str, str]:
        """Pass the token in the environment: arguments are visible in errors and ps."""
        login = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
        config = {
            "http.https://github.com/.extraHeader": f"Authorization: Basic {login}",
            "http.followRedirects": "false",
            "credential.helper": "",
            "core.hooksPath": "/dev/null",
        }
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

    def _api(self, method: str, path: str, body: dict[str, str] | None = None) -> Any:
        request = urllib.request.Request(
            f"{API}/repos/{self._repo}/{path}",
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "commiteam",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        # urllib copies normal headers to the target of a redirect.
        request.add_unredirected_header("Authorization", f"Bearer {self._token}")
        what = f"GitHub {method} {path}"
        try:
            with _opener.open(request, timeout=TIMEOUT_S) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            message = f"{what}: status {error.code}: {_error_text(error)}"
            raise ApiError(error.code, message) from error
        except (OSError, http.client.HTTPException) as error:
            raise RunError(f"{what}: {str(error)[:500]}") from error
        except ValueError as error:
            raise RunError(f"{what}: the answer is not JSON") from error


def _pull(answer: Any) -> Pull:
    state: Literal["open", "merged", "closed"] = "closed"
    if answer["merged"]:
        state = "merged"
    elif answer["state"] == "open":
        state = "open"
    return Pull(
        state,
        answer["head"]["sha"],
        answer["base"]["ref"],
        answer["mergeable"],
        answer.get("body") or "",
    )


def _issue(answer: Any, number: int) -> Issue:
    match answer:
        case {
            "title": str(title),
            "body": str() | None as body,
            "state": "open" | "closed" as state,
            "comments": int(comments),
        }:
            return Issue(
                title,
                # The web page of GitHub saves other line ends.
                (body or "").replace("\r\n", "\n"),
                closed=state == "closed",
                is_pull="pull_request" in answer,
                comments=comments,
            )
    raise RunError(f"GitHub GET issues/{number}: the answer is not an issue")


def _issue_problem(number: int, status: int, message: str) -> str:
    """Why GitHub did not give the issue. message has the words of GitHub. Claim no
    more than the status shows."""
    permission = 'the permission "Issues: Read"'
    if status == 404:
        return (
            f"GitHub does not give the issue #{number}: it does not exist, or the "
            f"token lacks {permission}. {message}"
        )
    # 403 has other causes too, for example a rate limit.
    if status == 403:
        return (
            f"{message.rstrip('.')}. If GitHub refuses because of the rights of the "
            f"token, the token needs {permission}."
        )
    if status == 410:
        return f"GitHub does not have the issue #{number} any more. {message}"
    if status == 301:
        return (
            f"GitHub says that the issue #{number}, or the whole repository, has "
            f"moved. {message}"
        )
    return message


def _error_text(error: urllib.error.HTTPError) -> str:
    """Return the message of GitHub and its details, for example for status 422."""
    try:
        with error:
            answer = json.load(error)
        details = answer.get("errors")
        text = f"{answer['message']} {json.dumps(details) if details else ''}"
    except (
        *(OSError, http.client.HTTPException, ValueError),
        *(AttributeError, LookupError, TypeError),
    ):
        # A proxy can answer with HTML or with other JSON.
        return str(error.reason)
    return text.strip()[:500]
