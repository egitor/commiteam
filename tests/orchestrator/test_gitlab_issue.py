"""Whole loop: tasks from a GitLab issue (issue.py, __main__.py, gitlab.py).

The commands use the real adapter for GitLab. Only the transport is fake.
"""

import io
import json
import urllib.request
from http.client import HTTPMessage
from typing import Any
from urllib.response import addinfourl

import pytest

from commiteam.orchestrator import store as store_module

from .world import NO_SHARES, Output, World, say, use_gitlab, use_token

ISSUE = "https://gitlab.example.com/api/v4/projects/group%2Fname/issues/9"


class FakeIssue:
    """GitLab with the one issue 9, which is open."""

    def __init__(self) -> None:
        self.status = 200
        self.answer: dict[str, Any] = {
            "title": "Add zero",
            "description": "Support zero.",
            "state": "opened",
            "confidential": False,
            "user_notes_count": 0,
        }
        self.failure: Exception | None = None
        self.sent: list[str] = []

    def https_open(self, req: urllib.request.Request) -> Any:
        self.sent.append(f"{req.get_method()} {req.full_url}")
        if self.failure:
            raise self.failure
        data = io.BytesIO(json.dumps(self.answer).encode())
        response: Any = addinfourl(data, HTTPMessage(), req.full_url, self.status)
        response.msg = "some reason"
        return response


class NoStdin(io.StringIO):
    def read(self, size: int | None = -1) -> str:
        raise AssertionError("stdin must not be read")


@pytest.fixture
def lab(world: World, monkeypatch: pytest.MonkeyPatch) -> FakeIssue:
    use_gitlab(world)
    use_token(monkeypatch)
    monkeypatch.setattr("sys.stdin", NoStdin())
    lab = FakeIssue()
    monkeypatch.setattr(
        urllib.request.HTTPSHandler, "https_open", lambda _, req: lab.https_open(req)
    )
    return lab


@pytest.mark.parametrize(
    ("comments", "note"),
    [
        (0, ""),
        (1, "Issue #9 has 1 comment. It is not in the task.\n"),
        (3, "Issue #9 has 3 comments. They are not in the task.\n"),
    ],
)
def test_task_from_an_issue(
    world: World, lab: FakeIssue, output: Output, comments: int, note: str
) -> None:
    lab.answer["user_notes_count"] = comments
    assert output("add", "--issue", "9") == (0, "1\n", note)
    task = world.task()
    assert (task.title, task.text, task.issue) == ("Add zero", "Support zero.", 9)
    assert lab.sent == [f"GET {ISSUE}"]
    assert output("status")[1] == (
        f"{NO_SHARES}1 | analyze | failed attempts 0 | Add zero | Issue #9\n"
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"state": "closed"}, "the issue #9 is closed."),
        ({"state": "closed", "description": None}, "the issue #9 is closed."),
        ({"description": None}, "the issue #9 has no text."),
        ({"description": ""}, "the issue #9 has no text."),
        ({"description": " \r\n"}, "the issue #9 has no text."),
    ],
    ids=["closed", "closed-empty", "null", "empty", "whitespace"],
)
def test_issue_that_is_refused_adds_nothing(
    world: World,
    lab: FakeIssue,
    output: Output,
    change: dict[str, Any],
    reason: str,
) -> None:
    lab.answer |= {"user_notes_count": 2} | change
    assert output("add", "--issue", "9") == (1, "", f"Error: {reason}\n")
    assert world.store.tasks() == []


