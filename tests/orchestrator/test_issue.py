"""Whole loop: tasks from a GitHub issue (issue.py, __main__.py, github.py)."""

import io
import json
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from http.client import HTTPMessage
from typing import Any
from urllib.response import addinfourl

import pytest

from commiteam.orchestrator import github as github_module
from commiteam.orchestrator.git_host import Issue
from commiteam.orchestrator.store import (
    MAX_NUMBER,
)
from commiteam.orchestrator.token_command import TokenCommand

from .world import (
    APPROVE,
    CLOSING,
    DESIGN,
    NO_SHARES,
    SPEC,
    Output,
    World,
    outside_blocks,
    read_input,
    say,
    use_github,
    use_token,
)


@pytest.mark.parametrize("reviewer", ["reviewer", None])
def test_linked_task_closes_its_issue(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    reviewer: str | None,
) -> None:
    world.save_config(reviewer=reviewer)
    world.restart()
    monkeypatch.setattr("sys.stdin", io.StringIO("Support zero."))
    assert command("add", "Add zero", "--closes", "9") == (0, "1\n")
    assert command("status") == (
        0,
        f"{NO_SHARES}1 | analyze | failed attempts 0 | Add zero | Issue #9\n",
    )

    world.agents.plan()
    if reviewer:
        world.agents.good()
        world.steps(6)
        assert world.task().state == "merged"
    else:
        world.agents.add("engineer")
        world.agents.add("check")
        world.steps(5)
        assert world.task().state == "waits_merge"
        code, status = command("status")
        assert code == 0 and status.endswith(" | Issue #9 | PR #1\n")
    body = world.github.pulls[1]["body"]
    assert [line for line in outside_blocks(body) if CLOSING.search(line)] == [
        "Closes #9"
    ]


def github_issue(**change: Any) -> Issue:
    issue = Issue("Add zero", "Support zero.", False, False, 0)
    return replace(issue, **change)


class NoStdin(io.StringIO):
    def read(self, size: int | None = -1) -> str:
        raise AssertionError("stdin must not be read")


@pytest.fixture
def issues(world: World, monkeypatch: pytest.MonkeyPatch) -> dict[int, Issue]:
    """The issues of the fake GitHub. Issue 9 is open. Nothing may read stdin."""
    use_github(world, monkeypatch)
    monkeypatch.setattr("sys.stdin", NoStdin())
    world.github.issues[9] = github_issue()
    return world.github.issues


@pytest.mark.parametrize(
    ("comments", "note"),
    [(0, ""), (2, "Issue #9 has 2 comments. They are not in the task.\n")],
)
def test_task_from_an_issue(
    world: World,
    issues: dict[int, Issue],
    output: Output,
    comments: int,
    note: str,
) -> None:
    issues[9] = github_issue(comments=comments)
    assert output("add", "--issue", "9") == (0, "1\n", note)
    task = world.task()
    assert (task.title, task.text, task.issue) == ("Add zero", "Support zero.", 9)
    assert not task.allow_protected and task.waits_for is None
    assert output("status")[1] == (
        f"{NO_SHARES}1 | analyze | failed attempts 0 | Add zero | Issue #9\n"
    )


def test_task_from_an_issue_keeps_its_text_and_closes_it(
    world: World, issues: dict[int, Issue], output: Output
) -> None:
    assert output("add", "--issue", "9") == (0, "1\n", "")
    issues[9] = github_issue(title="New title", text="New text", closed=True)
    world.agents.plan()
    world.agents.good()
    world.steps(6)
    task = world.task()
    assert (task.state, task.title, task.text) == (
        "merged",
        "Add zero",
        "Support zero.",
    )
    body = world.github.pulls[1]["body"]
    assert [line for line in outside_blocks(body) if CLOSING.search(line)] == [
        "Closes #9"
    ]
    assert world.github.issue_reads == [9]


def closing_lines(body: str) -> list[str]:
    return [line for line in outside_blocks(body) if CLOSING.search(line)]


def test_title_of_an_issue_closes_no_other_issue(
    world: World, issues: dict[int, Issue], output: Output
) -> None:
    title = "Fixes #42: the total is wrong"
    issues[9] = github_issue(title=title)
    assert output("add", "--issue", "9") == (0, "1\n", "")
    world.agents.plan()
    world.agents.good()
    world.steps(6)

    task = world.task()
    assert (task.state, task.title) == ("merged", title)
    sent = "Fixes (#42): the total is wrong"
    assert world.github.pulls[1]["title"] == sent
    assert [merged for _, _, merged in world.github.merges] == [f"{sent} (#1)"]
    assert closing_lines(world.github.pulls[1]["body"]) == ["Closes #9"]
    _, prompt, _ = world.agents.calls[0]
    assert read_input(prompt)[0][2] == f"{title}\n\nSupport zero."


