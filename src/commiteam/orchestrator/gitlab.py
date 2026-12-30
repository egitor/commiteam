"""Move a branch to GitLab, open its merge request and read an issue. Only this code
uses the GitLab token. On GitLab only the maintainer merges, so no request here
merges."""

import base64
import contextlib
import http.client
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal

from commiteam.orchestrator.git_host import (
    Issue,
    Merge,
    NoRedirect,
    Pull,
    hide,
    read_while,
)
from commiteam.orchestrator.git_remote import GitRemote, git_env
from commiteam.orchestrator.issue import confidential_refusal
from commiteam.runner.process import RunError

TIMEOUT_S = 30
# "locked" is short: GitLab is merging.
_STATES: dict[str, Literal["open", "merged", "closed"]] = {
    "opened": "open",
    "locked": "open",
    "merged": "merged",
    "closed": "closed",
}
# GitLab closes an issue for more words than GitHub, also with "issue" and several
# spaces before the reference.
_CLOSING_FORM = re.compile(
    r"((?ai:(?:clos(?:e[sd]?|ing)|fix(?:e[sd]|ing)?|resolv(?:e[sd]?|ing)"
    r"|implement(?:s|ed|ing)?):? +(?:issues? +)?))"
    r"((?:[A-Za-z0-9_./-]*#|(?i:GL-))[0-9]+|https?://\S+/(?:issues|work_items)/[0-9]+)"
)
# What git says if it does not trust the certificate of the server.
_CERTIFICATE_PROBLEM = re.compile(
    r"SSL certificate|certificate verif|certificate subject"
)


