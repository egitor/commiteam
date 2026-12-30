"""Git works with a local repository. The REST API is a fake HTTPS handler."""

import base64
import io
import json
import os
import subprocess
import urllib.request
from collections.abc import Callable
from http.client import HTTPMessage
from pathlib import Path
from typing import Any
from urllib.response import addinfourl

import pytest

from commiteam.orchestrator import git_remote, github
from commiteam.orchestrator.git_host import Issue, Merge, MissingBranch, Pull
from commiteam.orchestrator.github import GitHub, base_result, pull_result
from commiteam.runner.process import RunError, call

TOKEN = "fake-token-for-tests"
LOGIN = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
COMMIT = "a" * 40
BASE = "c" * 40
REF = "refs/heads/commiteam/main"


def git(repo: Path, *args: str) -> str:
    command = ["git", "-C", str(repo), *args]
    done = subprocess.run(command, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit(repo: Path, text: str, *options: str) -> str:
    (repo / "a").write_text(text)
    git(repo, "add", "a")
    git(repo, "commit", "-qm", text, *options)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "owner")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "owner@example.invalid")
    remote = tmp_path / "remote"
    git(tmp_path, "init", "-q", "-b", "main", str(remote))
    commit(remote, "one")
    return remote


@pytest.fixture
def root(tmp_path: Path, remote: Path) -> Path:
    """The repository of the maintainer. Then the remote gets a new commit and a tag."""
    root = tmp_path / "root"
    git(tmp_path, "clone", "-q", str(remote), str(root))
    git(root, "tag", "mine")
    (root / "draft").write_text("not committed")
    commit(remote, "two")
    git(remote, "tag", "new")
    return root


@pytest.fixture
def hub(remote: Path) -> GitHub:
    return GitHub("owner/name", TOKEN, remote=str(remote))


def owner_state(root: Path) -> list[str]:
    refs = git(root, "for-each-ref", "--format=%(refname) %(objectname)")
    return [
        *(line for line in refs.splitlines() if not line.startswith(REF)),
        git(root, "status", "--porcelain", "--branch"),
        git(root, "rev-parse", "HEAD"),
        (root / ".git/config").read_text(),
        str((root / ".git/FETCH_HEAD").exists()),
    ]


def add_hooks(root: Path, marker: Path) -> None:
    """Add hooks that create the marker, and prove that git runs them."""
    hooks = marker.with_name("hooks")
    hooks.mkdir()
    for name in ("pre-push", "reference-transaction"):
        (hooks / name).write_text(f"#!/bin/sh\necho 1 > '{marker}'\n")
        (hooks / name).chmod(0o755)
    git(root, "config", "core.hooksPath", str(hooks))
    git(root, "update-ref", "refs/heads/probe", "HEAD")
    assert marker.exists()
    marker.unlink()


def spy_on_git(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, str]]]:
    """Collect the arguments and the environment of every git process."""
    seen: list[tuple[str, dict[str, str]]] = []

    def spy(*command: str, env: dict[str, str], unset: tuple[str, ...]) -> str:
        seen.append((" ".join(command), env))
        return call(*command, env=env, unset=unset)

    monkeypatch.setattr(git_remote, "call", spy)
    return seen


def test_fetch_changes_only_its_ref(hub: GitHub, root: Path, remote: Path) -> None:
    before = owner_state(root)
    second = git(remote, "rev-parse", "main")
    assert hub.fetch(root, "main", REF) == second == git(root, "rev-parse", REF)
    assert owner_state(root) == before

    # The ref follows the remote also when its history changed.
    other = commit(remote, "other", "--amend")
    assert hub.fetch(root, "main", REF) == other == git(root, "rev-parse", REF)
    assert other != second
    assert owner_state(root) == before


def test_fetch_of_an_unknown_branch(hub: GitHub, root: Path) -> None:
    with pytest.raises(MissingBranch, match="nothing"):
        hub.fetch(root, "nothing", REF)


def test_fetch_failure_is_preserved_when_the_remote_cannot_be_read(
    hub: GitHub, root: Path, remote: Path
) -> None:
    remote.rename(remote.with_name("unavailable"))
    with pytest.raises(RunError, match="fetch") as error:
        hub.fetch(root, "main", REF)
    assert not isinstance(error.value, MissingBranch)


