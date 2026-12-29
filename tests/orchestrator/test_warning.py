"""Whole loop: the warning of a pull request that changes later (publish.py,
pull_text.py)."""

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from typing import Any, cast

import pytest

from commiteam.orchestrator import (
    evidence,
    pull_text,
)
from commiteam.orchestrator.git_host import Pull
from commiteam.orchestrator.store import (
    OwnerFeedback,
)
from commiteam.runner.process import RunError

from .world import (
    FILES_NOTE,
    HAND_EDITS,
    HOST_TESTS,
    NOTICE,
    PULL_BRANCH,
    SPEC,
    Crash,
    World,
    approved,
    assert_described,
    assert_waits_for_the_owner,
    check_forward,
    code_roles,
    command_block,
    commit,
    commit_change,
    diverge,
    during_the_push,
    fail_the_merge,
    git,
    open_before_merge,
    outside_blocks,
    report_of,
    waiting_pull,
    warning,
    warnings_of,
    without_end_line,
)

REPORT_LEFT_OUT = (
    "The report of the platform is left out: it did not fit into this description "
    "together with the warning about protected files."
)


REPORT_OTHER_COMMIT = (
    "The report of the platform is left out: it does not name the commit that "
    "this PR has now."
)


def command_left_out(length: int) -> str:
    return (
        f"The command does not fit into this description ({length} characters). "
        "It is `zones.guards.host_tests` in the configuration of the platform."
    )


# The warning of a revision


def revise(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    before: dict[str, str | None],
    after: dict[str, str | None],
    edit: Callable[[str], str] = lambda body: body,
) -> str:
    """A PR with the change `before` gets the change `after`. Before that the maintainer
    edits its text. Return the edited text. The next step publishes."""
    base = world.github.base
    world.agents.tree_of = commit_change(world.root, base, before)
    waiting_pull(world)
    pull = world.github.pulls[1]
    pull["body"] = edit(pull["body"])
    assert send_back()[0] == 0
    world.agents.tree_of = commit_change(world.root, base, after)
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(2)
    assert world.github.edits == []
    return cast(str, pull["body"])


OPEN_CHANGE: dict[str, str | None] = {"src/a.py": "a"}


PROTECTED_CHANGE: dict[str, str | None] = {"Makefile": "a"}


GUARD_CHANGE: dict[str, str | None] = {"Makefile": "a", "src/sandbox/a.py": "a"}


GUARD_FILES = ["src/sandbox/a.py", "Makefile"]


@pytest.mark.parametrize(
    ("before", "after", "old", "new"),
    [
        (OPEN_CHANGE, PROTECTED_CHANGE, "", warning(["Makefile"])),
        (OPEN_CHANGE, GUARD_CHANGE, "", warning(GUARD_FILES, 1)),
        (
            PROTECTED_CHANGE,
            GUARD_CHANGE,
            warning(["Makefile"]),
            warning(GUARD_FILES, 1),
        ),
        (
            GUARD_CHANGE,
            PROTECTED_CHANGE,
            warning(GUARD_FILES, 1),
            warning(["Makefile"]),
        ),
        (GUARD_CHANGE, OPEN_CHANGE, warning(GUARD_FILES, 1), ""),
    ],
    ids=["add", "add guards", "more", "less", "remove"],
)
def test_warning_after_a_send_back(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    before: dict[str, str | None],
    after: dict[str, str | None],
    old: str,
    new: str,
) -> None:
    def edit(body: str) -> str:
        begin = pull_text.REPORT_BEGIN
        return (
            body.replace(begin, f"The maintainer wrote this.\n\n{begin}") + "\n\nEnd."
        )

    text = revise(world, send_back, before, after, edit)
    assert text.startswith(old or NOTICE)
    old_head = world.github.pushed[PULL_BRANCH]
    world.steps(1)

    task = world.task()
    assert (task.state, task.pull) == ("waits_merge", 1)
    shorter = len(new) < len(old)
    if new:
        assert_waits_for_the_owner(world, new.count("\n- "))
    else:
        assert task.note is None
    body = world.github.pulls[1]["body"]
    assert f"This text describes commit `{task.head_sha}`." in body
    assert_described(world, new)
    # A longer warning comes before the push. A shorter one comes with the new report
    # after it: until then the PR still has the old change.
    assert world.github.pushed == {PULL_BRANCH: task.head_sha}
    heads = [task.head_sha] if shorter else [old_head, task.head_sha]
    assert world.github.edited_heads == heads
    assert world.github.merges == []


@pytest.mark.parametrize(
    ("change", "line_end"),
    [(OPEN_CHANGE, "\n"), (GUARD_CHANGE, "\n"), (GUARD_CHANGE, "\r\n")],
    ids=["\n-open", "\n-guard", "\r\n-guard"],
)
def test_right_warning_is_not_written_again(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    change: dict[str, str | None],
    line_end: str,
) -> None:
    after = change | {"src/b.py": "b"}
    # The web page of GitHub saves a text with other line ends.
    text = revise(
        world, send_back, change, after, lambda body: body.replace("\n", line_end)
    )
    old = warning(GUARD_FILES, 1) if "Makefile" in change else ""
    assert text.replace("\r\n", "\n").startswith(old)
    world.steps(1)
    task = world.task()
    assert task.state == "waits_merge"
    # Only the report changes, after the push.
    assert world.github.edited_heads == [task.head_sha]
    assert_described(world, old)


