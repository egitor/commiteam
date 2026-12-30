"""The rules that every git host keeps. The tests use only the interface GitHost.

Only the preparation knows which host it is: git works with a local repository and the
REST API is a fake HTTPS handler. The rules of merge() are only for GitHub: the adapter
for GitLab refuses it.
"""

import base64
import io
import json
import subprocess
import urllib.request
from collections.abc import Callable, Iterator
from http.client import HTTPMessage
from pathlib import Path
from typing import Any, Literal
from urllib.response import addinfourl

import pytest

from commiteam.orchestrator import git_remote, github, gitlab
from commiteam.orchestrator.git_host import GitHost, Issue, Merge, NoRedirect, Pull
from commiteam.orchestrator.github import GitHub
from commiteam.orchestrator.gitlab import GitLab
from commiteam.runner.process import RunError, call

TOKEN = "fake-token-for-tests"
LOGINS = [
    base64.b64encode(f"{user}:{TOKEN}".encode()).decode()
    for user in ("x-access-token", "oauth2")
]
COMMIT = "a" * 40
OTHER = "b" * 40
BASE = "c" * 40
REF = "refs/heads/commiteam/main"
PULLS = "https://api.github.com/repos/owner/name/pulls"
SERVER = "https://gitlab.example.com"
MERGE_REQUESTS = f"{SERVER}/api/v4/projects/owner%2Fname/merge_requests"
# A tip of the base that no test may read.
UNREAD = "unread"


