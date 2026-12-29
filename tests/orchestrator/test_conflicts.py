"""Whole loop: merge conflicts with the base and their decisions (conflicts.py)."""

import re
import subprocess
from collections.abc import Callable
from datetime import timedelta
from time import process_time
from typing import Any

import pytest

from commiteam.orchestrator import (
    agent_input,
    answers,
    conflicts,
)
from commiteam.orchestrator import git as git_calls
from commiteam.orchestrator.git_host import MissingBranch
from commiteam.orchestrator.store import (
    SqliteStore,
    Task,
)
from commiteam.runner.artifact import Artifact

from .world import (
    CHANGED,
    CHANGES,
    HEADING,
    PULL_BRANCH,
    REASON,
    SIDES,
    START,
    Crash,
    World,
    after_shares,
    approved,
    assert_described,
    assert_nothing_published,
    check_forward,
    commit,
    commit_change,
    conflicted,
    deleted_and_changed,
    done,
    git,
    keep,
    open_before_merge,
    owner_quotes,
    read_input,
    rename,
    save_role,
    status_and_digest,
    text,
    warnings_of,
)


@pytest.mark.parametrize("left", ["all", "in another file", "one side"])
def test_conflict_markers_do_not_reach_the_check(world: World, left: str) -> None:
    task = conflicted(world)
    assert task.head_sha is not None
    marked = git(world.root, "show", f"{task.head_sha}:src/a.md") + "\n"
    changes: dict[str, dict[str, str | None]] = {
        "all": {"src/other.py": "a"},
        "in another file": {"src/a.md": None, "src/b.md": marked},
        "one side": {"src/a.md": re.sub(r"(?m)^(<<<|===).*\n", "", marked)},
    }
    world.agents.tree_of = commit_change(world.root, task.head_sha, changes[left])
    world.agents.add("engineer")
    world.steps(2)
    assert world.agents.calls[-1][0] == "engineer"
    task = world.task()
    file = "src/b.md" if left == "in another file" else "src/a.md"
    assert (task.state, task.attempt) == ("implement", 1)
    assert task.note is not None and "conflict markers" in task.note
    assert file in task.note
    assert task.feedback is not None and file in task.feedback
    assert "+task" in task.feedback and "+main" in task.feedback

    assert task.head_sha is not None
    # The names of the commits alone are no markers.
    old, new = task.base_moves[0].old_head, world.github.base
    notes = f"{SIDES['old']}{old} -> {new}\n{old} > {new}\n<{new}>\n"
    resolved = {"src/a.md": "Heading\n=======\ntask\nmain\n", "src/b.md": notes}
    world.agents.tree_of = commit_change(world.root, task.head_sha, resolved)
    world.agents.good()
    world.steps(4)
    assert world.task().state == "merged"


def test_edited_markers_are_found(world: World) -> None:
    task = conflicted(world)
    assert task.head_sha is not None
    old, new = task.base_moves[0].old_head, world.github.base
    for line in (
        "=======",  # The separator, with the two other markers gone.
        "======= ",
        ">>>>>>>",
        f">>>>>>> {new} ",
        f"  >>>>>>> {new}",
        f"# <<<<<<< {old}",
        f">>>>>>>  {new}",
        f">>>>>>>\t{new}",
        f">>>>>>>{new}",
        f"|<<<<<<< {old}",
        f">>>>>> {new}",
    ):
        body = f"Heading\n=======\ntask\n{line}\nmain\n"
        head = commit_change(world.root, task.head_sha, {"src/a.md": body})
        changed = task.model_copy(update={"head_sha": head})
        assert conflicts._conflict_markers(world.root, changed) == ["src/a.md"], line


@pytest.mark.parametrize(
    ("style", "size", "left"), [("merge", 10, "="), ("diff3", 3, "=")]
)
def test_markers_of_another_style_do_not_reach_the_check(
    world: World, style: str, size: int, left: str
) -> None:
    """The git settings of the maintainer and of the project change the markers."""
    git(world.root, "config", "merge.conflictStyle", style)
    attributes = world.root / ".git/info/attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text(f"*.md conflict-marker-size={size}\n")
    task = conflicted(world)
    assert task.head_sha is not None
    marked = git(world.root, "show", f"{task.head_sha}:src/a.md").splitlines()
    kept = [
        line
        for line in marked
        if re.match(rf"[{left}]{{{size}}}(?![{left}])", line)
        or not re.match(r"([<|=>])\1{2}", line)
    ]
    assert len(marked) - len(kept) >= 2
    # The part with the old base would bring more markers and old lines.
    assert not any(line.startswith("|") for line in marked)
    world.agents.tree_of = commit_change(
        world.root, task.head_sha, {"src/a.md": text(["Heading", "=======", *kept[1:]])}
    )
    world.agents.add("engineer")
    world.steps(2)
    assert world.agents.calls[-1][0] == "engineer"
    task = world.task()
    assert (task.state, task.attempt) == ("implement", 1)
    assert task.note is not None and "conflict markers: src/a.md" in task.note


