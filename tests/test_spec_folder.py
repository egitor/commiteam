"""Does a result of the engineer count? The decision with plain values, and which
facts the platform reads for it."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from commiteam.orchestrator import git, git_tree
from commiteam.orchestrator.spec_folder import (
    Content,
    folder_path,
    read_result_finding,
    result_finding,
)
from commiteam.orchestrator.store import Task
from commiteam.runner.process import RunError

FOLDER = "docs/spec/a"
NO_CHANGE = (
    f"The branch has no change against the base commit outside {FOLDER}, which the "
    "platform writes.\n"
)
ONLY_FOLDER = f"The run changed nothing outside {FOLDER}, which the platform writes.\n"
BASE = Content(tree="base tree", work="base work")


def blocked_text(path: str) -> str:
    return (
        f"`{path}` is not a folder in the result, so the platform cannot write the "
        "specification and the design there.\n"
    )


@pytest.mark.parametrize("others", [None, Content("tree", "work")])
def test_a_blocked_folder_is_refused_first(others: Content | None) -> None:
    output = Content("tree", "work", blocked="docs/spec")
    finding = result_finding(FOLDER, output, others, others)
    assert finding == blocked_text("docs/spec")


@pytest.mark.parametrize(
    "start",
    [Content("start tree", BASE.work), Content("start tree", "earlier work")],
    ids=["only the folder changed", "work taken back"],
)
def test_no_change_against_the_base_with_a_folder(start: Content) -> None:
    output = Content("output tree", BASE.work)
    assert result_finding(FOLDER, output, BASE, start) == NO_CHANGE


def test_no_change_against_the_base_without_a_folder() -> None:
    output = Content(BASE.tree, BASE.work)
    assert result_finding(None, output, BASE) == (
        "The branch has no change against the base commit.\n"
    )


def test_only_the_folder_changed_since_the_start() -> None:
    start = Content("start tree", "earlier work")
    output = Content("output tree", "earlier work")
    assert result_finding(FOLDER, output, BASE, start) == ONLY_FOLDER


@pytest.mark.parametrize(
    ("folder", "output", "start"),
    [
        # With a folder, the full tree can have an edit of the folder too.
        (FOLDER, Content("output tree", "new work"), Content("start tree", "old work")),
        (None, Content("new work", "new work"), Content("old work", "old work")),
        # A run without any change failed before, so this rule does not refuse it.
        (FOLDER, Content("same tree", "old work"), Content("same tree", "old work")),
    ],
    ids=["with a folder", "without a folder", "nothing changed since the start"],
)
def test_result_that_counts(
    folder: str | None, output: Content, start: Content
) -> None:
    assert result_finding(folder, output, BASE, start) is None


def task(spec: str | None = "Zero is valid.") -> Task:
    return Task.model_construct(
        id=1,
        title="Add zero",
        spec=spec,
        design=None,
        created_at=datetime(2026, 12, 14, 9, 0, tzinfo=UTC),
    )


def place(work: str, tree: str = "") -> git_tree.Place:
    """The place of a folder that is not there. work: what the one file has."""
    path = folder_path(task())
    assert path is not None
    names = tuple(path.split("/"))
    entries = {b"a.py": f"100644 blob {work * 40}".encode()}
    top = ((tree or work) * 40, entries)
    return git_tree.Place(top[0], names, (top, (None, {}), (None, {})))


def blocked_place() -> git_tree.Place:
    made = place("1")
    entries = {b"docs": f"100644 blob {'2' * 40}".encode()}
    return git_tree.Place(
        made.tree, made.names, ((made.tree, entries), *made.levels[1:])
    )


class Reads:
    """git with prepared answers. A commit without an answer cannot be read."""

    def __init__(self, patch: pytest.MonkeyPatch, answers: dict[str, Any]) -> None:
        self.answers, self.commits = answers, list[str]()
        patch.setattr(git, "read_place", lambda root, commit, path: self.read(commit))
        patch.setattr(git, "tree", lambda root, commit: self.read(commit))

    def read(self, commit: str) -> Any:
        if commit not in self.answers:
            raise RunError(f"git cat-file: cannot read {commit}")
        self.commits.append(commit)
        return self.answers[commit]


def finding(of: Task) -> str | None:
    return read_result_finding(Path("no repository"), of, "output", "start", "base")


def test_a_blocked_folder_needs_only_the_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = Reads(monkeypatch, {"output": blocked_place()})
    assert finding(task()) == blocked_text("docs")
    assert reads.commits == ["output"]


def test_no_change_against_the_base_needs_no_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = Reads(monkeypatch, {"output": place("1", "2"), "base": place("1")})
    assert "no change against the base commit outside" in str(finding(task()))
    assert reads.commits == ["output", "base"]


def test_task_without_a_folder_needs_no_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = Reads(monkeypatch, {"output": "new tree", "base": "base tree"})
    assert finding(task(spec=None)) is None
    assert reads.commits == ["output", "base"]


@pytest.mark.parametrize(
    ("output", "expected"),
    [(place("3"), None), (place("2", "4"), "The run changed nothing outside")],
    ids=["counts", "only the folder"],
)
def test_start_is_read_once_and_not_taken_for_the_base(
    monkeypatch: pytest.MonkeyPatch, output: git_tree.Place, expected: str | None
) -> None:
    answers = {"output": output, "base": place("1"), "start": place("2")}
    reads = Reads(monkeypatch, answers)
    found = finding(task())
    assert found is None if expected is None else str(found).startswith(expected)
    assert reads.commits == ["output", "base", "start"]


def test_a_read_that_is_needed_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    Reads(monkeypatch, {"output": place("3"), "base": place("1")})
    with pytest.raises(RunError, match="cannot read start"):
        finding(task())