@pytest.mark.parametrize(
    ("closes", "lines"),
    [(["--closes", "9"], ["Closes #9"]), ([], [])],
    ids=["linked", "unlinked"],
)
def test_title_given_by_hand_closes_no_issue(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    closes: list[str],
    lines: list[str],
) -> None:
    say(monkeypatch, "Support zero.")
    assert command("add", "Fixes #42", *closes) == (0, "1\n")
    world.agents.plan()
    world.agents.good()
    world.steps(6)

    assert world.github.pulls[1]["title"] == "Fixes (#42)"
    assert [merged for _, _, merged in world.github.merges] == ["Fixes (#42) (#1)"]
    assert closing_lines(world.github.pulls[1]["body"]) == lines


def test_task_from_an_issue_takes_the_other_options(
    world: World, issues: dict[int, Issue], output: Output
) -> None:
    world.add()
    code, out, err = output("add", "--issue", "9", "--after", "7")
    assert (code, out) == (1, "") and "there is no task 7" in err
    assert len(world.store.tasks()) == 1

    args = ("--after", "1", "--issue", "9", "--allow-protected")
    assert output("add", *args) == (0, "2\n", "")
    task = world.task(2)
    assert (task.waits_for, task.allow_protected, task.issue) == (1, True, 9)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"closed": True}, "the issue #9 is closed."),
        ({"is_pull": True}, "#9 is a pull request, not an issue."),
        ({"is_pull": True, "closed": True}, "#9 is a pull request, not an issue."),
        ({"text": ""}, "the issue #9 has no text."),
        ({"text": " \n"}, "the issue #9 has no text."),
    ],
    ids=["closed", "pull", "closed-pull", "empty", "whitespace"],
)
def test_issue_that_is_refused_adds_nothing(
    world: World,
    issues: dict[int, Issue],
    output: Output,
    change: dict[str, Any],
    reason: str,
) -> None:
    issues[9] = github_issue(comments=2, **change)
    assert output("add", "--issue", "9") == (1, "", f"Error: {reason}\n")
    assert world.store.tasks() == []


