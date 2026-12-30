"""The parts of a description of a PR, without input and output."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from commiteam.orchestrator.pull_text import (
    _corrected,
    _notice,
    _warning,
    check_text,
    feedback_text,
    full_description,
    names_commit,
)
from commiteam.orchestrator.store import BaseMove, OwnerFeedback, SqliteStore, Task
from commiteam.runner.artifact import Artifact
from commiteam.runner.zones import Zones

CUT = (
    "The check command passed on this commit in a new sandbox. It is too long "
    "for this description, so only its start is here:\n\n"
)
LEFT_OUT = "The oldest rounds are left out, because they do not fit: {} of {}."


@pytest.mark.parametrize("limit", [None, 10])
def test_check_command_that_is_not_cut(limit: int | None) -> None:
    # Exactly at the limit, so it is whole.
    assert check_text("make check", limit) == (
        "The command `make check` passed on this commit in a new sandbox."
    )


def test_check_command_in_a_block() -> None:
    assert check_text("a\r\nb", 3) == (
        "The following command passed on this commit in a new sandbox."
        "\n\n```text\na\nb\n```"
    )


@pytest.mark.parametrize(
    ("command", "block"),
    [
        ("abcdef", "```text\nabc\n… (cut: 3 of 6 characters)\n```"),
        ("```def", "````text\n```\n… (cut: 3 of 6 characters)\n````"),
        ("a\r\nbcde", "```text\na\nb\n… (cut: 3 of 6 characters)\n```"),
    ],
    ids=["plain", "backticks", "line breaks"],
)
def test_check_command_that_is_cut(command: str, block: str) -> None:
    assert check_text(command, 3) == CUT + block


def block(number: int, total: int, text: str) -> str:
    return f"### Round {number} of {total}\n\n```text\n{text}\n```"


ROUNDS = [letter * 100 for letter in "abcd"]
ALL = [block(number, 4, text) for number, text in enumerate(ROUNDS, start=1)]


@pytest.mark.parametrize("room", [None, len("\n\n".join(ALL))])
def test_all_rounds_fit(room: int | None) -> None:
    assert feedback_text(ROUNDS, 300, room) == "\n\n".join(ALL)


@pytest.mark.parametrize("kept", [0, 1, 2, 3])
def test_oldest_rounds_are_left_out(kept: int) -> None:
    newest = ALL[len(ALL) - kept :]
    expected = "\n\n".join([LEFT_OUT.format(4 - kept, 4), *newest])
    assert feedback_text(ROUNDS, 300, len(expected)) == expected


def test_rounds_never_take_more_than_the_room() -> None:
    for room in range(len(LEFT_OUT.format(4, 4)), len("\n\n".join(ALL))):
        assert len(feedback_text(ROUNDS, 300, room)) <= room


def test_no_round_needs_no_text() -> None:
    assert feedback_text([], 300, -1) == ""


def report(commit: str, before: str = "", quoted: str = "") -> str:
    return (
        f"<!-- begin -->\n\n{before}## Commit\n\nThis text describes commit `{commit}`."
        f"\n\n## Task\n\n```text\n{quoted}\n```\n\n<!-- end -->"
    )


QUOTE = "## Commit\n\nThis text describes commit `{}`."


@pytest.mark.parametrize(
    "before",
    ["", "## Warning: one vendor\n\nText.\n\n## Issue\n\nCloses #9\n\n"],
    ids=["first", "after other sections"],
)
def test_report_names_the_commit_of_its_own_section(before: str) -> None:
    assert names_commit(report("abc", before, QUOTE.format("def")), "abc")
    assert not names_commit(report("def", before, QUOTE.format("abc")), "abc")


@pytest.mark.parametrize("text", ["", "This text describes commit `abc`.\n"])
def test_report_without_the_section_names_no_commit(text: str) -> None:
    assert not names_commit(text, "abc")


HEAD, REVIEWED = "b" * 40, "d" * 40
NOTICE = "**This review was made before the last move of `main`.**"


def moved_task(tmp_path: Path, text: str) -> Task:
    store = SqliteStore(tmp_path / "queue.db")
    saved = store.get(store.add("Title", text, allow_protected=False))
    move = BaseMove(
        base="main",
        old_base="a" * 40,
        new_base="c" * 40,
        old_head=REVIEWED,
        commit=HEAD,
        conflicts=(),
        pull=None,
    )
    return saved.model_copy(update={"head_sha": HEAD, "base_moves": (move,)})


def run_of(commit: str, summary: str) -> Artifact:
    return Artifact(
        task_id="run-1",
        role="reviewer",
        base_ref="agent/work",
        status="ok",
        branch=None,
        commits=[],
        changed_paths=[],
        summary=summary,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        duration_s=1,
        peak_memory_mb=None,
        resets_at=None,
        agent="codex",
        model="codex-model",
        effort="high",
        command=None,
        input_sha=commit,
        output_sha=None,
    )


def description(
    tmp_path: Path, reviewed: str, *, command: str | None, long: str = ""
) -> str:
    verdict = f'{{"verdict": "approve", "findings": [], "summary": "Good.{long}"}}'
    return full_description(
        moved_task(tmp_path, f"Text{long}"),
        author=run_of(HEAD, f"Done.{long}"),
        files="a.py",
        command=command,
        approval=run_of(reviewed, verdict),
        vendor_warnings=[],
        conflicts="",
        warnings=("", ""),
    )


@pytest.mark.parametrize("long", ["", "x" * 100_000], ids=["short", "cut"])
def test_kept_review_names_both_commits(tmp_path: Path, long: str) -> None:
    text = description(tmp_path, REVIEWED, command="make check", long=long)
    review = text.split("\n## Review\n\n")[1]
    assert review.startswith(
        f"{NOTICE} It is about commit `{REVIEWED}`. After it, the platform merged "
        "`main` into the work without a conflict, and the result is commit "
        f"`{HEAD}`. The check passed on this result, and no new review ran."
    )
    assert "Role `reviewer`, model `codex-model`" in review
    assert "Good." in review


def test_kept_review_claims_no_check_without_one(tmp_path: Path) -> None:
    text = description(tmp_path, REVIEWED, command=None)
    assert f"the result is commit `{HEAD}`. No new review ran." in text
    assert "The check passed" not in text


def test_review_of_the_commit_itself_has_no_notice(tmp_path: Path) -> None:
    assert NOTICE not in description(tmp_path, HEAD, command="make check")


def outside_blocks(text: str) -> list[str]:
    """The lines that no code block holds, by the rules of CommonMark for fences."""
    lines, fence = [], ""
    for line in re.split(r"\r\n|\r|\n", text):
        if not fence:
            if opened := re.match(r" {0,3}(`{3,}|~{3,})", line):
                fence = opened[1]
            else:
                lines.append(line)
        elif re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", line):
            fence = ""
    assert not fence
    return lines


@pytest.mark.parametrize("long", [0, 100_000], ids=["full", "shortened"])
@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
def test_no_quoted_text_starts_a_line_with_a_slash(
    tmp_path: Path, end: str, long: int
) -> None:
    """GitLab carries out such a line of a description as a command."""
    parts = ["/merge", "```", "/close", "````text", "/approve", "~~~", "/label x", ""]
    hostile = end.join(parts) + "x" * long
    task = moved_task(tmp_path, hostile).model_copy(
        update={
            "spec": hostile,
            "design": hostile,
            "pull": 1,
            "issue": 5,
            "owner_history": (OwnerFeedback(text=hostile, pull=1),),
        }
    )
    verdict = {"verdict": "approve", "findings": [], "summary": hostile}
    zones = Zones(open=[], protected=[], guards=None)
    warnings = _warning(["a.py", hostile], zones)
    body = full_description(
        task,
        author=run_of(HEAD, hostile),
        files=hostile,
        command=f"make{end}/merge",
        approval=run_of(HEAD, json.dumps(verdict)),
        vendor_warnings=[],
        conflicts=hostile,
        warnings=warnings,
    )
    corrected = [
        _corrected(body, new, _notice(task.id), commit, task.issue)
        for new in (warnings, ("", ""), _warning(["b.py"], zones))
        for commit in (HEAD, REVIEWED)
    ]

    for text in (body, *corrected):
        assert not [line for line in outside_blocks(text) if line.startswith("/")]
    # The check above has something to find.
    assert "/merge" in body
    assert "Closes #5" in outside_blocks(body)
