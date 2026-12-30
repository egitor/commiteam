"""The rules of the adapter for GitLab. The rules of every git host are in
tests/test_git_host.py.

The REST API is a fake HTTPS handler. git does not reach a server.
"""

import base64
import io
import json
import os
import ssl
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from http.client import HTTPMessage
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.response import addinfourl

import pytest

from commiteam.orchestrator import git_remote, gitlab
from commiteam.orchestrator.git_host import Issue, Pull
from commiteam.orchestrator.gitlab import GitLab, _title
from commiteam.runner.process import RunError, call

# A public certificate of a test authority. Its private key was never saved.
CA_FILE = Path(__file__).parents[1] / "fixtures/ca.pem"
TOKEN = "fake-token-for-tests"
LOGIN = base64.b64encode(f"oauth2:{TOKEN}".encode()).decode()
COMMIT = "a" * 40
OLD = "b" * 40
SERVER = "https://gitlab.example.com:8443"
PROJECT = "group/subgroup/name"
GIT_URL = f"{SERVER}/{PROJECT}.git"
PULLS = f"{SERVER}/api/v4/projects/group%2Fsubgroup%2Fname/merge_requests"
SEARCH = f"GET {PULLS}?source_branch=agent%2F1&per_page=100"
REF = "refs/heads/commiteam/main"


class FakeApi:
    """Answers in the given order. The rest of urllib is real."""

    def __init__(self) -> None:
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
    """Only the transport is fake: the opener of the adapter stays."""
    api = FakeApi()
    monkeypatch.setattr(
        urllib.request.HTTPSHandler, "https_open", lambda _, req: api.https_open(req)
    )
    return api


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    return sleeps


@pytest.fixture
def lab() -> GitLab:
    return GitLab(SERVER, PROJECT, TOKEN)


def entry(**change: Any) -> dict[str, Any]:
    """A merge request of the project itself, as the list shows it."""
    fields = {"iid": 7, "state": "opened", "source_branch": "agent/1"}
    return fields | {"source_project_id": 1, "target_project_id": 1} | change


def pull(**change: Any) -> tuple[int, Any]:
    fields = entry(sha=COMMIT, target_branch="main", description="Body")
    return 200, fields | change


def open_pull(lab: GitLab, title: str = "Title") -> int:
    return lab.open_pull("agent/1", "main", title, "Body")


def test_open_pull_sends_the_token_only_in_its_header(
    api: FakeApi, lab: GitLab
) -> None:
    api.answers = [(201, {"id": 900, "iid": 7})]
    assert open_pull(lab) == 7
    request = api.requests[0]
    assert api.sent() == [f"POST {PULLS}"]
    assert isinstance(request.data, bytes)
    assert json.loads(request.data) == {
        "source_branch": "agent/1",
        "target_branch": "main",
        "title": "Title",
        "description": "Body",
    }
    assert request.unredirected_hdrs["Private-token"] == TOKEN
    assert TOKEN not in str(request.headers) + request.full_url


@pytest.mark.parametrize(
    ("found", "number"),
    [
        ([entry(iid=3, source_project_id=2), entry()], 7),
        ([entry(iid=3, state="closed"), entry(state="locked")], 7),
        ([entry(iid=9, state="merged"), entry(state="closed")], 9),
        ([entry(source_project_id=2), entry(source_project_id=None)], None),
        ([entry(source_branch="agent/10")], None),
        ([], None),
    ],
    ids=["fork", "open-first", "newest", "only-forks", "other-branch", "none"],
)
def test_find_pull_counts_only_the_project_itself(
    api: FakeApi, lab: GitLab, found: list[Any], number: int | None
) -> None:
    api.answers = [(200, found)]
    assert lab.find_pull("agent/1") == number
    assert api.sent() == [SEARCH]


@pytest.mark.parametrize(
    "answer", [{"message": "x"}, ["x"], [entry(iid=None)], [entry(state="new")]]
)
def test_unusable_list_is_an_error(api: FakeApi, lab: GitLab, answer: Any) -> None:
    api.answers = [(200, answer)]
    with pytest.raises(RunError, match="not a list of PRs"):
        lab.find_pull("agent/1")


@pytest.mark.parametrize("status", [400, 401, 409, 422])
def test_creation_error_finds_the_open_one(
    api: FakeApi, lab: GitLab, status: int
) -> None:
    api.answers = [(status, {"message": "exists"}), (200, [entry()])]
    assert open_pull(lab) == 7
    assert api.sent() == [f"POST {PULLS}", SEARCH]