def git(repo: Path, *args: str) -> str:
    command = ["git", "-C", str(repo), *args]
    done = subprocess.run(command, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit(repo: Path, text: str) -> str:
    (repo / "a").write_text(text)
    git(repo, "add", "a")
    git(repo, "commit", "-qm", text)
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


def owner_state(root: Path) -> list[str]:
    refs = git(root, "for-each-ref", "--format=%(refname) %(objectname)")
    return [
        *(line for line in refs.splitlines() if not line.startswith(REF)),
        git(root, "status", "--porcelain", "--branch"),
        git(root, "rev-parse", "HEAD"),
        (root / ".git/config").read_text(),
        str((root / ".git/FETCH_HEAD").exists()),
    ]


@pytest.fixture
def untouched(root: Path, remote: Path) -> Iterator[None]:
    """A push takes no tag along and changes nothing that belongs to the maintainer."""
    git(root, "config", "push.followTags", "true")
    git(root, "tag", "-am", "annotated", "annotated")
    before = owner_state(root)
    yield
    assert git(remote, "tag") == "new"
    # git itself notes the pushed branch under "origin", like after a fetch.
    noted = f"refs/remotes/origin/agent/1 {git(remote, 'rev-parse', 'agent/1')}"
    assert [line for line in owner_state(root) if line != noted] == before


class FakeApi(urllib.request.HTTPSHandler):
    """GitHub with at most one pull request, number 7."""

    def __init__(self) -> None:
        super().__init__()
        self.pull: Pull | None = None
        self.tip: str | None = UNREAD
        self.merges = 0

    def https_open(self, req: urllib.request.Request) -> Any:
        status, body = self._answer(f"{req.get_method()} {req.full_url}", req.data)
        data = io.BytesIO(json.dumps(body).encode())
        response: Any = addinfourl(data, HTTPMessage(), req.full_url, status)
        response.msg = "some reason"
        return response

    def _answer(self, request: str, data: Any) -> tuple[int, Any]:
        if request == f"POST {PULLS}":
            if self.pull:
                return 422, {"message": "Validation Failed"}
            new = json.loads(data)
            self.pull = Pull("open", COMMIT, new["base"], True, new["body"])
            return 201, {"number": 7}
        query = f"GET {PULLS}?head=owner%3Aagent%2F1&state="
        if request in (f"{query}open", f"{query}all"):
            return 200, self._found(only_open=request.endswith("open"))
        if request == "GET https://api.github.com/repos/owner/name/issues/9":
            fields = {"title": "Title", "body": "Text", "state": "open"}
            return 200, fields | {"comments": 2}
        if request == f"GET {PULLS}/7" and self.pull:
            return 200, _json(self.pull)
        ref = "GET https://api.github.com/repos/owner/name/git/ref/heads/main"
        if request == ref and self.tip != UNREAD:
            if self.tip is None:
                return 404, {"message": "Not Found"}
            return 200, {"object": {"sha": self.tip}}
        if request == f"PUT {PULLS}/7/merge" and self.pull:
            self.merges += 1
            self.pull = Pull("merged", self.pull.head, self.pull.base, None, "")
            return 200, {"merged": True}
        raise AssertionError(f"unexpected request: {request}")

    def _found(self, *, only_open: bool) -> list[Any]:
        if not self.pull or (only_open and self.pull.state != "open"):
            return []
        return [{"number": 7, "state": _json(self.pull)["state"]}]


class FakeGitLabApi(FakeApi):
    """GitLab with at most one merge request, number 7."""

    def _answer(self, request: str, data: Any) -> tuple[int, Any]:
        if request == f"POST {MERGE_REQUESTS}":
            if self.pull:
                return 409, {"message": ["Another open merge request exists"]}
            new = json.loads(data)
            base, body = new["target_branch"], new["description"]
            self.pull = Pull("open", COMMIT, base, None, body)
            return 201, {"iid": 7}
        if request == f"GET {MERGE_REQUESTS}?source_branch=agent%2F1&per_page=100":
            entry = {
                "iid": 7,
                "state": "opened",
                "source_branch": "agent/1",
                "source_project_id": 1,
                "target_project_id": 1,
            }
            return 200, [entry] if self.pull else []
        if request == f"GET {SERVER}/api/v4/projects/owner%2Fname/issues/9":
            fields = {"title": "Title", "description": "Text", "state": "opened"}
            return 200, fields | {"confidential": False, "user_notes_count": 2}
        raise AssertionError(f"unexpected request: {request}")


def _json(pull: Pull) -> dict[str, Any]:
    return {
        "state": "open" if pull.state == "open" else "closed",
        "merged": pull.state == "merged",
        "mergeable": pull.mergeable,
        "head": {"sha": pull.head},
        # GitHub does not update base.sha, so the code must not trust it.
        "base": {"ref": pull.base, "sha": BASE},
        "body": pull.body,
    }


@pytest.fixture(params=["github", "gitlab"])
def kind(request: pytest.FixtureRequest) -> str:
    return str(request.param)


only_github = pytest.mark.parametrize("kind", ["github"], indirect=True)


@pytest.fixture
def api(kind: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeApi]:
    """No test here merges or waits."""
    api = FakeApi() if kind == "github" else FakeGitLabApi()
    opener = urllib.request.build_opener(NoRedirect, api)
    if kind == "github":
        monkeypatch.setattr(github, "_opener", opener)
    else:
        monkeypatch.setattr(gitlab, "_opener", lambda _: opener)
    waits: list[float] = []
    monkeypatch.setattr("time.sleep", waits.append)
    yield api
    assert (api.merges, waits) == (0, [])


@pytest.fixture
def prepare(api: FakeApi) -> Callable[[Pull, str | None], None]:
    """Set the pull request 7 and the tip of the base of the host."""

    def prepare(pull: Pull, tip: str | None) -> None:
        api.pull, api.tip = pull, tip

    return prepare


@pytest.fixture
def host(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[GitHost]:
    """The host of the repository in the folder "remote". It never shows the token."""
    shown: list[str] = []

    def spy(*command: str, env: dict[str, str], unset: tuple[str, ...]) -> str:
        shown.append(" ".join(command))
        try:
            return call(*command, env=env, unset=unset)
        except RunError as error:
            shown.append(str(error))
            raise

    monkeypatch.setattr(git_remote, "call", spy)
    remote = str(tmp_path / "remote")
    if kind == "github":
        yield GitHub("owner/name", TOKEN, remote=remote)
    else:
        yield GitLab(SERVER, "owner/name", TOKEN, remote=remote)
    for text in shown:
        for secret in (TOKEN, *LOGINS):
            assert secret not in text


@pytest.fixture
def no_git(host: GitHost, monkeypatch: pytest.MonkeyPatch) -> None:
    # It needs the host first, so that this patch is the last one.
    def no_git(*command: str, env: dict[str, str], unset: tuple[str, ...]) -> str:
        raise AssertionError("git must not start")

    monkeypatch.setattr(git_remote, "call", no_git)


@pytest.mark.usefixtures("no_git")
@pytest.mark.parametrize(
    ("new", "branch"),
    [
        (COMMIT, "main"),
        (COMMIT, "agent/"),
        (COMMIT, "refs/heads/agent/1"),
        (COMMIT, "agent/1:refs/heads/main"),
        (COMMIT, "agent/1\n"),
        ("", "agent/1"),
        (f"+{COMMIT}", "agent/1"),
        ("HEAD", "agent/1"),
    ],
)
def test_push_refuses_wrong_arguments(
    host: GitHost, tmp_path: Path, new: str, branch: str
) -> None:
    with pytest.raises(ValueError, match="not a"):
        host.push(tmp_path, new, branch)


@pytest.mark.push
@pytest.mark.usefixtures("untouched")
def test_push_is_repeatable_and_never_forced(host: GitHost, root: Path) -> None:
    main = host.fetch(root, "main", REF)
    first = git(root, "rev-parse", "HEAD")
    tree = git(root, "rev-parse", "HEAD^{tree}")
    second = git(root, "commit-tree", tree, "-p", first, "-m", "second")
    unrelated = git(root, "commit-tree", tree, "-m", "unrelated")

    for new in (first, first, second):
        host.push(root, new, "agent/1")
        assert host.fetch(root, "agent/1", REF) == new
    for old in (first, unrelated):
        with pytest.raises(RunError, match="rejected"):
            host.push(root, old, "agent/1")
    assert host.fetch(root, "agent/1", REF) == second
    assert host.fetch(root, "main", REF) == main


@pytest.mark.push
def test_push_with_expected_head_requires_an_exact_fast_forward(
    host: GitHost, root: Path
) -> None:
    first = git(root, "rev-parse", "HEAD")
    foreign = commit(root, "foreign")
    candidate = commit(root, "candidate")
    branch = "agent/1"
    host.push(root, foreign, branch)
    with pytest.raises(RunError, match="stale info"):
        host.push(root, candidate, branch, expected=first)
    with pytest.raises(RunError, match="merge-base --is-ancestor"):
        host.push(root, first, branch, expected=foreign)
    assert host.fetch(root, branch, REF) == foreign

    host.push(root, candidate, branch, expected=foreign)
    assert host.fetch(root, branch, REF) == candidate


@pytest.mark.push
def test_push_with_expected_head_is_repeatable(host: GitHost, root: Path) -> None:
    first = git(root, "rev-parse", "HEAD")
    second = commit(root, "second")
    host.push(root, first, "agent/1")
    for _ in range(2):
        host.push(root, second, "agent/1", expected=first)
        assert host.fetch(root, "agent/1", REF) == second


@pytest.mark.parametrize(
    ("state", "head", "base", "mergeable", "tip", "result"),
    [
        ("open", OTHER, "main", True, UNREAD, "other_head"),
        ("merged", OTHER, "main", True, UNREAD, "other_head"),
        ("open", COMMIT, "other", True, UNREAD, "other_base"),
        ("merged", COMMIT, "other", True, UNREAD, "other_base"),
        ("open", COMMIT, "main", True, OTHER, "base_moved"),
        ("open", COMMIT, "main", True, None, "base_moved"),
        ("merged", COMMIT, "main", None, UNREAD, "merged"),
    ],
    ids=[
        "other-head",
        "other-head-merged",
        "retargeted",
        "retargeted-merged",
        "base-moved",
        "base-missing",
        "merged",
    ],
)
@only_github
def test_merge_of_another_state(
    host: GitHost,
    prepare: Callable[[Pull, str | None], None],
    state: Literal["open", "merged", "closed"],
    head: str,
    base: str,
    mergeable: bool | None,
    tip: str | None,
    result: Merge,
) -> None:
    pull = Pull(state, head, base, mergeable, "")
    prepare(pull, tip)
    assert merge(host, lambda: False) == result
    assert host.pull(7) == pull


@only_github
def test_merge_asks_stop_before_it_merges(
    host: GitHost, prepare: Callable[[Pull, str | None], None]
) -> None:
    pull = Pull("open", COMMIT, "main", True, "")
    prepare(pull, BASE)
    assert merge(host, lambda: True) == "stopped"
    assert host.pull(7) == pull


def merge(host: GitHost, stop: Callable[[], bool]) -> Merge:
    return host.merge(7, COMMIT, "Title", "Text", base="main", base_sha=BASE, stop=stop)


def test_branch_tip_is_what_the_remote_has(
    host: GitHost, root: Path, remote: Path
) -> None:
    assert host.branch_tip(root, "main") == git(remote, "rev-parse", "main")
    assert host.branch_tip(root, "agent/none") is None


@pytest.mark.usefixtures("api")
def test_open_pull_finds_the_one_from_before_a_crash(host: GitHost) -> None:
    for _ in range(2):
        assert host.open_pull("agent/1", "main", "Title", "Body") == 7
    assert host.find_pull("agent/1") == 7


@pytest.mark.usefixtures("api")
def test_issue_is_read_as_often_as_asked(host: GitHost) -> None:
    for _ in range(2):
        assert host.issue(9) == Issue("Title", "Text", False, False, 2)