def test_owner_settings_do_not_apply_to_fetch(
    hub: GitHub,
    root: Path,
    remote: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = tmp_path / "hook-was-here"
    add_hooks(root, marker)
    settings = tmp_path / "gitconfig"
    settings.write_text(f'[url "{tmp_path}/evil"]\n\tinsteadOf = {remote}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(settings))
    assert "evil" in git(root, "ls-remote", "--get-url", str(remote))

    assert hub.fetch(root, "main", REF) == git(remote, "rev-parse", "main")
    assert not marker.exists()


def test_token_is_only_in_the_environment_and_only_for_github(
    hub: GitHub, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = spy_on_git(monkeypatch)
    hub.fetch(root, "main", REF)
    with pytest.raises(RunError) as caught:
        hub.fetch(root, "nothing", REF)
    for text in (repr(hub), str(caught.value), *(command for command, _ in seen)):
        assert TOKEN not in text
        assert LOGIN not in text

    def header_for(url: str) -> str:
        command = ["git", "config", "--get-urlmatch", "http.extraHeader", url]
        env = os.environ | seen[0][1]
        return subprocess.run(
            command, capture_output=True, text=True, env=env, check=False
        ).stdout

    assert header_for("https://github.com/owner/name.git").strip() == (
        f"Authorization: Basic {LOGIN}"
    )
    for other in ("https://github.com.example.com/x", "http://github.com/x"):
        assert header_for(other) == ""


@pytest.mark.push
def test_push_does_not_run_hooks(
    hub: GitHub, root: Path, remote: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "hook-was-here"
    add_hooks(root, marker)
    head = git(root, "rev-parse", "HEAD")
    hub.push(root, head, "agent/1")
    assert git(remote, "rev-parse", "agent/1") == head
    assert not marker.exists()


class FakeApi(urllib.request.HTTPSHandler):
    """Answers in the given order. The rest of urllib is real."""

    def __init__(self) -> None:
        super().__init__()
        self.answers: list[tuple[int, Any] | Exception] = []
        self.requests: list[urllib.request.Request] = []

    def https_open(self, req: urllib.request.Request) -> Any:
        self.requests.append(req)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers = HTTPMessage()
        if status == 301:
            headers["Location"] = "https://evil.example.com/"
        response: Any = addinfourl(io.BytesIO(data), headers, req.full_url, status)
        response.msg = "some reason"
        return response

    def sent(self) -> list[str]:
        return [f"{r.get_method()} {r.full_url}" for r in self.requests]


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    opener = urllib.request.build_opener(github._NoRedirect, api)
    monkeypatch.setattr(github, "_opener", opener)
    return api


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    return sleeps


HUB = GitHub("owner/name", TOKEN)
REPO = "https://api.github.com/repos/owner/name"
PULLS = f"{REPO}/pulls"


def pull(**change: Any) -> tuple[int, Any]:
    fields = {"state": "open", "merged": False, "mergeable": True}
    # GitHub does not update base.sha, so the code must not trust it.
    ends = {"head": {"sha": COMMIT}, "base": {"ref": "main", "sha": BASE}}
    return 200, fields | ends | change


def tip(sha: str = BASE) -> tuple[int, Any]:
    return 200, {"ref": "refs/heads/main", "object": {"sha": sha}}


MERGED = pull(state="closed", merged=True, mergeable=None)
NOT_YET = (405, {"message": "Pull Request is not mergeable"})
DONE = (200, {"merged": True})
OTHER = "b" * 40


def test_open_pull(api: FakeApi) -> None:
    api.answers = [(201, {"number": 7})]
    assert HUB.open_pull("agent/1", "main", "Title", "Body") == 7
    assert api.sent() == [f"POST {PULLS}"]
    request = api.requests[0]
    assert isinstance(request.data, bytes)
    assert json.loads(request.data) == {
        "title": "Title",
        "head": "agent/1",
        "base": "main",
        "body": "Body",
    }
    assert request.get_header("User-agent") == "commiteam"
    assert request.get_header("Authorization") == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("found", "number"),
    [
        ([], None),
        ([{"number": 3, "state": "closed"}, {"number": 7, "state": "open"}], 7),
        ([{"number": 3, "state": "closed"}], 3),
    ],
    ids=["none", "open-first", "closed"],
)
def test_find_pull(api: FakeApi, found: list[Any], number: int | None) -> None:
    api.answers = [(200, found)]
    assert HUB.find_pull("agent/1") == number
    query = "head=owner%3Aagent%2F1&state=all"
    assert api.sent() == [f"GET {PULLS}?{query}"]


def test_open_pull_shows_why_it_is_not_valid(api: FakeApi) -> None:
    errors = [{"message": "No commits between main and agent/1"}]
    answer = {"message": "Validation Failed", "errors": errors}
    api.answers = [(422, answer), (200, [])]
    with pytest.raises(RunError, match=r"422: Validation Failed.*No commits"):
        HUB.open_pull("agent/1", "main", "Title", "Body")
    query = "head=owner%3Aagent%2F1&state=open"
    assert api.sent() == [f"POST {PULLS}", f"GET {PULLS}?{query}"]


MERGES: dict[str, tuple[list[Any], str, int]] = {
    "merge": ([pull(), tip(), DONE], "merged", 0),
    "null": ([pull(mergeable=None), pull(), tip(), DONE], "merged", 1),
    "405": ([pull(), tip(), NOT_YET, pull(), tip(), DONE], "merged", 1),
    "merged-meanwhile": ([pull(), tip(), NOT_YET, MERGED], "merged", 1),
    "conflict": ([pull(mergeable=False), tip()], "refused", 0),
    "conflict-on-moved-base": ([pull(mergeable=False), tip(OTHER)], "base_moved", 0),
    "closed": ([pull(state="closed")], "refused", 0),
    "409": (
        [pull(), tip(), (409, {"message": "Head changed"}), pull(head={"sha": OTHER})],
        "other_head",
        1,
    ),
    "base-moved-between-polls": (
        [pull(mergeable=None), pull(), tip(OTHER)],
        "base_moved",
        1,
    ),
}


@pytest.mark.parametrize(("answers", "result", "waits"), MERGES.values(), ids=MERGES)
def test_merge(
    api: FakeApi, sleeps: list[float], answers: list[Any], result: str, waits: int
) -> None:
    api.answers = list(answers)
    assert merge(lambda: False) == result
    assert api.answers == []
    assert len(sleeps) == waits
    puts = [r for r in api.requests if r.get_method() == "PUT"]
    assert len(puts) == sum(
        answer in (DONE, NOT_YET) or answer[0] == 409 for answer in answers
    )
    for request in puts:
        assert request.full_url == f"{PULLS}/7/merge"
        assert isinstance(request.data, bytes)
        assert json.loads(request.data) == {
            "sha": COMMIT,
            "merge_method": "squash",
            "commit_title": "Title",
            "commit_message": "Text",
        }
    for request in api.requests:
        if "/git/" in request.full_url:
            assert request.full_url == f"{REPO}/git/ref/heads/main"


def merge(stop: Callable[[], bool]) -> str:
    return HUB.merge(7, COMMIT, "Title", "Text", base="main", base_sha=BASE, stop=stop)


def test_merge_asks_stop_before_each_merge(api: FakeApi, sleeps: list[float]) -> None:
    """The maintainer cancels the task while GitHub still checks for conflicts."""
    asked: list[int] = []

    def stop() -> bool:
        asked.append(len(api.requests))
        return len(asked) == 2

    api.answers = [pull(), tip(), NOT_YET, pull(mergeable=None), pull(), tip()]
    assert merge(stop) == "stopped"
    assert api.answers == []
    # Each time right before a PUT, after the last GET.
    assert asked == [2, 6]
    assert [r.get_method() for r in api.requests].count("PUT") == 1


@pytest.mark.parametrize(
    ("state", "head", "base", "result"),
    [
        ("open", COMMIT, "main", None),
        ("merged", COMMIT, "main", "merged"),
        ("closed", COMMIT, "main", "refused"),
        ("open", OTHER, "main", "other_head"),
        ("merged", OTHER, "main", "other_head"),
        ("open", COMMIT, "other", "other_base"),
        ("merged", COMMIT, "other", "other_base"),
        ("open", OTHER, "other", "other_head"),
    ],
)
def test_pull_result(state: Any, head: str, base: str, result: Merge | None) -> None:
    found = Pull(state, head, base, None, "")
    assert pull_result(found, COMMIT, "main") == result


@pytest.mark.parametrize(
    ("mergeable", "found", "result"),
    [
        (True, BASE, None),
        (False, BASE, "refused"),
        (True, OTHER, "base_moved"),
        (True, None, "base_moved"),
        (False, OTHER, "base_moved"),
    ],
)
def test_base_result(mergeable: bool, found: str | None, result: Merge | None) -> None:
    assert base_result(mergeable, found, BASE) == result


def test_merge_after_a_lost_answer(api: FakeApi) -> None:
    api.answers = [pull(), tip(), TimeoutError("timed out")]
    with pytest.raises(RunError, match="timed out"):
        merge(lambda: False)
    assert [r.get_method() for r in api.requests] == ["GET", "GET", "PUT"]

    # GitHub merged it, so the next call reads that and sends nothing.
    api.answers = [MERGED]
    assert merge(lambda: False) == "merged"
    assert [r.get_method() for r in api.requests].count("PUT") == 1


def test_merge_without_the_tip_of_the_base(api: FakeApi) -> None:
    def stop() -> bool:
        raise AssertionError("stop() is only for a request that merges")

    api.answers = [pull(), (500, {"message": "Server Error"})]
    with pytest.raises(RunError, match="status 500: Server Error"):
        merge(stop)
    assert [r.get_method() for r in api.requests] == ["GET", "GET"]


@pytest.mark.parametrize(
    ("answers", "problem"),
    [
        ([pull(mergeable=None)], "still checks"),
        ([pull(), tip(), NOT_YET], "not mergeable"),
    ],
    ids=["null", "405"],
)
def test_merge_stops_trying(
    api: FakeApi, sleeps: list[float], answers: list[Any], problem: str
) -> None:
    api.answers = answers * github.MERGE_TRIES
    with pytest.raises(RunError, match=problem):
        merge(lambda: False)
    assert api.answers == []
    assert len(sleeps) == github.MERGE_TRIES - 1


@pytest.mark.parametrize(
    ("answer", "state", "body"),
    [
        (pull(body="The description."), "open", "The description."),
        (MERGED, "merged", ""),
        (pull(state="closed", body=None), "closed", ""),
    ],
    ids=["open", "merged", "closed"],
)
def test_pull(api: FakeApi, answer: Any, state: str, body: str) -> None:
    api.answers = [answer]
    mergeable = answer[1]["mergeable"]
    assert HUB.pull(7) == Pull(state, COMMIT, "main", mergeable, body)  # type: ignore[arg-type]


OLD_HEAD = pull(head={"sha": OTHER})


@pytest.mark.parametrize(
    ("answers", "head", "waits"),
    [
        ([pull()], COMMIT, 0),
        ([OLD_HEAD, OLD_HEAD, pull()], COMMIT, 2),
        # A closed pull request does not follow its branch.
        ([pull(state="closed", head={"sha": OTHER})], OTHER, 0),
        ([OLD_HEAD] * github.MERGE_TRIES, OTHER, github.MERGE_TRIES - 1),
    ],
    ids=["new", "delay", "closed", "never"],
)
def test_pull_after_push(
    api: FakeApi, sleeps: list[float], answers: list[Any], head: str, waits: int
) -> None:
    api.answers = list(answers)
    assert HUB.pull_after_push(7, OTHER).head == head
    assert (api.answers, len(sleeps)) == ([], waits)


def test_edit_pull(api: FakeApi) -> None:
    body = "A new description.\n\nOwner notes."
    api.answers = [pull(body=body)]
    assert HUB.edit_pull(7, body) == Pull("open", COMMIT, "main", True, body)
    assert api.sent() == [f"PATCH {PULLS}/7"]
    request = api.requests[0]
    assert isinstance(request.data, bytes)
    assert json.loads(request.data) == {"body": body}
    assert request.get_header("Authorization") == f"Bearer {TOKEN}"

    api.answers = [(422, {"message": "Validation Failed"})]
    with pytest.raises(RunError, match="422: Validation Failed"):
        HUB.edit_pull(7, body)


def test_token_does_not_follow_a_redirect(api: FakeApi) -> None:
    api.answers = [(301, {"message": "Moved Permanently"})]
    with pytest.raises(RunError, match="status 301: Moved Permanently"):
        HUB.pull(7)
    assert api.sent() == [f"GET {PULLS}/7"]

    # The second protection: the normal redirect of urllib does not copy the token.
    request = api.requests[0]
    target = "https://evil.example.com/"
    redirect = urllib.request.HTTPRedirectHandler().redirect_request(
        request, io.BytesIO(), 301, "Moved", HTTPMessage(), target
    )
    assert redirect is not None
    assert redirect.get_header("User-agent") == "commiteam"
    assert not redirect.has_header("Authorization")


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ((401, {"message": "Bad credentials"}), "status 401: Bad credentials"),
        ((500, {"message": "x" * 9000}), "status 500: x"),
        ((502, b"<html>"), "status 502: some reason"),
        ((502, []), "status 502: some reason"),
        ((502, {}), "status 502: some reason"),
        ((200, b"<html>"), "not JSON"),
        ((200, b"\xff"), "not JSON"),
        (TimeoutError("timed out"), "timed out"),
        (ConnectionResetError("reset"), "reset"),
    ],
    ids=[
        "login",
        "long",
        "error-html",
        "error-list",
        "error-empty",
        "html",
        "bytes",
        "timeout",
        "reset",
    ],
)
def test_api_errors(api: FakeApi, answer: Any, problem: str) -> None:
    api.answers = [answer]
    with pytest.raises(RunError, match=problem) as caught:
        HUB.pull(7)
    assert len(str(caught.value)) < 1000
    assert TOKEN not in str(caught.value)
    assert len(api.requests) == 1


def issue_answer(**change: Any) -> dict[str, Any]:
    fields = {"title": "Add zero", "body": "Text", "state": "open", "comments": 0}
    return fields | change


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            {"body": "One\r\n\r\n  two \r three\n"},
            Issue("Add zero", "One\n\n  two \r three\n", False, False, 0),
        ),
        ({"body": None}, Issue("Add zero", "", False, False, 0)),
        (
            {"state": "closed", "comments": 3},
            Issue("Add zero", "Text", True, False, 3),
        ),
        ({"pull_request": {}}, Issue("Add zero", "Text", False, True, 0)),
    ],
    ids=["web-line-ends", "no-text", "closed", "pull-request"],
)
def test_issue(api: FakeApi, change: dict[str, Any], expected: Issue) -> None:
    api.answers = [(200, issue_answer(**change))]
    assert HUB.issue(9) == expected
    assert api.sent() == [f"GET {REPO}/issues/9"]