@pytest.mark.parametrize(
    "search",
    [
        (200, []),
        (200, [entry(state="closed")]),
        (200, [entry(source_project_id=2)]),
        (401, {"message": "401 Unauthorized"}),
        ConnectionResetError("the answer is lost"),
    ],
    ids=["none", "closed", "fork", "search-refused", "search-lost"],
)
def test_creation_error_without_an_open_one(
    api: FakeApi, lab: GitLab, search: tuple[int, Any] | Exception
) -> None:
    api.answers = [(422, {"message": {"base": ["No commits"]}}), search]
    with pytest.raises(RunError) as caught:
        open_pull(lab)
    assert str(caught.value) == (
        'GitLab POST merge_requests: status 422: {"base": ["No commits"]}'
    )
    assert api.sent() == [f"POST {PULLS}", SEARCH]


@pytest.mark.parametrize(
    ("state", "read"),
    [
        ("opened", "open"),
        ("locked", "open"),
        ("merged", "merged"),
        ("closed", "closed"),
    ],
)
def test_states(api: FakeApi, lab: GitLab, state: str, read: str) -> None:
    api.answers = [pull(state=state, description=None)]
    found = lab.pull(7)
    assert (found.state, found.head, found.base, found.body) == (
        read,
        COMMIT,
        "main",
        "",
    )
    assert api.sent() == [f"GET {PULLS}/7"]


@pytest.mark.parametrize(
    "answer",
    [pull(state="reopened"), pull(target_branch=None), pull(sha=5), (200, [])],
    ids=["state", "target", "commit", "list"],
)
def test_unusable_pull_is_an_error(
    api: FakeApi, lab: GitLab, answer: tuple[int, Any]
) -> None:
    api.answers = [answer]
    with pytest.raises(RunError, match="not a PR"):
        lab.pull(7)


def after_open(lab: GitLab) -> Pull:
    return lab.pull_after_open(7, COMMIT)


def after_push(lab: GitLab) -> Pull:
    return lab.pull_after_push(7, OLD)


@pytest.mark.parametrize("read", [after_open, after_push])
@pytest.mark.parametrize("first", [None, OLD], ids=["empty", "old"])
def test_late_commit_is_waited_for(
    api: FakeApi,
    lab: GitLab,
    sleeps: list[float],
    read: Callable[[GitLab], Pull],
    first: str | None,
) -> None:
    api.answers = [pull(sha=first), pull()]
    assert read(lab).head == COMMIT
    assert sleeps == [5]


@pytest.mark.parametrize("read", [after_open, after_push])
def test_no_commit_is_an_error_of_the_host(
    api: FakeApi,
    lab: GitLab,
    sleeps: list[float],
    read: Callable[[GitLab], Pull],
) -> None:
    api.answers = [pull(sha=None)] * 6
    with pytest.raises(RunError, match="shows no commit for PR #7"):
        read(lab)
    assert sleeps == [5] * 5


@pytest.mark.parametrize("read", [after_open, after_push])
def test_old_commit_stays(
    api: FakeApi,
    lab: GitLab,
    sleeps: list[float],
    read: Callable[[GitLab], Pull],
) -> None:
    api.answers = [pull(sha=OLD)] * 6
    assert read(lab).head == OLD
    assert len(sleeps) == 5


@pytest.mark.parametrize("read", [after_open, after_push])
def test_ended_pull_is_not_waited_for(
    api: FakeApi,
    lab: GitLab,
    sleeps: list[float],
    read: Callable[[GitLab], Pull],
) -> None:
    api.answers = [pull(state="closed", sha=OLD)]
    assert read(lab).state == "closed"
    assert sleeps == []


def test_edit_changes_only_the_description(api: FakeApi, lab: GitLab) -> None:
    api.answers = [pull(description="New")]
    assert lab.edit_pull(7, "New").body == "New"
    assert api.sent() == [f"PUT {PULLS}/7"]
    data = api.requests[0].data
    assert isinstance(data, bytes) and json.loads(data) == {"description": "New"}


def test_merge_sends_no_request(api: FakeApi, lab: GitLab) -> None:
    with pytest.raises(RunError, match="only the maintainer merges"):
        lab.merge(7, COMMIT, "T", "", base="main", base_sha=OLD, stop=lambda: False)
    assert api.requests == []


ISSUE = f"GET {SERVER}/api/v4/projects/group%2Fsubgroup%2Fname/issues/9"


def issue_answer(**change: Any) -> tuple[int, Any]:
    fields = {"title": "Secret title", "description": "Secret text", "state": "opened"}
    return 200, fields | {"confidential": False, "user_notes_count": 0} | change