@pytest.mark.parametrize(
    ("status", "change", "failure", "reason"),
    [
        (200, {"confidential": True}, None, "the issue #9 is confidential."),
        (200, {"confidential": None}, None, "does not say clearly"),
        (404, {}, None, "Status 404 can mean"),
        (500, {}, None, "status 500"),
        (200, {}, ConnectionResetError("no answer"), "no answer"),
    ],
    ids=["confidential", "unclear", "not-found", "server", "connection"],
)
def test_issue_can_be_added_after_a_failure(
    world: World,
    lab: FakeIssue,
    output: Output,
    status: int,
    change: dict[str, Any],
    failure: Exception | None,
    reason: str,
) -> None:
    good = dict(lab.answer)
    lab.status, lab.failure = status, failure
    lab.answer |= {"user_notes_count": 2} | change
    code, out, err = output("add", "--issue", "9")
    assert (code, out) == (1, "")
    assert err.startswith("Error: ") and reason in err and err.count("\n") == 1
    assert "Add zero" not in err and "Support zero." not in err
    assert world.store.tasks() == []

    lab.status, lab.failure, lab.answer = 200, None, good
    assert output("add", "--issue", "9") == (0, "1\n", "")


@pytest.mark.parametrize("earlier", ["--issue", "--closes"])
def test_issue_of_an_unfinished_task_is_refused(
    world: World,
    lab: FakeIssue,
    output: Output,
    monkeypatch: pytest.MonkeyPatch,
    earlier: str,
) -> None:
    if earlier == "--issue":
        assert output("add", "--issue", "9")[0] == 0
    else:
        say(monkeypatch, "Own text.")
        assert output("add", "Part", "--closes", "9")[0] == 0
        monkeypatch.setattr("sys.stdin", NoStdin())
    tasks = world.store.tasks()
    assert output("add", "--issue", "9") == (
        1,
        "",
        "Error: task 1 is not finished and closes the issue #9 already\n",
    )
    assert world.store.tasks() == tasks

    world.cancel()
    assert output("add", "--issue", "9") == (0, "2\n", "")


def crash(*args: object, **kwargs: object) -> None:
    raise RuntimeError("crash")


def test_crash_before_the_task_is_saved(
    world: World,
    lab: FakeIssue,
    output: Output,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as patch:
        # After the insert of the task and before the commit.
        patch.setattr(store_module, "_record", crash)
        with pytest.raises(RuntimeError, match="crash"):
            output("add", "--issue", "9")
    assert world.store.tasks() == []
    assert output("add", "--issue", "9") == (0, "1\n", "")


def test_crash_before_the_id_is_shown(
    world: World,
    lab: FakeIssue,
    output: Output,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr("commiteam.orchestrator.__main__.print", crash, raising=False)
        with pytest.raises(RuntimeError, match="crash"):
            output("add", "--issue", "9")
    code, out, err = output("add", "--issue", "9")
    assert (code, out) == (1, "") and "task 1 is not finished" in err
    assert [task.title for task in world.store.tasks()] == ["Add zero"]
    assert [event.cause for event in world.store.timeline(1)] == ["added"]


def test_task_from_an_issue_takes_the_other_options(
    world: World, lab: FakeIssue, output: Output
) -> None:
    world.add()
    first = world.task(1)
    code, out, err = output("add", "--issue", "9", "--after", "7")
    assert (code, out) == (1, "") and "there is no task 7" in err
    assert world.store.tasks() == [first]

    args = ("--after", "1", "--issue", "9", "--allow-protected")
    assert output("add", *args) == (0, "2\n", "")
    task = world.task(2)
    assert (task.waits_for, task.allow_protected, task.issue) == (1, True, 9)
    assert world.task(1) == first


@pytest.mark.parametrize(
    "args",
    [["--issue", "0"], ["--issue", "9", "--closes", "9"], ["Title", "--issue", "9"]],
)
def test_arguments_that_are_refused_before_gitlab(
    world: World,
    lab: FakeIssue,
    output: Output,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
) -> None:
    monkeypatch.setattr("commiteam.orchestrator.__main__.TokenCommand", crash)
    code, out, err = output("add", *args)
    assert (code, out) == (1, "") and err.startswith("Error: ")
    assert lab.sent == [] and world.store.tasks() == []