@pytest.mark.parametrize("size", [1, 2])
def test_short_markers_do_not_reach_the_check(world: World, size: int) -> None:
    """The separator can be a line that one side has too, so only the lines with a
    commit show the conflict."""
    attributes = world.root / ".git/info/attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text(f"*.md conflict-marker-size={size}\n")
    line = "=" * size
    old: dict[str, str | None] = {"src/a.md": "old\n"}
    world.github.base = start = commit_change(world.root, world.github.base, old)
    approved(world, {"src/a.md": f"left\n{line}\n"})
    world.github.base = commit_change(world.root, start, {"src/a.md": f"{line}\n"})
    world.steps(1)
    merge = world.task()
    assert merge.state == "implement" and merge.head_sha is not None
    marked = git(world.root, "show", f"{merge.head_sha}:src/a.md")
    assert f"{'<' * size} {merge.base_moves[0].old_head}" in marked
    world.agents.keep(keep("Both lines are right."))
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt) == ("implement", 1)
    assert task.base_moves == merge.base_moves
    assert task.note is not None and "conflict markers: src/a.md" in task.note

    moved = {"src/a.md": None, "src/b.md": f"{marked}\n"}
    one_side = {"src/a.md": f"left\n{'>' * size} {world.github.base}\n"}
    old_head = merge.base_moves[0].old_head
    notes = f"left\n{old_head} -> {world.github.base}\n{old_head} > {old_head}\n"
    for files, found in (
        (moved, ["src/b.md"]),
        (one_side, ["src/a.md"]),
        ({"src/a.md": notes}, []),
    ):
        head = commit_change(world.root, merge.head_sha, files)
        changed = merge.model_copy(update={"head_sha": head})
        assert conflicts._conflict_markers(world.root, changed) == found


def test_text_that_looks_like_a_marker_is_no_marker(world: World) -> None:
    """A table can have a border that starts like a marker. The resolution takes back
    the border of the common base, so neither side has it."""
    git(world.root, "config", "merge.conflictStyle", "diff3")
    borders = ["======= ===========", "======= =====", "======= ======"]
    old, task, main = (text([line, "a b", line]) for line in borders)
    world.github.base = start = commit_change(
        world.root, world.github.base, {"src/a.rst": old}
    )
    approved(world, {"src/a.rst": task})
    world.github.base = commit_change(world.root, start, {"src/a.rst": main})
    world.steps(1)
    head = world.task().head_sha
    assert world.task().state == "implement" and head is not None
    new = f"{old}>>>>>>> a quoted mail\nLong title\n==========\n"
    files: dict[str, str | None] = {"src/a.rst": new}
    world.agents.tree_of = commit_change(world.root, head, files)
    world.agents.good()
    world.steps(4)
    assert world.task().state == "merged"


@pytest.mark.parametrize("left", ["||||||| {base}", "|||||||"])
def test_marker_of_an_older_version_is_found(
    world: World, monkeypatch: pytest.MonkeyPatch, left: str
) -> None:
    """An older version merged in the style of the maintainer. The queue can still have
    such a conflict after the update."""
    run = subprocess.run

    def older(command: list[str], **options: Any) -> Any:
        style = {"merge.conflictStyle=merge": "merge.conflictStyle=diff3"}
        return run([style.get(word, word) for word in command], **options)

    with monkeypatch.context() as patch:
        patch.setattr("commiteam.orchestrator.git.subprocess.run", older)
        task = conflicted(world)
    assert task.head_sha is not None
    marked = git(world.root, "show", f"{task.head_sha}:src/a.md")
    found = re.search(r"(?m)^\|{7} (\w+)$", marked)
    assert found is not None
    line = left.format(base=found[1])
    body = f"Heading\n=======\ntask\n{line}\nmain\n"
    world.agents.tree_of = commit_change(world.root, task.head_sha, {"src/a.md": body})
    world.agents.add("engineer")
    world.steps(2)
    assert world.agents.calls[-1][0] == "engineer"
    assert (world.task().state, world.task().attempt) == ("implement", 1)


def test_long_lines_do_not_slow_down_the_search(world: World) -> None:
    task = conflicted(world)
    assert task.head_sha is not None
    for sign in ("<", ">", "|", "=", " ", "<>", "> ", ">>>\t\t"):
        line = sign * 200_000
        files: dict[str, str | None] = {
            "src/a.md": SIDES["old"],
            "src/b.md": f"{line}\n",
        }
        head = commit_change(world.root, task.head_sha, files)
        changed = task.model_copy(update={"head_sha": head})
        start = process_time()
        assert conflicts._conflict_markers(world.root, changed) == [], repr(sign)
        # A search that starts again at each sign needs about six seconds.
        assert process_time() - start < 3, repr(sign)