@pytest.mark.parametrize(
    ("change", "issue"),
    [
        ({}, Issue("Secret title", "Secret text", False, False, 0)),
        (
            {"description": "One\r\n\r\nTwo", "user_notes_count": 3},
            Issue("Secret title", "One\n\nTwo", False, False, 3),
        ),
        ({"description": None}, Issue("Secret title", "", False, False, 0)),
        ({"state": "closed"}, Issue("Secret title", "Secret text", True, False, 0)),
        # An incident or a task of GitLab is taken like an issue.
        (
            {"issue_type": "incident"},
            Issue("Secret title", "Secret text", False, False, 0),
        ),
    ],
    ids=["open", "line-ends", "no-text", "closed", "incident"],
)
def test_issue(api: FakeApi, lab: GitLab, change: dict[str, Any], issue: Issue) -> None:
    api.answers = [issue_answer(**change)]
    assert lab.issue(9) == issue
    assert api.sent() == [ISSUE]


def refused_issue(api: FakeApi, lab: GitLab, answer: tuple[int, Any]) -> str:
    api.answers = [answer]
    with pytest.raises(RunError) as caught:
        lab.issue(9)
    assert api.sent() == [ISSUE]
    return str(caught.value)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"confidential": True}, "the issue #9 is confidential."),
        ({"confidential": True, "state": "closed"}, "the issue #9 is confidential."),
        ({"confidential": None}, "does not say clearly"),
        ({"confidential": "false"}, "does not say clearly"),
        ({"confidential": 0}, "does not say clearly"),
    ],
    ids=["true", "true-closed", "null", "text", "zero"],
)
def test_issue_that_may_be_confidential_is_refused(
    api: FakeApi, lab: GitLab, change: dict[str, Any], reason: str
) -> None:
    message = refused_issue(api, lab, issue_answer(**change))
    assert reason in message and "more people can read it" in message
    assert "Secret" not in message


def test_issue_without_the_field_confidential_is_refused(
    api: FakeApi, lab: GitLab
) -> None:
    status, fields = issue_answer()
    del fields["confidential"]
    message = refused_issue(api, lab, (status, fields))
    assert "does not say clearly that the issue #9 is not confidential" in message
    assert "Secret" not in message


@pytest.mark.parametrize(
    "answer",
    [
        (200, ["Secret"]),
        issue_answer(state="reopened"),
        issue_answer(title=None),
        issue_answer(user_notes_count=None),
        (200, {"title": "Secret", "state": "opened", "confidential": False}),
    ],
    ids=["list", "state", "title", "comments", "missing-fields"],
)
def test_unusable_issue_is_an_error(
    api: FakeApi, lab: GitLab, answer: tuple[int, Any]
) -> None:
    message = refused_issue(api, lab, answer)
    assert message == "GitLab GET issues/9: the answer is not an issue"


def test_issue_status_404_has_two_possible_causes(api: FakeApi, lab: GitLab) -> None:
    answer = (404, {"message": "404 Issue Not Found"})
    assert refused_issue(api, lab, answer) == (
        "GitLab does not give the issue #9. Status 404 can mean that the issue does "
        "not exist or that the token may not read it. "
        "GitLab GET issues/9: status 404: 404 Issue Not Found"
    )


@pytest.mark.parametrize("status", [301, 401, 403, 500])
def test_issue_status_says_no_more_than_it_shows(
    api: FakeApi, lab: GitLab, status: int
) -> None:
    message = refused_issue(api, lab, (status, {"message": f"words {TOKEN}"}))
    assert message == f"GitLab GET issues/9: status {status}: words ***"


@pytest.mark.parametrize(
    ("title", "sent"),
    [
        ("Closing #1", "Closing (#1)"),
        ("fixing:  issue   #2", "fixing:  issue   (#2)"),
        ("Implements issues group/sub/name#3", "Implements issues (group/sub/name#3)"),
        ("resolving GL-4", "resolving (GL-4)"),
        (f"implement {SERVER}/a/-/issues/5", f"implement ({SERVER}/a/-/issues/5)"),
        ("fix #1fix #2", "fix (#1)fix (#2)"),
        ("Count #6 again", "Count #6 again"),
    ],
)
def test_title_closes_no_issue(
    api: FakeApi, lab: GitLab, title: str, sent: str
) -> None:
    assert _title(title) == sent
    api.answers = [(201, {"iid": 7})]
    open_pull(lab, title)
    data = api.requests[0].data
    assert isinstance(data, bytes) and json.loads(data)["title"] == sent