@pytest.mark.parametrize("call", ["push", "edit_pull"])
def test_failure_between_the_warning_and_the_push(
    world: World, send_back: Callable[..., tuple[int, str]], call: str
) -> None:
    revise(world, send_back, OPEN_CHANGE, GUARD_CHANGE)
    old_head = world.github.pushed[PULL_BRANCH]
    world.github.fail = call
    world.steps(1)
    assert world.task().state == "publish"
    assert world.github.pushed == {PULL_BRANCH: old_head}
    warned = world.github.pulls[1]["body"].startswith(warning(GUARD_FILES, 1))
    assert warned == (call == "push")

    world.github.fail = ""
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    assert_waits_for_the_owner(world, 2)
    assert world.github.pulls[1]["body"].startswith(warning(GUARD_FILES, 1))
    assert world.github.edited_heads == [old_head, world.task().head_sha]


def change_during_the_edit(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    edit = world.github.edit_pull

    def change_and_edit(number: int, body: str) -> Pull:
        if change == "base":
            world.github.pulls[number]["base"] = "other"
        else:
            world.github.pushed[world.github.pulls[number]["branch"]] = "b" * 40
        return edit(number, body)

    monkeypatch.setattr(world.github, "edit_pull", change_and_edit)


OTHER_PULL = {"base": "targets other", "head": "has commit bbbbbbbbbbbb"}


@pytest.mark.parametrize("change", OTHER_PULL)
def test_pull_changes_during_the_warning_before_a_push(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    revise(world, send_back, OPEN_CHANGE, GUARD_CHANGE)
    pushes: list[str] = []
    monkeypatch.setattr(world.github, "push", lambda *args, **_: pushes.append(args[1]))
    change_during_the_edit(world, monkeypatch, change)
    world.steps(1)
    task = world.task()
    assert (task.state, pushes) == ("needs_owner", [])
    assert task.note is not None and OTHER_PULL[change] in task.note


@pytest.mark.parametrize("change", OTHER_PULL)
def test_pull_changes_during_the_last_warning(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    fail_the_merge(world, {"src/a.py": "a"})
    world.save_zones(protected=["src"])
    change_during_the_edit(world, monkeypatch, change)
    world.steps(1)
    task = world.task()
    assert task.state == "needs_owner"
    assert task.note is not None and OTHER_PULL[change] in task.note


@pytest.mark.parametrize("reads", [2, 9])
def test_github_shows_the_old_commit_after_a_push(
    world: World, send_back: Callable[..., tuple[int, str]], reads: int
) -> None:
    """A short delay does not stop the queue."""
    revise(world, send_back, OPEN_CHANGE, OPEN_CHANGE | {"src/b.py": "b"})
    push = world.github.push

    def push_and_delay(*args: Any, **options: Any) -> None:
        push(*args, **options)
        world.github.stale_reads = reads

    world.github.push = push_and_delay  # type: ignore[method-assign]
    world.steps(1)
    task = world.task()
    if reads == 2:
        assert (task.state, task.note) == ("waits_merge", None)
        return
    assert task.state == "publish" and task.not_before is not None
    assert task.note is not None and "still shows the previous head" in task.note


@pytest.mark.parametrize("base_moves", [False, True])
def test_previous_head_that_stays_is_no_commit_of_somebody_else(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    base_moves: bool,
) -> None:
    """The host shows it also when the publish step starts again."""
    revise(world, send_back, OPEN_CHANGE, OPEN_CHANGE | {"src/b.py": "b"})
    push = world.github.push

    def push_and_delay(*args: Any, **options: Any) -> None:
        push(*args, **options)
        world.github.stale_reads = 1000

    monkeypatch.setattr(world.github, "push", push_and_delay)
    world.steps(1)
    if base_moves:
        world.github.move_base()
    for _ in range(2):
        task = world.task()
        assert task.state == "publish" and task.not_before is not None
        assert task.note is not None
        assert "the git host still shows the previous head" in task.note
        world.clock.time = task.not_before
        world.steps(1)

    world.github.stale_reads = 0
    monkeypatch.setattr(world.github, "push", push)
    task = world.task()
    assert task.not_before is not None
    world.clock.time = task.not_before
    if base_moves:
        world.agents.add("check")
        world.steps(3)
    else:
        world.steps(1)
    task = world.task()
    assert task.state == "waits_merge"
    assert world.github.pull(1).head == task.head_sha


def test_branch_that_cannot_be_read_pauses_a_moved_base(world: World) -> None:
    """The PR shows another commit, and nobody can say why."""
    waiting_pull(world, "reviewer")
    world.github.pushed[PULL_BRANCH] = commit(world.root, world.github.base, "side")
    world.github.move_base()
    world.github.fail = "branch_tip"
    settle = world.github.pull
    # The read of the loop shows the old commit, the next one the new commit.
    reads = [replace(settle(1), head=world.task().head_sha or "")]
    world.github.pull = lambda number: reads.pop() if reads else settle(number)  # type: ignore[method-assign]

    world.loop.refresh()

    task = world.task()
    assert task.state != "needs_owner" and task.not_before is not None
    assert task.note is not None and "its branch cannot be read" in task.note


@pytest.mark.usefixtures("revision")
def test_cancel_right_after_the_revision_push(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    assert task.head_sha is not None
    old = world.github.pull(1)
    calls = len(world.agents.calls)
    during_the_push(world, monkeypatch, world.cancel)
    world.steps(1)
    world.loop.refresh()
    assert not world.loop.step()

    cancelled = world.task()
    assert (cancelled.state, cancelled.pull) == ("cancelled", 1)
    assert cancelled.pull_head == old.head != task.head_sha
    assert cancelled.owner_history == task.owner_history != ()
    # Open, with the new commit and the old text.
    assert world.github.pull(1) == replace(old, head=task.head_sha)
    assert world.github.edits == [] and world.github.merges == []
    assert len(world.agents.calls) == calls


def test_edit_of_the_owner_during_the_push_is_replaced(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revise(world, send_back, GUARD_CHANGE, PROTECTED_CHANGE)
    pull = world.github.pulls[1]
    during_the_push(
        world, monkeypatch, lambda: pull.update(body=f"{pull['body']}\n\nNew words.")
    )
    world.steps(1)
    assert_waits_for_the_owner(world, 1)
    assert_described(world, warning(["Makefile"]))


@pytest.mark.parametrize(
    ("change", "state", "reason"),
    [
        ("head", "needs_owner", "Somebody else changed its branch"),
        ("base", "needs_owner", "targets other, expected main"),
        ("closed", "cancelled", "closed without a merge"),
    ],
)
def test_pull_changes_during_the_push(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    state: str,
    reason: str,
) -> None:
    revise(world, send_back, GUARD_CHANGE, OPEN_CHANGE)
    changes: dict[str, Callable[[], object]] = {
        "head": lambda: world.github.pushed.update({PULL_BRANCH: "b" * 40}),
        "base": lambda: world.github.pulls[1].update(base="other"),
        "closed": lambda: world.github.pulls[1].update(state="closed"),
    }
    during_the_push(world, monkeypatch, changes[change])
    world.steps(1)
    task = world.task()
    assert task.state == state
    assert task.note is not None and reason in task.note
    assert world.github.pulls[1]["body"].startswith(warning(GUARD_FILES, 1))


def merge_into_base(world: World, *heads: str) -> None:
    """Somebody merges these commits into main without the PR."""
    for head in heads:
        tree = git(world.root, "merge-tree", "--write-tree", world.github.base, head)
        parents = ("-p", world.github.base, "-p", head)
        world.github.base = git(
            world.root, "commit-tree", tree, *parents, "-m", "merge"
        )


def test_warning_names_a_guard_that_only_the_merge_removes(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first commit of the task is already in main. The last one takes it back, so
    against the start of the task the guard did not change."""
    add = world.add
    monkeypatch.setattr(world, "add", lambda: add(allow_protected=True))
    start = world.github.base
    revise(world, send_back, {"src/sandbox/a.py": "a"}, GUARD_CHANGE)
    first = world.github.pushed[PULL_BRANCH]
    world.steps(1)
    merge_into_base(world, first)
    assert send_back()[0] == 0
    world.agents.tree_of = commit_change(world.root, start, PROTECTED_CHANGE)
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(3)
    check_forward(world, reviewer=False)
    world.steps(1)
    assert_waits_for_the_owner(world, 2)
    assert world.github.pulls[1]["body"].startswith(warning(GUARD_FILES, 1))


def test_files_that_are_already_in_the_base(world: World) -> None:
    """A part of the task is in main, and the PR does not change its guard any more."""
    world.add()
    start = world.github.base
    first = commit_change(world.root, start, {"src/sandbox/a.py": "a"})
    head = commit_change(world.root, first, {"Makefile": "a"})
    assert world.loop.open_pull.protected(world.task(), start, head) == [
        "src/sandbox/a.py",
        "Makefile",
    ]
    merge_into_base(world, first)
    assert world.loop.open_pull.protected(world.task(), world.github.base, head) == [
        "Makefile"
    ]


def test_files_with_two_common_commits(world: World) -> None:
    """Two parts of the task are in main, and the PR removes the files of both. Each
    part alone has only one of the files."""
    world.add()
    start = world.github.base
    parts = [
        commit_change(world.root, start, {path: "a"})
        for path in ("src/sandbox/a.py", "tools/a")
    ]
    parents = [arg for part in parts for arg in ("-p", part)]
    tree = git(world.root, "rev-parse", f"{start}^{{tree}}")
    head = git(world.root, "commit-tree", tree, *parents, "-m", "all")
    merge_into_base(world, *parts)
    files = world.loop.open_pull.protected(world.task(), world.github.base, head)
    assert files == ["src/sandbox/a.py", "tools/a"]


def test_revision_when_the_base_lost_the_start_of_the_task(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    diverge(world)
    revise(world, send_back, OPEN_CHANGE, PROTECTED_CHANGE)
    old_head = world.github.pushed[PULL_BRANCH]
    world.github.pulls[1]["base"] = "release"
    world.save_config_with(base="release")
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull) == ("needs_owner", 1)
    assert task.note is not None
    assert "The history of release was rewritten" in task.note
    assert (world.github.pushed, world.github.edits) == ({PULL_BRANCH: old_head}, [])


@pytest.mark.parametrize("end", ["push fails", "cancel"])
def test_guards_stay_in_the_warning_until_the_push(
    world: World, send_back: Callable[..., tuple[int, str]], end: str
) -> None:
    """The revision takes back the guard and keeps another protected change."""
    revise(world, send_back, GUARD_CHANGE, {"Makefile": "a", "tools/b": "b"})
    old_head = world.github.pushed[PULL_BRANCH]
    world.github.fail = "push"
    world.steps(1)
    assert world.github.pushed == {PULL_BRANCH: old_head}
    both = warning(["src/sandbox/a.py", "Makefile", "tools/b"], 1)
    assert world.github.pulls[1]["body"].startswith(both)
    if end == "cancel":
        world.cancel()
        world.loop.refresh()
        assert world.github.pulls[1]["body"].startswith(both)
        return
    world.github.fail = ""
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    assert_waits_for_the_owner(world, 2)
    new = warning(["Makefile", "tools/b"])
    assert world.github.pulls[1]["body"].startswith(new)


def test_crash_before_the_warning_is_removed(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    revise(world, send_back, GUARD_CHANGE, OPEN_CHANGE)
    world.github.crash_after = "push"
    with pytest.raises(Crash):
        world.loop.step()
    assert world.github.pulls[1]["body"].startswith(pull_text.WARNING_START)
    world.restart()
    world.steps(1)
    assert world.task().state == "waits_merge"
    assert_described(world)


# A description that does not fit

# With the long task of `long_report`, this command fits in a warning, but not together
# with the report of the published commit.
LONG_COMMAND = "h" * 56_000


TOO_LONG_COMMAND = "h" * 70_000


def long_report(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def add() -> int:
        # With the permission, a conflict in a protected file can go to the engineer.
        return world.store.add("Add zero", "x" * 9_000, allow_protected=True)

    monkeypatch.setattr(world, "add", add)


def left_out(files: list[str]) -> str:
    """A correction with the long command and without the report."""
    warned = warning(files, 1, command_block(LONG_COMMAND))
    return f"{warned}\n\n{NOTICE}\n\n{REPORT_LEFT_OUT}"


def revise_with_a_long_report(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    long_report(world, monkeypatch)
    revise(world, send_back, OPEN_CHANGE, GUARD_CHANGE)
    world.save_zones(
        guards={"paths": ["src/sandbox"], "host_tests": LONG_COMMAND},
    )


def test_warning_that_does_not_fit_with_the_report_leaves_it_out(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revise_with_a_long_report(world, send_back, monkeypatch)
    at_the_push: list[str] = []
    during_the_push(
        world,
        monkeypatch,
        lambda: at_the_push.append(world.github.pulls[1]["body"]),
    )
    world.steps(1)
    assert at_the_push == [left_out(GUARD_FILES)]
    task = world.task()
    assert (task.state, task.not_before) == ("waits_merge", None)
    assert world.github.pushed == {PULL_BRANCH: task.head_sha}
    body = world.github.pulls[1]["body"]
    assert_described(world, warning(GUARD_FILES, 1, command_block(LONG_COMMAND)))
    assert "(cut: 3000 of 9000 characters)" in body
    assert len(body) <= pull_text.GITHUB_BODY_LENGTH


@pytest.mark.parametrize("event", ["lost answer", "crash"])
def test_warning_without_the_report_is_not_written_again(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    event: str,
) -> None:
    revise_with_a_long_report(world, send_back, monkeypatch)
    if event == "crash":
        world.github.crash_after = "edit_pull"
        with pytest.raises(Crash):
            world.loop.step()
        world.restart()
    else:
        lose_the_first_answer(world, monkeypatch)
        world.steps(1)
        when = world.task().not_before
        assert when is not None
        world.clock.time = when
    assert world.github.pulls[1]["body"] == left_out(GUARD_FILES)
    assert world.github.pushed != {PULL_BRANCH: world.task().head_sha}
    world.steps(1)
    assert world.task().state == "waits_merge"
    # One edit for the warning and one for the report.
    assert len(world.github.edits) == 2
    assert_described(world, warning(GUARD_FILES, 1, command_block(LONG_COMMAND)))


@pytest.mark.parametrize(
    ("files", "state"),
    [({"other.py": "b"}, "check"), ({"run-3.py": "b"}, "implement")],
    ids=["clean", "conflict"],
)
def test_moved_base_leaves_out_a_report_that_does_not_fit(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str | None],
    state: str,
) -> None:
    long_report(world, monkeypatch)
    change = {"run-3.py": "task"}
    world.agents.tree_of = commit_change(world.root, world.github.base, change)
    waiting_pull(world)
    world.save_zones(guards={"paths": ["*.py"], "host_tests": LONG_COMMAND})
    world.github.base = commit_change(world.root, world.github.base, files)
    world.loop.refresh()
    assert (world.task().state, world.task().not_before) == (state, None)
    assert world.github.pulls[1]["body"] == left_out(["run-3.py"])


def test_new_command_that_does_not_fit_and_a_short_one_again(world: World) -> None:
    waiting_pull(world)
    report = report_of(world.github.pulls[1]["body"])
    world.save_zones(guards={"paths": ["*.py"], "host_tests": TOO_LONG_COMMAND})
    world.github.move_base()
    world.loop.refresh()
    short = warning(["run-3.py"], 1, command_left_out(70_000))
    assert world.github.pulls[1]["body"] == f"{short}\n\n{NOTICE}\n\n{report}"
    assert (world.task().state, world.task().not_before) == ("check", None)

    world.save_zones(guards={"paths": ["*.py"], "host_tests": HOST_TESTS})
    check_forward(world, reviewer=False)
    world.steps(1)
    # The correction before the push already has the whole command.
    assert world.github.edits[-2][1].startswith(warning(["run-3.py"], 1))
    assert_described(world, warning(["run-3.py"], 1))


def assert_goes_on(world: World) -> str:
    """The first task ends its publish step with a description that fits, and the task
    behind it starts. Return the description."""
    second = world.add()
    world.steps(1)
    task = world.task()
    assert task.state in ("merged", "waits_merge") and task.not_before is None
    body = cast(str, world.github.pulls[1]["body"])
    assert len(body) <= pull_text.GITHUB_BODY_LENGTH
    assert pull_text._proven_report(body) == report_of(body)
    world.agents.add("analyst", summary=SPEC)
    world.steps(1)
    assert world.task(second).state == "design"
    return body


MANY_GUARDS: dict[str, str | None] = dict.fromkeys(
    [*(f"src/sandbox/{'x' * 90}{number:03}.py" for number in range(120)), "Makefile"],
    "a",
)


def test_long_list_of_protected_files_fits(world: World) -> None:
    approved(world, MANY_GUARDS)
    body = assert_goes_on(world)
    listed = sorted(MANY_GUARDS, key=lambda path: (path == "Makefile", path))
    expected = warning(listed, 120)
    assert "(cut: 2000 of " in expected and FILES_NOTE in expected
    assert body.startswith(f"{expected}\n\n{NOTICE}\n\n{pull_text.REPORT_BEGIN}")


def test_command_for_the_host_that_does_not_fit_is_left_out(world: World) -> None:
    world.save_zones(
        guards={"paths": ["src/sandbox"], "host_tests": TOO_LONG_COMMAND},
    )
    approved(world, GUARD_CHANGE)
    body = assert_goes_on(world)
    assert_described(world, warning(GUARD_FILES, 1, command_left_out(70_000)))
    assert "hhhh" not in body and "Looks right." in body


@pytest.mark.parametrize("start", ["make "], ids=["plain"])
def test_check_command_that_does_not_fit_is_cut(world: World, start: str) -> None:
    command = start + "c" * 70_000
    world.save_config_with(check_command=command)
    approved(world, {"src/a.py": "a"})
    body = assert_goes_on(world)
    section = body.partition("\n## Check\n\n")[2].partition("\n## ")[0]
    assert section.startswith(
        "The check command passed on this commit in a new sandbox. It is too long "
    )
    assert f"(cut: 10000 of {len(command)} characters)" in section
    assert "Looks right." in body


def add_rounds(world: World, count: int) -> None:
    for number in range(1, count + 1):
        feedback = OwnerFeedback(text=f"{number} " + "r" * 1_000, pull=1)
        assert world.store.update(world.task(), add_feedback=feedback)


def assert_oldest_rounds_left_out(body: str, total: int) -> None:
    found = re.search(rf"they do not fit: (\d+) of {total}\.", body)
    assert found is not None
    left = int(found[1])
    assert 0 < left < total
    headings = [line for line in outside_blocks(body) if line.startswith("### Round")]
    assert headings == [
        f"### Round {number} of {total}" for number in range(left + 1, total + 1)
    ]


@pytest.mark.usefixtures("revision")
def test_many_long_rounds_leave_out_the_oldest(world: World) -> None:
    add_rounds(world, 300)
    body = assert_goes_on(world)
    # The fixture sends the task back once before these rounds.
    assert_oldest_rounds_left_out(body, 301)
    assert "(cut: 300 of " in body


def test_all_long_things_at_once_fit(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    code_roles(world)
    world.save_config_with(check_command="make " + "c" * 70_000)
    world.save_zones(
        guards={"paths": ["src/sandbox"], "host_tests": TOO_LONG_COMMAND},
    )
    approved(world, MANY_GUARDS)
    world.steps(1)
    assert send_back()[0] == 0
    add_rounds(world, 300)
    world.agents.tree_of = commit_change(
        world.root, world.github.base, MANY_GUARDS | {"src/b.py": "b"}
    )
    world.agents.good()
    world.steps(3)
    body = assert_goes_on(world)
    assert f"This text describes commit `{world.task().head_sha}`." in body
    assert body.startswith(pull_text.WARNING_START) and FILES_NOTE in body
    assert command_left_out(70_000) in body
    assert "(cut: 300 of 70005 characters)" in body.partition("\n## Check\n")[2]
    vendor = evidence.work_warnings(world.store, world.task(), "main")
    assert vendor and warnings_of(body).strip() == "\n\n".join(vendor)
    assert_oldest_rounds_left_out(body, 301)


def test_long_command_for_the_host_that_fits_is_whole(world: World) -> None:
    command = "h" * 30_000
    world.save_zones(guards={"paths": ["src/sandbox"], "host_tests": command})
    approved(world, GUARD_CHANGE)
    world.steps(1)
    assert_described(world, warning(GUARD_FILES, 1, command_block(command)))


def test_sentence_about_a_cut_list_cuts_nothing_else(world: World) -> None:
    """The report fills its room to the last character, as without the sentence. The
    warning is longer than the place that a description always has for it."""

    def save_command(length: int) -> None:
        guards = {"paths": ["src/sandbox"], "host_tests": "h" * length}
        world.save_zones(guards=guards)

    save_command(10_000)
    world.store.add("Add zero", "x" * 70_000, allow_protected=True)
    world.agents.plan()
    world.agents.good()
    world.agents.tree_of = commit_change(world.root, world.github.base, MANY_GUARDS)
    world.steps(5)
    world.restart()
    task = world.task()
    assert task.base_sha is not None and task.head_sha is not None
    draft = world.loop.publisher._pull_body(
        task,
        evidence.passed_check(
            world.store, task, world.loop.config.workflow.check_command
        ),
        evidence._approval(world.store, task),
        world.loop.open_pull.protected(world.task(), task.base_sha, task.head_sha),
    )
    note = len(f"\n\n{FILES_NOTE}")
    before_notice = draft.index(f"\n\n{NOTICE}")
    free = 65_000 - (before_notice - note) - len(NOTICE) - 4 - len(report_of(draft))
    assert free > 0
    save_command(10_000 + free)
    world.steps(1)
    body = world.github.pulls[1]["body"]
    assert len(body) == 65_000 + note
    assert "(cut: 10000 of 70000 characters)" in body
    assert "h" * (10_000 + free) in body


def test_right_warning_of_each_form_stays() -> None:
    report = written_report(f"{COMMIT_SECTION}Text.\n\n")
    start = f"{pull_text.WARNING_START}\n"
    big = written_report(f"{COMMIT_SECTION}{'x' * 10_000}\n\n")
    small, long, too_long = (start + "w" * size for size in (10, 60_000, 70_000))
    cases = [
        ((small, start + "s"), report, small, report),
        ((long, start + "s"), big, long, REPORT_LEFT_OUT),
        ((too_long, small), report, small, report),
        ((too_long, long), big, long, REPORT_LEFT_OUT),
    ]
    for warnings, old, warned, rest in cases:
        body = corrected(f"{NOTICE}\n\n{old}", warnings)
        assert body == f"{warned}\n\n{NOTICE}\n\n{rest}"
        assert corrected(body, warnings) == body
    # The full text chose the short warning, although the whole one would fit.
    full = f"{start}s\n\n{NOTICE}\n\n{report}"
    assert corrected(full, (small, f"{start}s")) == full


@pytest.mark.parametrize("warned", [warning(["tools/a"]), ""], ids=["other", "none"])
@pytest.mark.parametrize("issue", [None, 9])
@pytest.mark.parametrize("reason", [REPORT_LEFT_OUT, REPORT_OTHER_COMMIT])
def test_next_correction_keeps_the_hint_about_the_report(
    reason: str, issue: int | None, warned: str
) -> None:
    closes = "" if issue is None else f"Closes #{issue}"
    old = "\n\n".join(filter(None, [warning(["Makefile"]), NOTICE, closes, reason]))
    body = corrected(old, (warned, warned), issue=issue)
    assert body == "\n\n".join(filter(None, [warned, NOTICE, closes, reason]))
    assert corrected(body, (warned, warned), issue=issue) == body


@pytest.mark.parametrize("warned", [warning(["Makefile"]), ""], ids=["warning", "no"])
@pytest.mark.parametrize(
    "interior",
    [
        "\n\n## Commit\n\nThis text describes commit `0000`.\n\n",
        "\n\nText.\n\n",
    ],
    ids=["other commit", "no commit"],
)
def test_right_warning_does_not_keep_a_report_of_another_commit(
    interior: str, warned: str
) -> None:
    old = "\n\n".join(filter(None, [warned, NOTICE, written_report(interior)]))
    body = corrected(old, (warned, warned), issue=9)
    expected = [warned, NOTICE, "Closes #9", REPORT_OTHER_COMMIT]
    assert body == "\n\n".join(filter(None, expected))
    assert corrected(body, (warned, warned), issue=9) == body


@pytest.mark.parametrize("issue", [None, 9])
def test_report_of_another_commit_that_does_not_fit_either(issue: int | None) -> None:
    """The reason is the commit, not the length."""
    closes = "" if issue is None else f"Closes #{issue}"
    report = written_report(f"\n\n{'x' * 60_000}\n\n")
    warned = f"{pull_text.WARNING_START}\n{'w' * 10_000}"
    body = corrected(f"{NOTICE}\n\n{report}", (warned, warned), issue=issue)
    expected = [warned, NOTICE, closes, REPORT_OTHER_COMMIT]
    assert body == "\n\n".join(filter(None, expected))


def test_report_that_does_not_fit_keeps_the_issue() -> None:
    report = written_report(f"{COMMIT_SECTION}{'x' * 60_000}\n\n")
    warned = f"{pull_text.WARNING_START}\n{'w' * 10_000}"
    body = corrected(f"{NOTICE}\n\n{report}", (warned, warned), issue=9)
    assert body == f"{warned}\n\n{NOTICE}\n\nCloses #9\n\n{REPORT_LEFT_OUT}"
    assert len(body) <= pull_text.GITHUB_BODY_LENGTH
    assert corrected(body, (warned, warned), issue=9) == body


def test_damaged_warning_is_removed_with_nothing_to_warn_of() -> None:
    report = written_report(f"{COMMIT_SECTION}Text.\n\n")
    old = f"{pull_text.WARNING_START}\nMine.\n\n{NOTICE}\n\n{report}"
    assert corrected(old, ("", "")) == f"{NOTICE}\n\n{report}"


@pytest.mark.usefixtures("linked_pull")
@pytest.mark.parametrize("edit", ["other text"])
def test_correction_without_the_report_keeps_the_issue(world: World, edit: str) -> None:
    pull = world.github.pulls[1]
    pull["body"] = HAND_EDITS[edit](pull["body"])
    world.save_zones(protected=["*.py"])
    world.github.move_base()
    world.loop.refresh()
    assert (world.task().state, world.task().not_before) == ("check", None)
    assert pull["body"] == f"{warning(['run-3.py'])}\n\n{NOTICE}\n\nCloses #9"


def test_quoted_mark_in_a_changed_report_is_no_warning(world: World) -> None:
    waiting_pull(world)
    pull = world.github.pulls[1]
    pull["body"] = HAND_EDITS["inside the report"](
        f"{pull['body']}\n\n{pull_text.WARNING_START}"
    )
    body = pull["body"]
    world.github.move_base()
    world.loop.refresh()
    assert world.task().state == "check"
    assert (pull["body"], world.github.edits) == (body, [])


@pytest.mark.parametrize("protected", [False, True], ids=["no warning", "warning"])
@pytest.mark.usefixtures("linked_pull")
def test_stop_after_a_push_and_a_moved_base_leave_out_the_old_report(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    protected: bool,
) -> None:
    if protected:
        world.save_zones(protected=["*.py"])
    assert send_back()[0] == 0
    world.agents.add("engineer", summary="Revised work.")
    world.agents.add("check")
    world.steps(2)
    old = world.github.pull(1)
    world.github.crash_after = "push"
    with pytest.raises(Crash):
        world.loop.step()
    assert world.github.pull(1).head != old.head
    assert report_of(world.github.pull(1).body) == report_of(old.body)
    edits = len(world.github.edits)

    world.github.move_base()
    world.restart()
    world.steps(1)
    body = world.github.pull(1).body
    start, separator, end = body.partition(f"{NOTICE}\n\n")
    assert separator and end == f"Closes #9\n\n{REPORT_OTHER_COMMIT}"
    assert start.startswith(pull_text.WARNING_START) if protected else start == ""
    assert (world.task().state, world.task().not_before) == ("check", None)
    assert world.github.edits[edits:] == [(1, body)]

    check_forward(world, reviewer=False)
    world.steps(1)
    assert world.task().state == "waits_merge"
    warned = start.removesuffix("\n\n")
    assert_described(world, warned)


def test_correction_before_the_push_keeps_the_report_of_the_earlier_commit(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revise(world, send_back, OPEN_CHANGE, GUARD_CHANGE)
    report = report_of(world.github.pulls[1]["body"])
    at_the_push: list[str] = []
    during_the_push(
        world,
        monkeypatch,
        lambda: at_the_push.append(world.github.pulls[1]["body"]),
    )
    world.steps(1)
    assert at_the_push == [f"{warning(GUARD_FILES, 1)}\n\n{NOTICE}\n\n{report}"]


def lose_the_first_answer(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    edit = world.github.edit_pull
    lost = len(world.github.edits) + 1

    def edit_and_lose(number: int, body: str) -> Pull:
        answer = edit(number, body)
        if len(world.github.edits) == lost:
            raise RunError("no response after GitHub saved the body")
        return answer

    monkeypatch.setattr(world.github, "edit_pull", edit_and_lose)


def test_lost_answer_of_the_warning_is_not_written_again(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revise(world, send_back, OPEN_CHANGE, GUARD_CHANGE)
    lose_the_first_answer(world, monkeypatch)
    world.steps(1)
    task = world.task()
    assert task.state == "publish" and task.not_before is not None
    assert world.github.pushed != {PULL_BRANCH: task.head_sha}
    world.clock.time = task.not_before
    world.steps(1)
    assert world.task().state == "waits_merge"
    # One edit for the warning and one for the report.
    assert len(world.github.edits) == 2


SAVED_BY_GITHUB: dict[str, Callable[[str], str]] = {
    "other notice": lambda body: body.replace("gets lost", "stays"),
    "more at the end": lambda body: f"{body}\n\nMine.",
}


@pytest.mark.parametrize("saved", SAVED_BY_GITHUB)
@pytest.mark.parametrize(
    "after", [GUARD_CHANGE, OPEN_CHANGE], ids=["warning", "report"]
)
def test_text_that_github_did_not_confirm_is_written_again(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    after: dict[str, str | None],
    saved: str,
) -> None:
    revise(world, send_back, OPEN_CHANGE, after | {"src/b.py": "b"})
    old_head = world.github.pushed[PULL_BRANCH]
    edit = world.github.edit_pull

    def save_another_text_once(number: int, body: str) -> Pull:
        if not world.github.edits:
            body = SAVED_BY_GITHUB[saved](body)
        return edit(number, body)

    monkeypatch.setattr(world.github, "edit_pull", save_another_text_once)
    world.steps(1)
    task = world.task()
    assert task.state == "publish" and task.not_before is not None
    assert task.note is not None and "the git host did not confirm" in task.note
    # Without a confirmed warning, nothing is pushed.
    pushed = old_head if after == GUARD_CHANGE else task.head_sha
    assert world.github.pushed == {PULL_BRANCH: pushed}

    world.clock.time = task.not_before
    world.steps(1)
    assert world.task().state == "waits_merge"
    assert_described(world, warning(GUARD_FILES, 1) if after == GUARD_CHANGE else "")


# A correction of the warning


@pytest.mark.parametrize(
    ("edit", "waits"),
    [("inside the report", False), ("other text", True)],
    ids=["inside the report-False", "other text-True"],
)
def test_warning_replaces_a_changed_text_while_the_work_is_carried(
    world: World, edit: str, waits: bool
) -> None:
    if waits:
        waiting_pull(world)
    else:
        open_before_merge(world)
    pull = world.github.pulls[1]
    pull["body"] = HAND_EDITS[edit](pull["body"])
    world.save_zones(protected=["*.py"])
    world.github.move_base()
    if waits:
        world.loop.refresh()
    else:
        world.steps(1)
    assert (world.task().state, world.task().not_before) == ("check", None)
    assert pull["body"] == f"{warning(['run-3.py'])}\n\n{NOTICE}"


def test_changed_text_is_replaced_by_the_warning() -> None:
    report = written_report(f"{COMMIT_SECTION}## Check\n\nText.\n\n")
    published = f"{NOTICE}\n\n{report}"
    warned = warning(["run-3.py"])
    for edit in ["inside the report", "empty", "other text"]:
        old = HAND_EDITS[edit](published)
        assert old != published, edit
        expected = f"{warned}\n\n{NOTICE}"
        assert corrected(old, (warned, warned)) == expected, edit
        closed = f"{expected}\n\nCloses #9"
        assert corrected(old, (warned, warned), issue=9) == closed, edit


def test_owner_decides_with_the_report_after_a_correction(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step stops right after the correction, so no new report comes."""
    code_roles(world)
    approved(world, {"src/a.py": "a"})
    world.github.fail = "merge"
    world.steps(1)
    world.github.fail = ""
    world.clock.time += timedelta(hours=1)
    old = world.github.pulls[1]["body"]
    assert "`claude-b`" in warnings_of(old)
    world.save_zones(protected=["src"])
    world.github.move_base()
    monkeypatch.setattr(world.loop.moved_base, "_carry_problems", lambda *_: ["no"])
    world.steps(1)
    assert world.task().state == "needs_owner"
    assert world.github.pulls[1]["body"] == f"{warning(['src/a.py'])}\n\n{old}"


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_correction_keeps_only_the_text_of_the_platform(
    world: World, line_end: str
) -> None:
    waiting_pull(world)
    pull = world.github.pulls[1]
    report = report_of(pull["body"])
    pull["body"] = f"Above.\n\n{report}\n\nBelow.".replace("\n", line_end)
    world.save_zones(protected=["*.py"])
    world.github.move_base()
    world.loop.refresh()
    warned = warning(["run-3.py"])
    assert pull["body"] == f"{warned}\n\n{NOTICE}\n\n{report}"
    check_forward(world, reviewer=False)
    world.steps(1)
    assert_described(world, warned)


def test_report_with_other_line_ends_in_a_quoted_text_stays(world: World) -> None:
    """The task has the line ends of another system."""
    world.save_config(reviewer=None)
    world.store.add("Add zero", "Support zero.\r\nAnd one.\r\r\nDone.")
    world.agents.plan()
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(5)
    body = world.github.pulls[1]["body"]
    assert "\r" not in body
    assert pull_text._proven_report(body) == report_of(body)


def written_report(interior: str) -> str:
    digest = sha256(interior.encode()).hexdigest()
    end = pull_text.REPORT_END.format(digest=digest)
    return pull_text.REPORT_BEGIN + interior + end


COMMIT = "c" * 40


# The start of a report that names this commit, as the platform writes it.
COMMIT_SECTION = f"\n\n## Commit\n\nThis text describes commit `{COMMIT}`.\n\n"


def corrected(
    body: str,
    warnings: tuple[str, str],
    *,
    issue: int | None = None,
    notice: str = NOTICE,
) -> str:
    """A correction while the PR has COMMIT."""
    return pull_text._corrected(body, warnings, notice, COMMIT, issue)


def test_proven_report() -> None:
    # An agent can quote the lines of the platform inside the report.
    quoted = f"{pull_text.REPORT_BEGIN}\n{pull_text.WARNING_START}"
    interior = f"\n\n{quoted}\n{pull_text.REPORT_END.format(digest='0' * 64)}\n\n"
    body = f"Above.\n\n{written_report(interior)}\n\nBelow."
    assert pull_text._proven_report(body) == written_report(interior)


@pytest.mark.parametrize(
    "damage",
    [
        lambda report: report.replace("Text.", "Mine."),
        lambda report: report.removeprefix(pull_text.REPORT_BEGIN),
        without_end_line,
        lambda _: "",
    ],
    ids=["changed", "no-begin-comment", "no-end-comment", "empty"],
)
def test_report_without_a_proof_is_not_kept(damage: Callable[[str], str]) -> None:
    assert pull_text._proven_report(damage(written_report("\n\nText.\n\n"))) == ""


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
@pytest.mark.parametrize("report", ["Text.", "Changed by hand."])
@pytest.mark.parametrize("warned", [warning(["Makefile"]), ""], ids=["warning", "no"])
def test_right_warning_needs_no_correction(
    warned: str, report: str, line_end: str
) -> None:
    proven = written_report(f"{COMMIT_SECTION}Text.\n\n").replace("Text.", report)
    body = "\n\n".join(filter(None, [warned, NOTICE, proven]))
    saved = body.replace("\n", line_end)
    assert corrected(saved, (warned, warned)) == body