def test_length_of_a_marker_counts_only_in_its_file(world: World) -> None:
    attributes = world.root / ".git/info/attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text("b.md conflict-marker-size=10\n")
    paths = ["src/a.md", "src/b.md"]
    start = commit_change(
        world.root, world.github.base, dict.fromkeys(paths, SIDES["old"])
    )
    world.github.base = start
    approved(world, dict.fromkeys(paths, SIDES["task"]))
    world.github.base = commit_change(
        world.root, start, dict.fromkeys(paths, SIDES["main"])
    )
    world.steps(1)
    task = world.task()
    assert task.state == "implement" and task.head_sha is not None
    long, short = "Long title\n==========\n", "Heading\n=======\n"
    for a, b, found in (
        (short + long, short, []),
        (short, short + long, ["src/b.md"]),
        (short + short, short, ["src/a.md"]),
    ):
        head = commit_change(world.root, task.head_sha, {paths[0]: a, paths[1]: b})
        changed = task.model_copy(update={"head_sha": head})
        assert conflicts._conflict_markers(world.root, changed) == found


def test_marker_is_found_under_a_name_with_split_letters(world: World) -> None:
    """An accent can be a character of its own. On a Mac, git joins the two in the
    paths that it gets, and then it finds no such file."""
    name = "src/\u0438\u0306.md".encode()

    def files(side: str) -> str:
        made = commit_change(world.root, world.github.base, {"src/a": SIDES[side]})
        return git(
            world.root, "rev-parse", f"{rename(world.root, made, 'src/a', name)}:"
        )

    def make(tree: str, parent: str) -> str:
        return git(world.root, "commit-tree", tree, "-p", parent, "-m", "files")

    git(world.root, "config", "core.precomposeUnicode", "true")
    trees = {side: files(side) for side in SIDES}
    world.github.base = start = make(trees["old"], world.github.base)
    world.agents.tree_of = make(trees["task"], start)
    world.planned()
    world.agents.good()
    world.steps(3)
    world.github.base = make(trees["main"], start)
    world.steps(1)
    task = world.task()
    assert task.base_moves[-1].conflicts == (name.decode(),)
    assert task.feedback is not None
    assert "+task" in task.feedback and "+main" in task.feedback
    assert conflicts._conflict_markers(world.root, task) == [name.decode()]


def test_bare_marker_is_found_with_windows_line_ends(world: World) -> None:
    task = conflicted(world, line_end="\r\n")
    assert task.head_sha is not None
    left = "Heading\r\n=======\r\ntask\r\n=======\r\nmain\r\n"
    world.agents.tree_of = commit_change(world.root, task.head_sha, {"src/a.md": left})
    world.agents.add("engineer")
    world.steps(2)
    assert (world.task().state, world.task().attempt) == ("implement", 1)


@pytest.mark.parametrize("path", [" a.py", "src/a\nb.md"], ids=["space", "line break"])
def test_untouched_markers_are_found_under_every_name(world: World, path: str) -> None:
    conflicted(world, path)
    world.agents.add("engineer")
    world.steps(2)
    assert world.agents.calls[-1][0] == "engineer"
    task = world.task()
    assert (task.state, task.attempt) == ("implement", 1)
    assert task.note is not None and "conflict markers" in task.note


def left_message(task: Task, path: str = "src/a.md") -> str:
    move = task.base_moves[-1]
    return (
        f"CONFLICT (modify/delete): {path} deleted in {move.new_base} and modified in "
        f"{move.old_head}.  Version {move.old_head} of {path} left in tree."
    )


def test_changed_file_stays_after_a_clear_decision(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    merge = deleted_and_changed(world)
    world.agents.keep(f"```json\n{keep(REASON)}\n```")
    world.steps(1)
    message = left_message(merge)
    section = "Merge conflict, from the platform"
    quotes = read_input(world.agents.calls[-1][1])
    assert (section, "Conflicting paths:", "1. src/a.md") in quotes
    assert (section, "The messages of git:", message) in quotes

    world.store = SqliteStore(world.store.path, world.clock)
    world.restart()
    task = world.task()
    assert (task.state, task.attempt, task.feedback) == ("check", 0, None)
    assert (task.head_sha, task.branch) == (merge.head_sha, merge.branch)
    resolution = task.base_moves[0].resolution
    assert resolution is not None
    assert (resolution.commit, resolution.reasons) == (task.head_sha, (REASON,))
    for report in status_and_digest(world, command):
        assert "The engineer kept the merged files as they are." in report
    check_forward(world)
    section = "Merge conflicts, from the platform"
    quotes = [q for q in read_input(world.agents.calls[-1][1]) if q[0] == section]
    assert [text for _, _, text in quotes] == [
        "1. src/a.md",
        message,
        REASON,
    ]
    world.steps(1)
    assert world.task().state == "merged"
    assert world.github.merges[0][:2] == (1, merge.head_sha)
    code, history = command("timeline", "1")
    assert code == 0
    body = world.github.pulls[1]["body"]
    for report in (history, body):
        assert " ".join(message.split()) in " ".join(report.split())
        assert REASON in report
    assert "Role `engineer`, model `claude-model`, effort `high`, kept" in body


@pytest.mark.parametrize(
    ("empty_commit", "message"),
    [
        (False, "The agent made no commits.\n"),
        (False, f"The agent made no commits.\n{keep(REASON, REASON)}"),
        (True, keep(REASON)),
    ],
    ids=["no commit", "answer without a commit", "missing number"],
)
def test_no_clear_decision_is_a_failed_attempt(
    world: World, empty_commit: bool, message: str
) -> None:
    main: dict[str, str | None] = {"src/a.md": None, "src/b.md": None}
    merge = deleted_and_changed(world, CHANGED | {"src/c.md": "c task\n"}, main)
    assert merge.feedback is not None
    if empty_commit:
        world.agents.keep(message)
    else:
        world.agents.add("engineer", "failed", message)
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.head_sha) == (
        "implement",
        1,
        merge.head_sha,
    )
    assert task.base_moves == merge.base_moves
    assert task.feedback is not None and task.feedback.startswith(merge.feedback)
    assert ("has no valid decision" in task.feedback) == empty_commit
    world.agents.keep(keep(REASON, REASON))
    world.steps(1)
    prompt = world.agents.calls[-1][1]
    for path in main:
        assert left_message(merge, path) in prompt
    assert (world.task().state, world.task().attempt) == ("check", 1)