class ApiError(RunError):
    """GitLab answered with an error status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _opener(context: ssl.SSLContext) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        NoRedirect, urllib.request.HTTPSHandler(context=context)
    )


class GitLab:
    """One project on a GitLab server."""

    def __init__(
        self,
        url: str,
        project: str,
        token: str,
        ca_file: Path | None = None,
        *,
        remote: str | None = None,
    ) -> None:
        self._token = token
        self._login = base64.b64encode(f"oauth2:{token}".encode()).decode()
        self._ca_file = ca_file
        self._api_url = f"{url}/api/v4/projects/{urllib.parse.quote(project, safe='')}"
        self._git_url = remote or f"{url}/{project}.git"
        self._remote = GitRemote(
            self._git_url,
            "GitLab",
            self._git_env,
            (token, self._login),
        )

    def fetch(self, root: Path, base: str, ref: str) -> str:
        """Set the local ref to the remote branch base. Return its commit."""
        with self._naming_ca_file():
            return self._remote.fetch(root, base, ref)

    def branch_tip(self, root: Path, branch: str) -> str | None:
        with self._naming_ca_file():
            return self._remote.branch_tip(root, branch)

    def push(
        self, root: Path, commit: str, branch: str, *, expected: str | None = None
    ) -> None:
        """Push a fast-forward to an agent branch, optionally from an exact head."""
        with self._naming_ca_file():
            self._remote.push(root, commit, branch, expected=expected)

    def open_pull(self, branch: str, base: str, title: str, body: str) -> int:
        """Create a merge request, or find the open one. Return its number."""
        new = {
            "source_branch": branch,
            "target_branch": base,
            "title": _title(title),
            "description": body,
        }
        try:
            return _number(self._api("POST", "merge_requests", new))
        except ApiError:
            # It can exist already: a crash came before the number was saved. GitLab
            # does not say which status it gives then.
            existing = self._open_after_error(branch)
            if existing is None:
                raise
            return existing

    def _open_after_error(self, branch: str) -> int | None:
        """The open merge request of this branch. None also if the search fails: the
        maintainer then reads the first error, which usually has the same cause."""
        try:
            found = self._pulls(branch)
        except RunError:
            return None
        return next((number for number, is_open in found if is_open), None)

    def find_pull(self, branch: str) -> int | None:
        """The merge request of this branch in any state, an open one first."""
        found = self._pulls(branch)
        return found[0][0] if found else None

    def _pulls(self, branch: str) -> list[tuple[int, bool]]:
        # No state filter: "opened" would leave out "locked". One page only.
        query = urllib.parse.urlencode({"source_branch": branch, "per_page": 100})
        return _own_pulls(self._api("GET", f"merge_requests?{query}"), branch)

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
        raise RunError("on GitLab only the maintainer merges")

    def pull(self, number: int) -> Pull:
        return _with_commit(self._read(number), number)

    def pull_after_open(self, number: int, commit: str) -> Pull:
        pull = read_while(
            lambda: self._read(number), lambda pull: _not_shown(pull, commit)
        )
        return _with_commit(pull, number)

    def pull_after_push(self, number: int, old: str) -> Pull:
        pull = read_while(
            lambda: self._read(number), lambda pull: _not_moved(pull, old)
        )
        return _with_commit(pull, number)

    def edit_pull(self, number: int, body: str) -> Pull:
        """Change the description and read back the merge request GitLab saved."""
        answer = self._api("PUT", f"merge_requests/{number}", {"description": body})
        return _with_commit(_pull(answer), number)

    def issue(self, number: int) -> Issue:
        try:
            answer = self._api("GET", f"issues/{number}")
        except ApiError as error:
            problem = _issue_problem(number, error.status, str(error))
            raise RunError(problem) from None
        return _issue(answer, number)

    def _read(self, number: int) -> Pull:
        return _pull(self._api("GET", f"merge_requests/{number}"))

    def _context(self) -> ssl.SSLContext:
        """The check of the certificate, with ca_file if there is one."""
        try:
            return ssl.create_default_context(cafile=self._ca_file)
        except OSError as error:
            # The path comes first: the note of a task is cut.
            raise RunError(
                f"cannot use gitlab.ca_file {self._ca_file}: {error}"
            ) from None

    @contextlib.contextmanager
    def _naming_ca_file(self) -> Iterator[None]:
        """git does not name the file if it does not trust the server with it."""
        try:
            yield
        except RunError as error:
            if self._ca_file is None or not _CERTIFICATE_PROBLEM.search(str(error)):
                raise
            raise RunError(f"{_not_trusted(self._ca_file)}: {error}") from None

    def _git_env(self) -> dict[str, str]:
        # Only for this remote, so that no setting of the clone can win.
        scope = f"http.{self._git_url}."
        env = git_env(
            {
                f"{scope}extraHeader": f"Authorization: Basic {self._login}",
                f"{scope}followRedirects": "false",
                f"{scope}sslVerify": "true",
                # A push option of the clone could ask GitLab to merge.
                "push.pushOption": "",
            }
        )
        if self._ca_file is None:
            return env
        # git would report a bad file less clearly.
        self._context()
        # The variable wins over the settings of git.
        return env | {"GIT_SSL_CAINFO": str(self._ca_file)}

    def _api(self, method: str, path: str, body: dict[str, str] | None = None) -> Any:
        context = self._context()
        request = urllib.request.Request(
            f"{self._api_url}/{path}",
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers={"Content-Type": "application/json", "User-Agent": "commiteam"},
        )
        # urllib copies normal headers to the target of a redirect.
        request.add_unredirected_header("PRIVATE-TOKEN", self._token)
        what = f"GitLab {method} {path}"
        secrets = (self._token, self._login)
        try:
            with _opener(context).open(request, timeout=TIMEOUT_S) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            # Hide before the cut: a cut secret would not be found.
            detail = hide(_error_text(error), secrets)[:500]
            message = f"{what}: status {error.code}: {detail}"
            raise ApiError(error.code, message) from None
        except (OSError, http.client.HTTPException) as error:
            reason = getattr(error, "reason", None)
            if self._ca_file and isinstance(reason, ssl.SSLCertVerificationError):
                what = f"{_not_trusted(self._ca_file)}: {what}"
            raise RunError(f"{what}: {hide(str(error), secrets)[:500]}") from None
        except ValueError:
            raise RunError(f"{what}: the answer is not JSON") from None


def _not_trusted(ca_file: Path) -> str:
    return f"the server is not trusted with gitlab.ca_file {ca_file}"


def _title(title: str) -> str:
    """The title with the number of each closing form of GitLab in brackets."""
    # Again until nothing changes, as for the forms of every host.
    while (new := _CLOSING_FORM.sub(r"\1(\2)", title)) != title:
        title = new
    return title


def _number(answer: Any) -> int:
    match answer:
        case {"iid": int(number)}:
            return number
    raise RunError("GitLab: the answer has no number of a PR")


def _issue(answer: Any, number: int) -> Issue:
    """The issue of an answer. A confidential one is refused here, so that its title
    and text go no further."""
    problem = f"GitLab GET issues/{number}: the answer is not an issue"
    if not isinstance(answer, dict):
        raise RunError(problem)
    # Before the other fields: this reason counts, whatever else the answer says.
    if reason := confidential_refusal(number, answer.get("confidential")):
        raise RunError(reason)
    match answer:
        case {
            "title": str(title),
            "description": str() | None as description,
            "state": "opened" | "closed" as state,
            "user_notes_count": int(comments),
        }:
            return Issue(
                title,
                (description or "").replace("\r\n", "\n"),
                closed=state == "closed",
                # Issues and merge requests have separate numbers.
                is_pull=False,
                comments=comments,
            )
    raise RunError(problem)


def _issue_problem(number: int, status: int, message: str) -> str:
    """Why GitLab did not give the issue. message has the words of GitLab. Claim no
    more than the status shows."""
    if status == 404:
        return (
            f"GitLab does not give the issue #{number}. Status 404 can mean that the "
            f"issue does not exist or that the token may not read it. {message}"
        )
    return message


def _own_pulls(answer: Any, branch: str) -> list[tuple[int, bool]]:
    """The number of each merge request of this branch and if it is open, the open
    ones first. One from a fork does not count, also with the same branch name."""
    problem = "GitLab: the answer is not a list of PRs"
    if not isinstance(answer, list):
        raise RunError(problem)
    found = []
    for entry in answer:
        if not isinstance(entry, dict):
            raise RunError(problem)
        # One without a usable source counts as a fork: it must not be adopted.
        if _own_branch(entry) != branch:
            continue
        match entry:
            case {"iid": int(number), "state": str(state)} if state in _STATES:
                found.append((number, _STATES[state] == "open"))
            case _:
                raise RunError(problem)
    return sorted(found, key=lambda pull: not pull[1])


def _pull(answer: Any) -> Pull:
    """The merge request of an answer. head is "" if GitLab shows no commit."""
    match answer:
        case {
            "state": str(state),
            "target_branch": str(base),
            **rest,
        } if state in _STATES:
            head, body = rest.get("sha"), rest.get("description")
            branch = _own_branch(rest)
            if (
                isinstance(head, str | None)
                and isinstance(body, str | None)
                and branch is not None
            ):
                return Pull(_STATES[state], head or "", base, None, body or "", branch)
    raise RunError("GitLab: the answer is not a PR")


def _own_branch(entry: dict[Any, Any]) -> str | None:
    """The branch of this project that a merge request comes from. "": it comes from a
    fork. None: the entry does not say."""
    match entry:
        case {
            "source_branch": str(branch),
            # A deleted fork has no source project.
            "source_project_id": int() | None as source,
            "target_project_id": int(target),
        }:
            return branch if source == target else ""
    return None


def _with_commit(pull: Pull, number: int) -> Pull:
    """No commit is a problem of the host, and no commit of somebody else."""
    if not pull.head:
        raise RunError(f"GitLab shows no commit for PR #{number}")
    return pull


def _not_shown(pull: Pull, commit: str) -> bool:
    """Should a new merge request still get commit?"""
    return not pull.head or (pull.state == "open" and pull.head != commit)


def _not_moved(pull: Pull, old: str) -> bool:
    """Does it still wait for the commit after old? A closed one does not follow its
    branch."""
    return not pull.head or (pull.state == "open" and pull.head == old)


def _error_text(error: urllib.error.HTTPError) -> str:
    """Return the message of GitLab: a text, a list or an object."""
    try:
        with error:
            answer = json.load(error)
        detail = answer.get("message") or answer["error"]
    except (
        *(OSError, http.client.HTTPException, ValueError),
        *(AttributeError, LookupError, TypeError),
    ):
        # A proxy can answer with HTML or with other JSON.
        return str(error.reason)
    return detail if isinstance(detail, str) else json.dumps(detail)