PERMISSION = 'the permission "Issues: Read"'


@pytest.mark.parametrize(
    ("status", "message", "problem"),
    [
        (
            404,
            "Not Found",
            "GitHub does not give the issue #9: it does not exist, or the token "
            f"lacks {PERMISSION}. GitHub GET issues/9: status 404: Not Found",
        ),
        (
            403,
            "Resource not accessible by personal access token",
            "GitHub GET issues/9: status 403: Resource not accessible by personal "
            "access token. If GitHub refuses because of the rights of the token, "
            f"the token needs {PERMISSION}.",
        ),
        (
            410,
            "This issue was deleted",
            "GitHub does not have the issue #9 any more. "
            "GitHub GET issues/9: status 410: This issue was deleted",
        ),
        (
            301,
            "Moved Permanently",
            "GitHub says that the issue #9, or the whole repository, has moved. "
            "GitHub GET issues/9: status 301: Moved Permanently",
        ),
        (401, "Bad credentials", "GitHub GET issues/9: status 401: Bad credentials"),
        (429, "Slow down", "GitHub GET issues/9: status 429: Slow down"),
        (500, "Oops", "GitHub GET issues/9: status 500: Oops"),
    ],
)
def test_issue_that_github_does_not_give(
    api: FakeApi, status: int, message: str, problem: str
) -> None:
    api.answers = [(status, {"message": message})]
    with pytest.raises(RunError) as caught:
        HUB.issue(9)
    assert str(caught.value) == problem
    assert api.sent() == [f"GET {REPO}/issues/9"]


@pytest.mark.parametrize(
    "answer",
    [
        [],
        {"body": "Text", "state": "open", "comments": 0},
        issue_answer(body=7),
        issue_answer(state="other"),
        issue_answer(comments=None),
    ],
    ids=["list", "no-title", "body", "state", "comments"],
)
def test_answer_that_is_not_an_issue(api: FakeApi, answer: Any) -> None:
    api.answers = [(200, answer)]
    with pytest.raises(RunError, match="issues/9: the answer is not an issue"):
        HUB.issue(9)