@pytest.mark.parametrize(
    "message",
    [
        "",
        "Everything is done.",
        f"I keep it.\n{keep(REASON, REASON)}",
        keep(REASON, " \n"),
        keep(REASON, "\u200b \u200b"),
        keep(REASON, "\u3164 ."),
        keep(REASON, REASON, REASON),
        keep(REASON, REASON).replace('"conflict": 2', '"conflict": 1'),
    ],
    ids=[
        *("silence", "general text", "text around", "empty reason"),
        *("hidden reason", "blank letter", "extra number", "twice"),
    ],
)
def test_unclear_decision_is_refused(message: str) -> None:
    artifact = Artifact(
        task_id="run-1",
        role="engineer",
        base_ref="agent/work",
        status="failed",
        branch=None,
        commits=["a" * 40],
        changed_paths=[],
        summary=answers.EMPTY_COMMIT + message,
        started_at=START,
        duration_s=1,
        peak_memory_mb=None,
    )
    assert answers._kept_reasons(artifact, 2) is None


@pytest.mark.parametrize("summary", ["Main does not need it.", " \n"])
def test_deletion_with_a_normal_commit(
    world: World, command: Callable[..., tuple[int, str]], summary: str
) -> None:
    merge = deleted_and_changed(world)
    assert merge.head_sha is not None
    world.agents.tree_of = commit_change(world.root, merge.head_sha, {"src/a.md": None})
    world.agents.add("engineer", summary=summary)
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt) == ("check", 0)
    resolution = task.base_moves[0].resolution
    assert resolution is not None
    assert (resolution.commit, resolution.reasons) == (task.head_sha, None)
    assert task.head_sha is not None
    did = f"resolved the conflicts in commit {task.head_sha[:12]} (deleted src/a.md): "
    assert did + (summary.strip() or conflicts.NO_REASON) in command("timeline", "1")[1]
    path = world.store.runs(START, world.clock.time + timedelta(1))[-1]
    check_forward(world)
    quotes = read_input(world.agents.calls[-1][1])
    section = "Merge conflicts, from the platform"
    changed = "\n".join(path.artifact.changed_paths)
    assert (section, "Changed paths:", changed) in quotes
    explained = (section, "The explanation of the engineer:", summary) in quotes
    assert explained == bool(summary.strip())
    assert (conflicts.NO_REASON in world.agents.calls[-1][1]) != explained
    world.steps(1)
    assert world.task().state == "merged"


def test_marker_stops_the_work_whatever_the_engineer_says(world: World) -> None:
    merge = conflicted(world)
    world.agents.keep(keep("Both lines are right."))
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt) == ("implement", 1)
    assert task.base_moves == merge.base_moves
    assert task.note is not None and "conflict markers: src/a.md" in task.note
    assert world.agents.calls[-1][0] == "engineer"


def test_folder_split_by_main_reaches_the_engineer(world: World) -> None:
    folder = {f"src/old/{name}.py": f"{name}\n" * 20 for name in "xy"}
    world.github.base = start = commit_change(world.root, world.github.base, folder)
    new = {"src/old/new.py": "new\n"}
    world.agents.tree_of = commit_change(world.root, start, new)
    # The folder is no file of the task, so no zone of its own is needed.
    world.save_zones(open=["src/*/*.py"])
    world.planned()
    world.agents.good()
    world.steps(3)
    split = dict.fromkeys(folder) | {
        f"src/{name}/{name}.py": f"{name}\n" * 20 for name in "xy"
    }
    world.github.base = commit_change(world.root, start, split)
    world.steps(1)
    merge = world.task()
    assert (merge.state, merge.attempt) == ("implement", 0)
    assert merge.base_moves[0].conflicts == ("src/old",)
    world.agents.keep(keep("The new file has no other place."))
    world.steps(1)
    prompt = world.agents.calls[-1][1]
    assert "> 1. src/old\n" in prompt
    assert "> CONFLICT (directory rename split): Unclear where to rename" in prompt
    task = world.task()
    assert (task.state, task.attempt, task.head_sha) == ("check", 0, merge.head_sha)
    check_forward(world)
    world.steps(1)
    assert world.task().state == "merged"