def test_redirect_does_not_get_the_token(api: FakeApi, lab: GitLab) -> None:
    api.answers = [(301, b"")]
    with pytest.raises(RunError, match="status 301"):
        lab.pull(7)
    assert api.sent() == [f"GET {PULLS}/7"]


@pytest.mark.parametrize(
    "answer",
    [
        (401, {"message": f"bad {TOKEN} {LOGIN}"}),
        (400, {"error": [f"{'y' * 490}{TOKEN}"]}),
        OSError(f"proxy saw {TOKEN} {LOGIN}"),
        (200, f"{TOKEN} is not JSON".encode()),
    ],
    ids=["message", "cut", "connection", "not-json"],
)
def test_error_does_not_show_the_token(
    api: FakeApi, lab: GitLab, answer: tuple[int, Any] | Exception
) -> None:
    api.answers = [answer]
    with pytest.raises(RunError) as caught:
        lab.pull(7)
    assert TOKEN[:8] not in str(caught.value)
    assert LOGIN not in str(caught.value)
    # The original error would show it in a traceback.
    assert caught.value.__suppress_context__


def spy_on_git(
    monkeypatch: pytest.MonkeyPatch, error: str | None = None
) -> list[tuple[tuple[str, ...], dict[str, str]]]:
    """Run no git. Collect each command with its environment, and fail with error."""
    seen: list[tuple[tuple[str, ...], dict[str, str]]] = []

    def spy(*command: str, env: dict[str, str], unset: tuple[str, ...]) -> str:
        seen.append((command, env))
        if error:
            raise RunError(error)
        return COMMIT

    monkeypatch.setattr(git_remote, "call", spy)
    return seen


def setting(env: dict[str, str], key: str, url: str, repo: Path) -> str:
    """What git uses for this URL, also against the settings of the repository."""
    command = ["git", "-C", str(repo), "config", "--get-urlmatch", key, url]
    done = subprocess.run(
        command, capture_output=True, text=True, env=os.environ | env, check=False
    )
    return done.stdout.strip()