def github_answers(
    monkeypatch: pytest.MonkeyPatch, status: int, answer: dict[str, Any]
) -> None:
    """The commands use the real GitHub adapter, and each request gets this answer."""

    class Answer(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> Any:
            data = io.BytesIO(json.dumps(answer).encode())
            response: Any = addinfourl(data, HTTPMessage(), req.full_url, status)
            response.msg = "some reason"
            return response

    opener = urllib.request.build_opener(github_module._NoRedirect, Answer)
    monkeypatch.setattr(github_module, "_opener", opener)
    monkeypatch.setattr("sys.stdin", NoStdin())
    use_token(monkeypatch)


def test_issue_from_the_web_page_is_added(
    world: World, output: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    fields = {"title": "Add zero", "state": "open", "comments": 0}
    github_answers(monkeypatch, 200, fields | {"body": "Support zero.\r\n\r\nNow."})
    assert output("add", "--issue", "9") == (0, "1\n", "")
    task = world.task()
    assert (task.title, task.text, task.issue) == (
        "Add zero",
        "Support zero.\n\nNow.",
        9,
    )


@pytest.mark.parametrize("status", [301, 403, 404, 410])
def test_status_of_github_reaches_the_owner(
    world: World,
    output: Output,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
) -> None:
    github_answers(monkeypatch, status, {"message": "words of GitHub"})
    code, out, err = output("add", "--issue", "9")
    assert (code, out) == (1, "")
    assert err.startswith("Error: ") and err.count("\n") == 1
    assert f"status {status}: words of GitHub" in err
    assert ('"Issues: Read"' in err) == (status in (403, 404))
    assert world.store.tasks() == []


@pytest.mark.parametrize("failure", ["token", "network"])
def test_issue_can_be_added_after_a_failure(
    world: World,
    issues: dict[int, Issue],
    output: Output,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    with monkeypatch.context() as patch:
        if failure == "token":
            # The configuration has the command "false".
            patch.setattr("commiteam.orchestrator.__main__.TokenCommand", TokenCommand)
        else:
            world.github.fail = "issue"
        code, out, err = output("add", "--issue", "9")
    assert (code, out) == (1, "")
    assert err.startswith("Error: ") and err.count("\n") == 1
    assert "Issues: Read" not in err
    assert world.store.tasks() == []

    world.github.fail = ""
    assert output("add", "--issue", "9") == (0, "1\n", "")


@pytest.mark.parametrize("earlier", ["--issue", "--closes"])
@pytest.mark.parametrize("state", ["analyze", "needs_owner", "waits_merge"])
def test_issue_of_an_unfinished_task_is_refused(
    world: World,
    issues: dict[int, Issue],
    output: Output,
    monkeypatch: pytest.MonkeyPatch,
    earlier: str,
    state: str,
) -> None:
    if earlier == "--issue":
        assert output("add", "--issue", "9")[0] == 0
    else:
        say(monkeypatch, "Own text.")
        assert output("add", "Part", "--closes", "9")[0] == 0
        monkeypatch.setattr("sys.stdin", NoStdin())
    assert world.store.update(world.task(), state=state)
    tasks = world.store.tasks()
    assert output("add", "--issue", "9") == (
        1,
        "",
        "Error: task 1 is not finished and closes the issue #9 already\n",
    )
    assert world.store.tasks() == tasks

    world.cancel()
    assert output("add", "--issue", "9") == (0, "2\n", "")


def test_task_saved_while_the_issue_is_read_wins(
    world: World, issues: dict[int, Issue], output: Output
) -> None:
    world.github.during_issue = lambda: world.store.add("Other", "Text", issue=9)
    code, out, err = output("add", "--issue", "9")
    assert (code, out) == (1, "") and "task 1 is not finished" in err
    assert [task.title for task in world.store.tasks()] == ["Other"]


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (["Title", "--issue", "9"], "not both"),
        ([], "give a title"),
        (["--closes", "9"], "give a title"),
        (["--issue", "9", "--closes", "9"], "do not give --closes"),
        (["--issue", "9", "--closes", "8"], "do not give --closes"),
        (["--issue", "9", "--issue", "8"], "Give --issue once"),
        (["--issue", "0"], "from 1 to"),
        (["--issue", str(MAX_NUMBER + 1)], "from 1 to"),
    ],
)
def test_arguments_that_are_refused_before_github(
    world: World,
    output: Output,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    reason: str,
) -> None:
    monkeypatch.setattr("sys.stdin", NoStdin())
    forbid_github(monkeypatch)
    code, out, err = output("add", *args)
    assert (code, out) == (1, "")
    assert err.startswith("Error: ") and reason in err
    assert world.store.tasks() == []


@pytest.mark.parametrize("number", ["abc", "-1", "#5"])
def test_issue_that_is_not_a_number(
    world: World, output: Output, capsys: pytest.CaptureFixture[str], number: str
) -> None:
    with pytest.raises(SystemExit) as stopped:
        output("add", f"--issue={number}")
    assert stopped.value.code == 2
    assert "not an issue number" in capsys.readouterr().err
    assert world.store.tasks() == []


def forbid_github(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object) -> None:
        raise AssertionError("the command must not need GitHub")

    for name in ("TokenCommand", "GitHub"):
        monkeypatch.setattr(f"commiteam.orchestrator.__main__.{name}", forbidden)


@pytest.mark.parametrize(
    "args",
    [["Add zero", "--closes", "9"], ["--closes", "9", "--", "Add zero"]],
)
def test_task_with_a_title_needs_no_github(
    world: World,
    output: Output,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
) -> None:
    forbid_github(monkeypatch)
    for number in (1, 2):
        say(monkeypatch, "Support zero.")
        assert output("add", *args) == (0, f"{number}\n", "")
    task = world.task(2)
    assert (task.title, task.text, task.issue) == ("Add zero", "Support zero.", 9)


def test_unlinked_task_has_no_closing_line(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_text = "Closes #5\nFixes #6"
    monkeypatch.setattr("sys.stdin", io.StringIO(task_text))
    assert command("add", "Add zero") == (0, "1\n")
    assert command("status") == (
        0,
        f"{NO_SHARES}1 | analyze | failed attempts 0 | Add zero\n",
    )

    spec, design = "Close #10", "Fix #11"
    author, review = "Resolves #7", "Resolve #8"
    world.agents.add("analyst", summary=json.dumps(json.loads(SPEC) | {"spec": spec}))
    world.agents.add(
        "architect", summary=json.dumps(json.loads(DESIGN) | {"design": design})
    )
    world.agents.add("engineer", summary=author)
    world.agents.add("check")
    world.agents.add(
        "reviewer", summary=json.dumps(json.loads(APPROVE) | {"summary": review})
    )
    world.steps(6)

    body = world.github.pulls[1]["body"]
    assert all(text in body for text in (task_text, spec, design, author, review))
    assert not any(CLOSING.search(line) for line in outside_blocks(body))


@pytest.mark.parametrize("values", [[], ["#9"], ["+9"], ["1_0"], ["٩"], [" 9"], ["-1"]])
def test_bad_closes_is_refused(
    world: World,
    command: Callable[..., tuple[int, str]],
    capsys: pytest.CaptureFixture[str],
    values: list[str],
) -> None:
    with pytest.raises(SystemExit) as error:
        command("add", "Add zero", "--closes", *values)
    assert error.value.code == 2
    assert "argument --closes:" in capsys.readouterr().err
    assert world.store.tasks() == []


@pytest.mark.parametrize("value", ["0", "9223372036854775808"])
def test_closes_out_of_range_is_refused(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("Support zero."))
    code, text = command("add", "Add zero", "--closes", value)
    assert code == 1 and text.startswith("Error: an issue number must be from 1 to ")
    assert world.store.tasks() == []