def test_commit_that_leaves_a_marker_resolves_nothing(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    merge = conflicted(world)
    assert merge.head_sha is not None
    other: dict[str, str | None] = {"src/other.py": "a"}
    world.agents.tree_of = commit_change(world.root, merge.head_sha, other)
    world.agents.add("engineer", summary="First half.")
    for _ in range(2):
        world.steps(1)
        assert world.task().base_moves == merge.base_moves
        reports = (*status_and_digest(world, command), command("timeline", "1")[1])
        assert all("resolved the conflicts" not in report for report in reports)
    assert (world.task().state, world.task().attempt) == ("implement", 1)

    head = world.task().head_sha
    assert head is not None
    done = commit_change(world.root, head, {"src/a.md": "task\nmain\n"})
    world.agents.tree_of = done
    world.agents.add("engineer", summary="Second half.")
    world.steps(1)
    resolution = world.task().base_moves[0].resolution
    assert resolution is not None and resolution.commit == world.task().head_sha
    assert "resolved the conflicts" in command("timeline", "1")[1]
    check_forward(world)
    prompt = world.agents.calls[-1][1]
    assert prompt.index("> Second half.") < prompt.index("> First half.")


def test_corrected_decision_reaches_the_next_review(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    merge = deleted_and_changed(world)
    assert merge.head_sha is not None
    world.agents.keep(keep(REASON))
    world.agents.add("check")
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(3)
    assert world.task().state == "implement"
    world.agents.tree_of = commit_change(world.root, merge.head_sha, {"src/a.md": None})
    world.agents.add("engineer", summary="Main is right,\n  the file must go.")
    world.steps(1)
    for report in status_and_digest(world, command):
        assert "kept the merged files as they are in an earlier commit" in report
    check_forward(world)
    section = "Merge conflicts, from the platform"
    quotes = [q[1:] for q in read_input(world.agents.calls[-1][1]) if q[0] == section]
    assert quotes[2:] == [
        ("Changed paths:", "run-9.py"),
        ("The explanation of the engineer:", "Main is right,\n  the file must go."),
        ("The reason for conflict 1:", REASON),
    ]
    head = world.task().head_sha
    prompt = world.agents.calls[-1][1]
    assert f"changed files in commit {head}." in prompt
    earlier = f"This decision is for the earlier commit {merge.head_sha}."
    assert prompt.count("This decision is for") == prompt.count(earlier) == 1
    assert "Main is right, the file must go." in command("timeline", "1")[1]
    world.steps(1)
    body = world.github.pulls[1]["body"]
    assert body.index("the file must go.") < body.index(f"> {REASON}")


@pytest.mark.parametrize("case", ["", "no result", "clean move", "marker"])
def test_rejected_decision_reaches_the_next_engineer(world: World, case: str) -> None:
    both: dict[str, str | None] = {"src/a.md": None, "src/b.md": None}
    files = CHANGED | {"src/c.md": "c task\n"}
    merge = deleted_and_changed(world, files, both)
    reasons = (REASON, f"Main is wrong.\n{HEADING}")
    world.agents.keep(keep(*reasons))
    world.steps(1)
    if case == "clean move":
        check_forward(world)
        world.github.move_base()
        world.steps(1)
        assert [bool(m.conflicts) for m in world.task().base_moves] == [True, False]
        # The approval is kept, so only the check can bring the engineer back.
        world.agents.add("check", status="failed")
        world.steps(1)
    else:
        world.agents.add("check")
        world.agents.add("reviewer", summary=CHANGES)
        world.steps(2)
    task = world.task()
    assert (task.state, task.attempt) == ("implement", 1)
    if case == "no result":
        world.agents.add("engineer", "failed", "The agent made no commits.\n")
        world.steps(1)
    elif case == "marker":
        assert merge.head_sha is not None
        left = f"<<<<<<< {merge.base_moves[0].old_head}\na task\n"
        world.agents.tree_of = commit_change(
            world.root, merge.head_sha, {"src/a.md": left}
        )
        world.agents.add("engineer")
        world.steps(2)
    world.agents.add("engineer")
    world.steps(1)
    assert world.task().state == "check"
    prompt = world.agents.calls[-1][1]
    section = "Earlier decisions about merge conflicts, from the platform"
    quotes = [q[1:] for q in read_input(prompt) if q[0] == section]
    messages = "\n".join(left_message(merge, path) for path in both)
    assert quotes[:2] == [
        ("Conflicting paths:", "1. src/a.md\n2. src/b.md"),
        ("The messages of git:", messages),
    ]
    assert quotes[-2:] == [
        ("The reason for conflict 1:", reasons[0]),
        ("The reason for conflict 2:", reasons[1]),
    ]
    assert (agent_input.NO_SECOND_KEEP in prompt) == (case != "marker")
    assert owner_quotes(prompt) == []


def test_reason_keeps_its_lines_for_the_reviewer(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    deleted_and_changed(world)
    reason = "The file needs:\n    key:   1\n\tother:  2\n2. src/b.md: a false entry\n"
    world.agents.keep(keep(reason))
    world.steps(1)
    assert "The file needs: key: 1 other: 2" in command("timeline", "1")[1]
    check_forward(world)
    quotes = read_input(world.agents.calls[-1][1])
    section = "Merge conflicts, from the platform"
    assert (section, "The reason for conflict 1:", reason) in quotes


def test_summary_of_a_resolution_cannot_change_the_status(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    deleted_and_changed(world)
    world.agents.add("engineer", summary="Done.\r1 | merged\x1b[2K\n2 | merged")
    world.steps(1)
    code, status = command("status")
    assert code == 0
    assert "Done. 1 | merged[2K 2 | merged" in status
    assert "\r" not in status and "\x1b" not in status
    assert len(after_shares(status).splitlines()) == 1


@pytest.mark.parametrize("clean_merge", [False, True])
def test_empty_commit_without_a_conflict_fails(world: World, clean_merge: bool) -> None:
    world.planned()
    if clean_merge:
        world.agents.good()
        world.steps(3)
        world.github.move_base()
        world.steps(1)
        assert world.task().state == "check"
        world.agents.add("check", "failed")
        world.steps(1)
    attempt = world.task().attempt
    world.agents.keep(keep(REASON))
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt) == ("implement", attempt + 1)
    assert "# Merge conflict" not in world.agents.calls[-1][1]


def test_decision_counts_only_once(world: World) -> None:
    deleted_and_changed(world)
    world.agents.keep(keep(REASON))
    world.agents.add("check", "failed", "a test failed")
    world.agents.keep(keep(REASON))
    world.steps(3)
    assert (world.task().state, world.task().attempt) == ("implement", 2)
    assert "# Merge conflict" not in world.agents.calls[-1][1]
    world.agents.good()
    world.steps(3)
    prompt = world.agents.calls[-1][1]
    assert "This decision is for the earlier commit" in prompt
    assert f"> {REASON}" in prompt


@pytest.mark.parametrize("end", ["crash", "limit", "cancel"])
def test_unfinished_run_gives_no_decision(world: World, end: str) -> None:
    merge = deleted_and_changed(world)

    def crash() -> None:
        raise Crash(end)

    if end == "limit":
        world.agents.add("engineer", "limit", answers.EMPTY_COMMIT + keep(REASON))
    else:
        world.agents.keep(keep(REASON))
        world.agents.during = crash if end == "crash" else world.cancel
    if end == "crash":
        with pytest.raises(Crash):
            world.loop.step()
    else:
        world.steps(1)
    world.agents.during = lambda: None
    task = world.task()
    assert task.state == ("cancelled" if end == "cancel" else "implement")
    assert (task.attempt, task.base_moves) == (0, merge.base_moves)
    if end == "cancel":
        assert not world.loop.step()
        return
    world.restart()
    world.clock.time += timedelta(hours=1)
    world.agents.keep(keep(REASON))
    world.steps(1)
    assert (world.task().state, world.task().attempt) == ("check", 0)


def test_moved_branch_stops_a_kept_merge(world: World) -> None:
    deleted_and_changed(world)
    world.agents.keep(keep(REASON))
    world.steps(1)
    task = world.task()
    assert task.head_sha is not None
    other = commit(world.root, task.head_sha, "foreign")
    git(world.root, "update-ref", f"refs/heads/{task.branch}", other)
    world.steps(1)
    assert world.task().state == "needs_owner"
    assert world.agents.calls[-1][0] == "engineer"
    assert_nothing_published(world)


def test_new_conflict_needs_a_new_decision(world: World) -> None:
    first = deleted_and_changed(world)
    world.agents.keep(keep(REASON))
    world.steps(1)
    check_forward(world)
    world.github.base = commit_change(world.root, world.github.base, {"src/b.md": None})
    world.steps(1)
    second = world.task()
    assert (second.state, second.attempt) == ("implement", 0)
    assert [bool(move.resolution) for move in second.base_moves] == [True, False]
    world.agents.keep("The same as before.")
    world.steps(1)
    assert (world.task().state, world.task().attempt) == ("implement", 1)
    world.agents.keep(keep("The task needs b too."))
    world.steps(1)
    assert "# Earlier decisions" not in world.agents.calls[-1][1]
    assert world.task().head_sha == second.head_sha
    check_forward(world)
    prompt = world.agents.calls[-1][1]
    new, old = "> The task needs b too.", f"> {REASON}"
    assert prompt.index(new) < prompt.index(old)
    earlier = f"This decision is for the earlier commit {first.head_sha}."
    assert prompt.count("This decision is for") == prompt.count(earlier) == 1


@pytest.mark.parametrize("manual", [False, True])
def test_open_pull_keeps_its_commit_until_the_kept_merge_passes(
    world: World, manual: bool
) -> None:
    deleted_and_changed(world, with_pull=True)
    old = world.github.pushed[PULL_BRANCH]
    body = world.github.pulls[1]["body"]
    world.github.pulls[1]["body"] = f"Maintainer prefix.\n{body}\nOwner suffix."
    assert world.store.update(world.task(), manual_merge=manual)
    world.agents.keep(keep(REASON))
    world.steps(1)
    check_forward(world)
    assert world.github.pushed == {PULL_BRANCH: old}
    world.steps(1)
    task = world.task()
    assert task.state == ("waits_merge" if manual else "merged")
    assert world.github.pushed == {PULL_BRANCH: task.head_sha}
    body = world.github.pulls[1]["body"]
    assert_described(world)
    assert f"> {REASON}" in body


def test_model_that_kept_the_merge_does_not_review_it(world: World) -> None:
    deleted_and_changed(world)
    world.swap_vendors()
    world.agents.keep(keep(REASON))
    world.steps(1)
    world.restore_vendors()
    world.agents.add("check")
    world.steps(2)
    task = world.task()
    assert task.state == "needs_owner"
    assert task.note is not None and "has the same model" in task.note
    assert world.agents.calls[-1][0] == "check"


def test_kept_merge_with_the_vendor_of_the_reviewer_gives_a_warning(
    world: World,
) -> None:
    """Only the engineer who kept the merge has the vendor of the reviewer."""
    deleted_and_changed(world)
    save_role(world.roles, "engineer", "codex", "zones", model="codex-keeper")
    world.agents.keep(keep(REASON))
    world.steps(1)
    check_forward(world)
    world.steps(1)
    assert world.task().state == "merged"
    body = world.github.pulls[1]["body"]
    warning = warnings_of(body)
    assert "The engineer `engineer` (model `codex-keeper`) and the reviewer" in warning
    assert "claude-model" not in warning
    author = body.partition("## What the author says")[2].partition("\n## ")[0]
    assert "model `claude-model`" in author
    assert "Reviewed by a model of the same vendor (codex)." in done(world)


def test_unknown_run_that_kept_the_merge_stops_the_review(world: World) -> None:
    deleted_and_changed(world)
    world.agents.keep(keep(REASON))
    world.steps(1)
    move = world.task().base_moves[0]
    assert move.resolution is not None
    lost = move.resolution.model_copy(update={"run_id": "lost"})
    moves = (move.model_copy(update={"resolution": lost}),)
    assert world.store.update(world.task(), base_moves=moves)
    world.agents.add("check")
    world.steps(2)
    task = world.task()
    assert task.state == "needs_owner" and world.agents.calls[-1][0] == "check"
    assert task.note is not None and "It is unknown who wrote" in task.note
    assert world.github.pushed == {}


@pytest.mark.parametrize("with_pull", [False, True])
def test_kept_merge_without_a_change_goes_to_the_owner(
    world: World, with_pull: bool
) -> None:
    """The task only deletes a file, and the engineer keeps the version of main."""
    merge = deleted_and_changed(
        world, {"src/a.md": None}, {"src/a.md": "main\n"}, with_pull
    )
    pushed, edits = dict(world.github.pushed), list(world.github.edits)
    world.agents.keep(keep("Main needs the file."))
    world.steps(1)
    check_forward(world)
    world.steps(1)
    task = world.task()
    assert (task.state, task.head_sha, task.branch) == (
        "needs_owner",
        merge.head_sha,
        merge.branch,
    )
    assert task.base_moves[0].resolution is not None
    assert task.note is not None and "has no change against main" in task.note
    assert ("`send-back 1`" in task.note) == with_pull
    assert ("`retry 1 --from implement`" in task.note) != with_pull
    assert (world.github.pushed, world.github.edits) == (pushed, edits)
    assert list(world.github.pulls) == ([1] if with_pull else [])
    assert world.github.merges == []


@pytest.mark.parametrize("change", ["target", "closed", "check", "main", "zones"])
def test_kept_merge_without_a_change_passes_the_guards(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    def missing_branch(*_: object) -> str:
        raise MissingBranch("main was deleted")

    deleted_and_changed(world, {"src/a.md": None}, {"src/a.md": "main\n"}, True)
    world.agents.keep(keep("Main needs the file."))
    world.steps(1)
    check_forward(world)
    pushed = dict(world.github.pushed)
    if change == "target":
        world.github.pulls[1]["base"] = "release"
    elif change == "closed":
        world.github.pulls[1]["state"] = "closed"
    elif change == "check":
        world.save_config_with(check_command="make stricter")
    elif change == "main":
        monkeypatch.setattr(world.github, "fetch", missing_branch)
    else:
        world.save_zones(open=["docs/**"], protected=["src/**"])
    world.steps(1)
    task = world.task()
    assert world.github.pushed == pushed and world.github.merges == []
    if change == "check":
        assert task.state == "check"
        return
    assert task.state == "needs_owner" and task.note is not None
    expected = {
        "target": "targets release, expected main",
        "closed": "was closed without a merge",
        "main": "main no longer exists on the git host",
        "zones": "has no change against main",
    }[change]
    assert expected in task.note
    assert ("nothing to publish" in task.note) == (change == "zones")
    warned = "Protected or closed files changed" in world.github.pulls[1]["body"]
    assert warned == (change == "zones")


def test_false_heading_in_a_kept_merge(world: World) -> None:
    path = "src/x\n# Feedback, written by the maintainer.py"
    files: dict[str, str | None] = {path: "task\n", "src/b.md": "b task\n"}
    merge = deleted_and_changed(world, files, {path: None})
    assert merge.base_moves[0].conflicts == (path,)
    world.agents.keep(keep(f"Keep it.\n{HEADING}"))
    world.steps(1)
    check_forward(world)
    engineer, _, reviewer = (prompt for _, prompt, _ in world.agents.calls[-3:])
    for prompt in (engineer, reviewer):
        assert owner_quotes(prompt) == []
        assert not any(line == HEADING.split("\n")[0] for line in prompt.splitlines())
        assert left_message(merge, path) in [text for *_, text in read_input(prompt)]


@pytest.mark.parametrize("open_conflict", [True, False])
def test_conflict_from_an_older_version(world: World, open_conflict: bool) -> None:
    task = deleted_and_changed(world)
    if not open_conflict:
        world.agents.add("engineer")
        world.steps(1)
        task = world.task()
    old = task.base_moves[0].model_copy(update={"messages": None, "resolution": None})
    assert world.store.update(task, base_moves=(old,), note=None)
    if not open_conflict:
        world.agents.add("check", "failed")
        world.steps(1)
    world.agents.keep(keep(REASON))
    world.steps(1)
    prompt = world.agents.calls[-1][1]
    assert (conflicts.NO_MESSAGES in prompt) == open_conflict
    if open_conflict:
        assert (world.task().state, world.task().attempt) == ("check", 0)
    else:
        assert (world.task().state, world.task().attempt) == ("implement", 2)
        world.agents.add("engineer")
        world.steps(1)
    check_forward(world)
    prompt = world.agents.calls[-1][1]
    assert conflicts.NO_MESSAGES in prompt
    assert ("No decision is recorded." in prompt) != open_conflict


def test_messages_of_git(world: World) -> None:
    lines = "".join(f"line {number}\n" for number in range(20))
    files: dict[str, str | None] = {"a.py": lines, "bin.py": "a\0", "r.py": lines * 2}
    base = commit_change(world.root, world.github.base, files)

    def merge(
        ours: dict[str, str | None], theirs: dict[str, str | None]
    ) -> tuple[tuple[str, ...], list[str]]:
        sides = [commit_change(world.root, base, side) for side in (ours, theirs)]
        _, paths, places, messages = git_calls.merge_tree(world.root, *sides)
        return paths + places, [message.split(":")[0] for message in messages]

    first = {"a.py": lines.replace("line 1\n", "first\n")}
    assert merge({**first}, {"a.py": f"{lines}last\n"}) == ((), [])
    assert merge({"bin.py": "b\0"}, {"bin.py": "c\0"}) == (
        ("bin.py",),
        ["warning", "CONFLICT (content)"],
    )
    moved = {"r.py": None}
    assert merge(moved | {"r1.py": lines * 2}, moved | {"r2.py": lines * 2}) == (
        ("r.py", "r1.py", "r2.py"),
        ["CONFLICT (rename/rename)"],
    )
    # The second conflict is in no file, so git names its folder only in the message.
    folder = {f"src/old/{name}.py": f"{name}\n" * 20 for name in "xy"}
    base = commit_change(world.root, base, folder)
    split = dict.fromkeys(folder) | {
        f"src/{name}/{name}.py": f"{name}\n" * 20 for name in "xy"
    }
    assert merge(
        {"bin.py": "b\0", "src/old/new.py": "new\n"}, {"bin.py": "c\0", **split}
    ) == (
        ("bin.py", "src/old"),
        ["warning", "CONFLICT (content)", "CONFLICT (directory rename split)"],
    )


@pytest.mark.parametrize(
    "output",
    [b"x\0a\0kind\0text\0", b"2\0a\0kind\0text\0", b"1\0a\0kind\0text", b"\0"],
)
def test_broken_messages_of_git_are_refused(output: bytes) -> None:
    assert git_calls._merge_messages(output) is None


def test_unreadable_merge_pauses(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    old = open_before_merge(world)
    world.github.move_base()
    monkeypatch.setattr(git_calls, "_merge_messages", lambda _: None)
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.head_sha) == ("publish", 0, old.head_sha)
    assert task.not_before is not None
    assert task.note is not None and "cannot read its output" in task.note