def test_git_gets_the_token_only_for_the_project(
    lab: GitLab, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    # The settings of the clone must not win.
    for key, value in [
        ("http.sslVerify", "false"),
        (f"http.{GIT_URL}.sslVerify", "false"),
        (f"http.{GIT_URL}.followRedirects", "true"),
    ]:
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
    seen = spy_on_git(monkeypatch)
    lab.fetch(tmp_path, "main", REF)
    command, env = seen[0]

    assert GIT_URL in command
    assert TOKEN not in " ".join(command) and LOGIN not in " ".join(command)
    header = setting(env, "http.extraHeader", GIT_URL, tmp_path)
    assert header == f"Authorization: Basic {LOGIN}"
    for other in (f"{SERVER}/group/other.git", "https://gitlab.example.com/x"):
        assert setting(env, "http.extraHeader", other, tmp_path) == ""
    assert setting(env, "http.followRedirects", GIT_URL, tmp_path) == "false"
    assert setting(env, "http.sslVerify", GIT_URL, tmp_path) == "true"
    assert "push.pushOption" in env.values()
    assert "GIT_SSL_CAINFO" not in env


def test_variable_that_switches_the_check_off_does_not_reach_git(
    lab: GitLab, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real env, which prints what git would get."""
    monkeypatch.setenv("GIT_SSL_NO_VERIFY", "")
    shown: list[str] = []

    def spy(*command: str, env: dict[str, str], unset: tuple[str, ...]) -> str:
        shown.append(call("env", env=env, unset=unset))
        return COMMIT

    monkeypatch.setattr(git_remote, "call", spy)
    lab.fetch(tmp_path, "main", REF)
    assert "GIT_SSL_NO_VERIFY" not in shown[0]


class GitServer(BaseHTTPRequestHandler):
    """Sends every request on to another path."""

    seen: ClassVar[list[tuple[str, str | None]]] = []

    def do_GET(self) -> None:
        self.seen.append((self.path, self.headers["Authorization"]))
        self.send_response(301 if self.path.startswith("/x.git") else 404)
        self.send_header("Location", f"/moved{self.path}")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def git_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    GitServer.seen.clear()
    server = HTTPServer(("127.0.0.1", 0), GitServer)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/x.git"
    server.shutdown()
    thread.join()
    server.server_close()


def test_variables_of_the_maintainer_do_not_beat_the_safeguards(
    git_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real git. It gets these variables, for example below `git -c`."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    logs = [tmp_path / name for name in ("event", "plain", "perf", "curl")]
    for name, value in {
        "GIT_CONFIG_PARAMETERS": f"'http.{git_url}.followRedirects'='true'",
        "GIT_TRACE2_EVENT": str(logs[0]),
        "GIT_TRACE2": str(logs[1]),
        "GIT_TRACE2_PERF": str(logs[2]),
        "GIT_TRACE2_CONFIG_PARAMS": "http.*",
        "GIT_TRACE2_ENV_VARS": "GIT_CONFIG_VALUE_0",
        "GIT_TRACE_CURL": str(logs[3]),
        "GIT_TRACE_REDACT": "0",
        "GIT_CURL_VERBOSE": "1",
    }.items():
        monkeypatch.setenv(name, value)
    lab = GitLab(SERVER, PROJECT, TOKEN, remote=git_url)

    with pytest.raises(RunError) as caught:
        lab.fetch(tmp_path, "main", REF)

    assert GitServer.seen and all(
        path.startswith("/x.git/") and header == f"Basic {LOGIN}"
        for path, header in GitServer.seen
    )
    assert [log for log in logs if log.exists()] == []
    assert LOGIN not in str(caught.value)


def test_branch_tip_is_of_exactly_this_branch(
    lab: GitLab, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = f"{OLD}\trefs/heads/x/refs/heads/agent/1\n{COMMIT}\trefs/heads/agent/1"

    def spy(*command: str, env: dict[str, str], unset: tuple[str, ...]) -> str:
        return listed

    monkeypatch.setattr(git_remote, "call", spy)
    assert lab.branch_tip(tmp_path, "agent/1") == COMMIT
    assert lab.branch_tip(tmp_path, "agent/2") is None


@pytest.mark.parametrize(
    ("source", "branch"),
    [
        ({}, "agent/1"),
        ({"source_project_id": 2}, ""),
        ({"source_project_id": None}, ""),
    ],
    ids=["own", "fork", "deleted-fork"],
)
def test_pull_says_from_which_branch_of_the_project_it_comes(
    api: FakeApi, lab: GitLab, source: dict[str, Any], branch: str
) -> None:
    fields = {"source_branch": "agent/1", "source_project_id": 1}
    api.answers = [pull(**fields | {"target_project_id": 1} | source)]
    assert lab.pull(7).branch == branch


def test_ca_file_counts_for_git_and_for_the_api(
    api: FakeApi, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contexts: list[ssl.SSLContext] = []
    opener = gitlab._opener

    def spy(context: ssl.SSLContext) -> urllib.request.OpenerDirector:
        contexts.append(context)
        return opener(context)

    monkeypatch.setattr(gitlab, "_opener", spy)
    seen = spy_on_git(monkeypatch)
    lab = GitLab(SERVER, PROJECT, TOKEN, CA_FILE)
    lab.fetch(tmp_path, "main", REF)
    api.answers = [pull()]
    lab.pull(7)

    assert seen[0][1]["GIT_SSL_CAINFO"] == str(CA_FILE)
    context = contexts[0]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    (trusted,) = context.get_ca_certs()
    assert "commiteam test authority" in str(trusted["subject"])


@pytest.mark.parametrize("text", [None, "", "not a certificate"])
def test_unusable_ca_file_is_named(
    api: FakeApi, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str | None
) -> None:
    ca_file = tmp_path / "company.pem"
    if text is not None:
        ca_file.write_text(text)
    seen = spy_on_git(monkeypatch)
    lab = GitLab(SERVER, PROJECT, TOKEN, ca_file)
    for use in (
        lambda: lab.fetch(tmp_path, "main", REF),
        lambda: lab.push(tmp_path, COMMIT, "agent/1"),
        lambda: lab.pull(7),
    ):
        with pytest.raises(RunError) as caught:
            use()
        assert str(caught.value).startswith(f"cannot use gitlab.ca_file {ca_file}: ")
    assert (seen, api.requests) == ([], [])


def test_server_that_the_ca_file_does_not_cover_names_it(
    api: FakeApi, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spy_on_git(monkeypatch, "git: SSL certificate problem: unable to get local issuer")
    lab = GitLab(SERVER, PROJECT, TOKEN, CA_FILE)
    api.answers = [urllib.error.URLError(ssl.SSLCertVerificationError("unknown CA"))]
    named = f"the server is not trusted with gitlab.ca_file {CA_FILE}: "
    for use in (lambda: lab.fetch(tmp_path, "main", REF), lambda: lab.pull(7)):
        with pytest.raises(RunError) as caught:
            use()
        assert str(caught.value).startswith(named)
