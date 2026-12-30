"""Whole loop: the base branch moves while a task runs (base_move.py)."""

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from commiteam.orchestrator import git as git_calls
from commiteam.orchestrator.git_host import MissingBranch
from commiteam.runner.process import RunError

from .world import (
    CHANGES,
    CO_AUTHORS,
    NO_SHARES,
    PULL_BRANCH,
    START,
    Crash,
    World,
    approved,
    assert_described,
    assert_nothing_published,
    assert_waits_for_the_owner,
    check_forward,
    commit,
    commit_change,
    commit_files,
    git,
    open_before_merge,
    quote,
    rename,
    save_merge_rule,
    save_role,
    say,
    status_and_digest,
    summary_part,
    summary_quotes,
    text,
    waiting_manual_pull,
    waiting_pull,
    warning,
)


def test_base_moved_without_a_pull(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    old = world.task()
    local_base = git(world.root, "rev-parse", "main")
    (world.root / "owner.txt").write_text("Local file")
    checkout = git(world.root, "status", "--porcelain")
    world.github.move_base()
    live = world.github.base
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.base_sha) == ("check", 0, live)
    assert task.branch and task.branch.startswith("agent/sync-")
    assert task.head_sha and old.head_sha and old.base_sha
    bare = task.base_moves[-1].old_head
    assert git(world.root, "rev-parse", f"{bare}^") == old.head_sha
    assert (
        git(world.root, "show", "-s", "--format=%P", task.head_sha) == f"{bare} {live}"
    )
    assert git(world.root, "rev-parse", "main") == local_base
    assert git(world.root, "status", "--porcelain") == checkout
    assert_nothing_published(world)
    message = (
        f"main moved from {old.base_sha[:12]} to {live[:12]}. "
        "The platform carried the work forward."
    )
    assert all(message in report for report in status_and_digest(world, command))
    check_forward(world, reviewer=False)
    world.steps(1)
    assert world.task().state == "merged"
    assert world.github.merges[0][:2] == (1, task.head_sha)
    assert len(world.github.pulls) == 1
    assert sum(role == "engineer" for role, _, _ in world.agents.calls) == 1
    assert {"run-3.py", "base0.py"} <= set(
        git(world.root, "ls-tree", "--name-only", task.head_sha).splitlines()
    )
    assert (
        message.replace(". The", ", PR #1. The") in status_and_digest(world, command)[1]
    )


@pytest.mark.parametrize("lost", ["", "push", "edit_pull"])
def test_base_moved_with_a_pull(world: World, lost: str) -> None:
    old = open_before_merge(world)
    body = world.github.pulls[1]["body"]
    world.github.pulls[1]["body"] = "Maintainer prefix.\n" + body + "\nOwner suffix."
    world.github.move_base()
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.pull) == ("check", 0, 1)
    assert task.pull_head == old.head_sha
    assert world.github.pushed == {PULL_BRANCH: old.head_sha}
    check_forward(world, reviewer=False)
    if lost:
        world.github.crash_after = lost
        with pytest.raises(Crash, match=lost):
            world.loop.step()
        saved = old.head_sha if lost == "push" else task.head_sha
        assert world.task().pull_head == saved
        assert world.github.pushed == {PULL_BRANCH: task.head_sha}
        world.restart()
    world.steps(1)
    assert world.task().state == "merged"
    assert world.task().attempt == 0
    assert world.github.pushed == {PULL_BRANCH: task.head_sha}
    assert list(world.github.pulls) == [1]
    assert world.github.merges[0][:2] == (1, task.head_sha)
    assert sum(role == "engineer" for role, _, _ in world.agents.calls) == 1
    # Not the message of the merge commit of the platform.
    assert world.github.merge_texts == [f"run-3\n\n{CO_AUTHORS}"]
    body = world.github.pulls[1]["body"]
    assert_described(world)
    assert f"This text describes commit `{task.head_sha}`." in body


@pytest.mark.parametrize("with_pull", [False, True])
def test_conflict_after_base_moves(
    world: World, command: Callable[..., tuple[int, str]], with_pull: bool
) -> None:
    base = commit_files(world, world.github.base, {"src/x.py": 'value = "old"'})
    world.github.base = base
    world.agents.tree_of = commit_files(
        world, base, {"src/x.py": 'value = "task"', "src/t.py": "task = 1"}
    )
    if with_pull:
        old = open_before_merge(world)
    else:
        world.planned()
        world.agents.good()
        world.steps(3)
        old = world.task()
    live = commit_files(
        world, base, {"src/x.py": 'value = "main"', "src/m.py": "main = 1"}
    )
    world.github.base = live
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.base_sha) == ("implement", 0, live)
    assert task.feedback and task.branch and task.head_sha and old.branch
    assert task.base_moves[0].conflicts == ("src/x.py",)
    assert '+value = "task"' in task.feedback and '+value = "main"' in task.feedback
    marker_file = git(world.root, "show", f"{task.head_sha}:src/x.py")
    assert "<<<<<<<" in marker_file and ">>>>>>>" in marker_file
    assert git(world.root, "rev-parse", old.branch) == old.head_sha
    assert git(world.root, "show", f"{task.head_sha}:src/t.py") == "task = 1"
    assert git(world.root, "show", f"{task.head_sha}:src/m.py") == "main = 1"
    for report in status_and_digest(world, command):
        assert f"main moved from {base[:12]} to {live[:12]}" in report
        assert "to the engineer (src/x.py)" in report
        if with_pull:
            assert f"to {live[:12]}, PR #1" in report
    if with_pull:
        assert world.github.pushed[PULL_BRANCH] == old.head_sha

    world.agents.tree_of = commit_files(
        world, task.head_sha, {"src/x.py": 'value = "task and main"'}
    )
    world.agents.add("engineer", summary="I resolved it.")
    world.steps(1)
    role, prompt, branch = world.agents.calls[-1]
    assert (role, branch) == ("engineer", task.branch)
    assert quote(task.feedback) in prompt and "Support zero" in prompt
    resolved = world.task().head_sha
    assert (
        resolved
        and git(world.root, "show", f"{resolved}:src/x.py") == 'value = "task and main"'
    )
    assert git(world.root, "show", f"{resolved}:src/t.py") == "task = 1"
    assert git(world.root, "show", f"{resolved}:src/m.py") == "main = 1"
    check_forward(world)
    review = world.agents.calls[-1][1]
    assert summary_quotes(review) == ["I resolved it."]
    assert f"about commit {resolved}." in review
    world.steps(1)
    assert (world.task().state, world.task().attempt) == ("merged", 0)
    assert world.github.merges[0][:2] == (1, resolved)
    assert list(world.github.pulls) == [1]
    if with_pull:
        assert world.github.pushed == {PULL_BRANCH: resolved}


RULES = [f"rule {number}" for number in range(20)]


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("AGENTS.md", "always closed"),
        (".gitlab/rules.md", "always closed"),
        ("tools/rules.md", "no permission"),
        ("docs/rules.md", "outside the write zone"),
    ],
)
@pytest.mark.parametrize("conflict", [False, True])
@pytest.mark.parametrize("waits", [False, True])
def test_moved_file_does_not_carry_work_to_a_closed_path(
    world: World, path: str, reason: str, conflict: bool, waits: bool
) -> None:
    """Main moves an open file out of the open zone. Git puts the change of the task
    into the new file, which this task may not change."""
    world.github.base = start = commit_change(
        world.root, world.github.base, {"src/rules.md": text(RULES)}
    )
    world.agents.tree_of = commit_change(
        world.root, start, {"src/rules.md": text(["changed by the task", *RULES[1:]])}
    )
    if waits:
        waiting_pull(world)
    else:
        world.planned()
        world.agents.good()
        world.steps(3)
    old = world.task()
    moved = ["changed by main", *RULES[1:]] if conflict else RULES
    world.github.base = commit_change(
        world.root, start, {"src/rules.md": None, path: text(moved)}
    )
    calls = len(world.agents.calls)
    if waits:
        world.loop.refresh()
    else:
        world.steps(1)
    task = world.task()
    assert task.state == "needs_owner"
    assert task.note is not None and f"{path}: " in task.note and reason in task.note
    assert (task.head_sha, task.base_moves) == (old.head_sha, ())
    assert len(world.agents.calls) == calls
    assert world.github.pushed == ({PULL_BRANCH: old.head_sha} if waits else {})


def test_moved_file_with_the_permission_is_carried(world: World) -> None:
    world.github.base = start = commit_change(
        world.root, world.github.base, {"src/rules.md": text(RULES)}
    )
    approved(world, {"src/rules.md": text(["changed by the task", *RULES[1:]])})
    world.github.base = commit_change(
        world.root, start, {"src/rules.md": None, "tools/rules.md": text(RULES)}
    )
    world.steps(1)
    check_forward(world, reviewer=False)
    world.steps(1)
    assert_waits_for_the_owner(world, 1)
    assert world.github.pulls[1]["body"].startswith(warning(["tools/rules.md"]))


def test_conflict_in_a_file_that_became_protected_stops(world: World) -> None:
    """The engineer could not commit a resolution, so it does not even start."""
    world.github.base = start = commit_change(
        world.root, world.github.base, {"src/a.py": "old"}
    )
    approved(world, {"src/a.py": "task"}, allow_protected=False)
    world.save_zones(protected=["src/a.py"])
    world.github.base = commit_change(world.root, start, {"src/a.py": "main"})
    world.steps(1)
    task = world.task()
    assert task.state == "needs_owner"
    assert task.note is not None and "src/a.py: protected" in task.note


@pytest.mark.parametrize(
    ("lines", "new", "reason"),
    [
        (["changed", *RULES[1:]], b"src/log.jsonl", "old lines changed"),
        ([*RULES, "added"], b"src/log.jsonl", None),
        (["changed", *RULES[1:]], b"src/\xff.md", "the name is not UTF-8"),
    ],
    ids=["append-only", "append-only, new line", "not UTF-8"],
)
def test_carried_work_follows_all_rules_of_a_run(
    world: World, lines: list[str], new: bytes, reason: str | None
) -> None:
    """Not only the zone of the new path counts, also its name and content."""
    save_role(world.roles, "engineer", "claude", "zones", append=["src/log.jsonl"])
    world.github.base = start = commit_change(
        world.root, world.github.base, {"src/rules.md": text(RULES)}
    )
    approved(world, {"src/rules.md": text(lines)}, allow_protected=False)
    calls = len(world.agents.calls)
    world.github.base = rename(world.root, start, "src/rules.md", new)
    world.steps(1)
    task = world.task()
    assert len(world.agents.calls) == calls
    if reason is None:
        assert task.state == "check"
        return
    assert task.state == "needs_owner"
    assert task.note is not None and reason in task.note


@pytest.mark.parametrize("new", [b"src/log.jsonl", b"src/\xff.md"])
def test_conflict_that_nobody_may_resolve_stops(world: World, new: bytes) -> None:
    save_role(world.roles, "engineer", "claude", "zones", append=["src/log.jsonl"])
    world.github.base = start = commit_change(
        world.root, world.github.base, {"src/rules.md": text(RULES)}
    )
    approved(world, {"src/rules.md": text([*RULES, "task"])})
    main = commit_change(world.root, start, {"src/rules.md": text([*RULES, "main"])})
    world.github.base = rename(world.root, main, "src/rules.md", new)
    world.steps(1)
    task = world.task()
    assert task.state == "needs_owner" and task.base_moves == ()
    assert task.note is not None
    assert "old lines changed" in task.note or "not UTF-8" in task.note


@pytest.mark.parametrize("main", [["1", "2"], ["1", "9"], None])
def test_conflict_in_an_append_only_file_stops(
    world: World, main: list[str] | None
) -> None:
    """To take out a marker is to change an old line, so no engineer can do it. Git can
    also put the first marker after all lines of main."""
    path = "src/log.jsonl"
    save_role(world.roles, "engineer", "claude", "zones", append=[path])
    world.github.base = start = commit_change(
        world.root, world.github.base, {path: text(["1"])}
    )
    approved(world, {path: text(["1", "2", "3"])})
    world.github.base = commit_change(
        world.root, start, {path: text(main) if main else None}
    )
    calls = len(world.agents.calls)
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.base_moves) == ("needs_owner", 0, ())
    assert task.note is not None and f"{path}: a conflict" in task.note
    assert len(world.agents.calls) == calls


@pytest.mark.parametrize(
    "result", ["rewritten", "empty", "deleted", "error", "missing"]
)
def test_when_the_work_cannot_move(
    world: World, monkeypatch: pytest.MonkeyPatch, result: str
) -> None:
    old = open_before_merge(world)
    assert old.head_sha and old.base_sha
    world.github.move_base()

    def missing_branch(*_: object) -> str:
        raise MissingBranch("main was deleted")

    def fail_merge(*_: object) -> None:
        raise RunError("git merge-tree could not run")

    if result == "rewritten":
        world.github.base = git(
            world.root, "commit-tree", "main^{tree}", "-m", "new root"
        )
    elif result == "empty":
        world.github.base = old.head_sha
    elif result == "deleted":
        monkeypatch.setattr(world.github, "fetch", missing_branch)
    elif result == "error":
        monkeypatch.setattr(git_calls, "merge_tree", fail_merge)
    elif result == "missing":
        objects = world.root / ".git/objects"
        (objects / old.base_sha[:2] / old.base_sha[2:]).unlink()
    world.steps(1)
    task = world.task()
    assert task.state == ("publish" if result == "error" else "needs_owner")
    assert (task.not_before is not None) == (result == "error")
    assert task.note and old.base_sha and old.base_sha[:12] in task.note
    if result != "deleted":
        assert world.github.base[:12] in task.note
    reason = {
        "rewritten": "was rewritten",
        "empty": "already has all the changes",
        "deleted": "no longer exists",
        "error": "could not run",
        "missing": "A saved commit is missing",
    }
    assert reason[result] in task.note and "PR #1" in task.note
    assert (task.head_sha, task.attempt, task.base_moves) == (old.head_sha, 0, ())
    assert world.github.pulls[1]["state"] == "open" and world.github.merges == []
    assert world.github.pushed == {PULL_BRANCH: old.head_sha}


def test_unreadable_pull_pauses_after_base_moves(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = open_before_merge(world)
    assert old.base_sha
    world.github.move_base()
    fetch = world.github.fetch

    def fail_after_fetch(*args: Any) -> str:
        live = fetch(*args)
        world.github.fail = "pull"
        return live

    monkeypatch.setattr(world.github, "fetch", fail_after_fetch)
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.head_sha) == ("publish", 0, old.head_sha)
    assert task.base_moves == () and task.not_before is not None
    assert task.note and "Could not carry the work forward" in task.note
    assert old.base_sha[:12] in task.note and world.github.base[:12] in task.note
    assert world.github.pushed == {PULL_BRANCH: old.head_sha}

    world.github.fail = ""
    monkeypatch.setattr(world.github, "fetch", fetch)
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    assert world.task().state == "check"


@pytest.mark.parametrize("failure", ["check", "review"])
def test_failed_validation_after_base_moves(world: World, failure: str) -> None:
    old = open_before_merge(world)
    world.github.move_base()
    world.steps(1)
    world.agents.add("check", status="failed")
    world.steps(1)
    attempts = 1
    if failure == "review":
        # The repair has no approval, so it is reviewed.
        world.agents.add("engineer")
        world.agents.add("check")
        world.agents.add("reviewer", summary=CHANGES)
        world.steps(3)
        attempts = 2
    assert (world.task().state, world.task().attempt) == ("implement", attempts)
    assert world.github.pushed == {PULL_BRANCH: old.head_sha}
    assert world.github.merges == []


@pytest.mark.parametrize("foreign", ["head", "base", "base_after_fetch"])
def test_changed_pull_cannot_be_updated_after_base_moves(
    world: World, monkeypatch: pytest.MonkeyPatch, foreign: str
) -> None:
    old = open_before_merge(world)
    world.github.move_base()
    world.steps(1)
    check_forward(world, reviewer=False)
    if foreign == "head":
        assert old.head_sha
        world.github.pushed[PULL_BRANCH] = commit(world.root, old.head_sha, "foreign")
    elif foreign == "base":
        world.github.pulls[1]["base"] = "other"
    else:
        fetch = world.github.fetch

        def retarget_after_fetch(*args: Any) -> str:
            live = fetch(*args)
            world.github.pulls[1]["base"] = "other"
            return live

        monkeypatch.setattr(world.github, "fetch", retarget_after_fetch)
    pushed = dict(world.github.pushed)
    world.steps(1)
    assert world.task().state == "needs_owner"
    assert world.github.pushed == pushed and world.github.merges == []


def test_closed_pull_goes_to_the_owner(world: World) -> None:
    world.planned()
    world.agents.good()
    world.github.fail = "merge"
    world.steps(4)
    world.github.pulls[1]["state"] = "closed"
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    assert world.task().state == "needs_owner"


def test_conflict_goes_to_the_owner(world: World) -> None:
    world.planned()
    world.agents.good()
    world.github.mergeable = False
    world.steps(4)
    task = world.task()
    assert task.state == "needs_owner"
    assert task.note is not None and "conflict" in task.note


@pytest.mark.parametrize("revision", [False, True])
def test_base_moved_before_the_pull_waits(
    world: World,
    command: Callable[..., tuple[int, str]],
    send_back: Callable[..., tuple[int, str]],
    revision: bool,
) -> None:
    old = world.github.base
    if revision:
        waiting_pull(world)
        assert send_back()[0] == 0
    else:
        world.save_config(reviewer=None)
        world.planned()
    world.agents.add("engineer")
    world.steps(1)
    world.github.move_base()
    moved_at = world.clock.time
    world.agents.add("check")
    world.steps(2)

    check_forward(world, reviewer=False)
    world.steps(1)
    task = world.task()
    assert task.state == "waits_merge"
    run = world.store.runs(START, world.clock.time + timedelta(seconds=1))[-1]
    assert run.step == "check"
    assert run.artifact.started_at > moved_at
    assert (run.artifact.status, run.artifact.input_sha) == ("ok", task.head_sha)
    assert task.base_sha == world.github.base != old
    assert task.merge_warning is None
    for report in status_and_digest(world, command):
        assert f"main moved from {old[:12]} to {world.github.base[:12]}" in report
        assert "carried the work forward" in report


@pytest.mark.parametrize("reviewer", [None, "reviewer"])
def test_base_moves_while_the_pull_waits(world: World, reviewer: str | None) -> None:
    old_head = waiting_pull(world, reviewer)
    history = world.store.timeline(1)
    world.loop.refresh()
    assert world.store.timeline(1) == history
    world.github.move_base()
    world.loop.refresh()
    assert world.task().base_sha == world.github.base
    assert world.github.pushed == {PULL_BRANCH: old_head}
    work, ready = world.store.timeline(1)[len(history) :]
    assert (history[-1].kind, work.kind, work.step) == (
        "manual_merge",
        "work",
        "waits_merge",
    )
    assert (ready.kind, ready.step, ready.cause) == ("queue", "check", "base_moved")

    world.restart()
    check_forward(world, reviewer=reviewer is not None)
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull, task.attempt) == ("waits_merge", 1, 0)
    assert task.head_sha != old_head
    assert world.github.pushed == {PULL_BRANCH: task.head_sha}
    assert world.github.merges == []
    assert list(world.github.pulls) == [1]
    assert sum(role == "engineer" for role, _, _ in world.agents.calls) == 1


def hold_queue(world: World) -> int:
    id = world.add()
    assert world.store.update(
        world.task(id), state="design", base_sha=world.github.base
    )
    return id


@pytest.mark.parametrize(
    ("change", "state"),
    [
        ("base_back", "waits_merge"),
        ("merged", "merged"),
        ("closed", "cancelled"),
        ("send_back", "implement"),
        ("other_head", "waits_merge"),
        ("other_base", "waits_merge"),
        ("check_command", "waits_merge"),
        ("missing_base", "waits_merge"),
    ],
)
def test_base_warning_goes_away(
    world: World,
    command: Callable[..., tuple[int, str]],
    send_back: Callable[..., tuple[int, str]],
    change: str,
    state: str,
) -> None:
    checked = waiting_pull(world)
    held = hold_queue(world)
    old = world.github.base
    world.github.move_base()
    world.loop.refresh()
    assert all("Warning:" in report for report in status_and_digest(world, command))

    if change == "base_back":
        world.github.base = old
    elif change == "send_back":
        assert send_back()[0] == 0
    elif change == "other_head":
        world.github.pushed[PULL_BRANCH] = commit(world.root, checked, "another commit")
    elif change == "other_base":
        world.github.pulls[1]["base"] = "other"
    elif change == "check_command":
        world.save_config_with(check_command="make strict")
    elif change == "missing_base":
        assert world.store.update(world.task(), base_sha=None)
    else:
        world.github.pulls[1]["state"] = change
    world.loop.refresh()
    assert world.task().state == state
    assert world.task().merge_warning is None
    assert world.store.update(world.task(held), state="cancelled")
    status, digest = status_and_digest(world, command)
    assert "Warning:" not in status and "Warning:" not in digest
    if state in ("merged", "cancelled"):
        assert status == f"{NO_SHARES}No unfinished tasks.\n"


@pytest.mark.parametrize("failure", ["fetch", "pull"])
def test_failed_lookup_keeps_the_warning(
    world: World, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    waiting_pull(world)
    hold_queue(world)
    old = world.github.base
    world.github.move_base()
    world.github.fail = failure
    world.loop.refresh()
    assert world.task().base_warning is None

    world.github.fail = ""
    world.loop.refresh()
    warned = world.task()
    assert warned.base_warning is not None

    caplog.clear()
    world.github.base = old
    world.github.fail = failure
    world.loop.refresh()
    assert world.task() == warned
    assert any(
        "no network" in record.message and record.levelno == logging.WARNING
        for record in caplog.records
    )

    world.github.fail = ""
    world.loop.refresh()
    assert world.task().base_warning is None


@pytest.mark.usefixtures("revision")
def test_failed_base_lookup_pauses_before_publication(world: World) -> None:
    old = world.task()
    world.github.fail = "fetch"
    world.steps(1)
    task = world.task()
    assert task.state == "publish" and task.not_before is not None
    assert task.head_sha == old.head_sha and task.attempt == old.attempt
    assert world.github.pushed[PULL_BRANCH] == old.pull_head
    assert task.note is not None and "fetch: no network" in task.note


@pytest.mark.usefixtures("revision")
def test_failed_entry_warning_does_not_pause_publication(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = world.github.fetch

    def fail_after_push(*args: Any) -> str:
        if world.github.edits:
            raise RunError("fetch: no network")
        return fetch(*args)

    monkeypatch.setattr(world.github, "fetch", fail_after_push)
    world.steps(1)
    task = world.task()
    assert (task.state, task.not_before, task.base_warning) == (
        "waits_merge",
        None,
        None,
    )
    assert world.github.pushed[PULL_BRANCH] == task.head_sha


KEPT_NOTICE = (
    "**This review was made before the last move of `main`.** It is about commit `{}`."
)


def runs_of(world: World, role: str) -> int:
    return sum(called == role for called, _, _ in world.agents.calls)


def test_waiting_pull_keeps_its_approval_when_the_base_moves_twice(
    world: World,
) -> None:
    approved(world, {"Makefile": "a"})
    world.steps(1)
    assert_waits_for_the_owner(world, 1)
    reviewed = world.task().head_sha
    assert "before the last move" not in world.github.pulls[1]["body"]
    for _ in range(2):
        world.github.move_base()
        world.loop.refresh()
        check_forward(world, reviewer=False)
        world.steps(1)
        assert_waits_for_the_owner(world, 1)
        head = world.task().head_sha
        assert world.github.pushed == {PULL_BRANCH: head}
        body = world.github.pulls[1]["body"]
        assert KEPT_NOTICE.format(reviewed) in body
        assert f"This text describes commit `{head}`." in body
        assert (
            f"the result is commit `{head}`. The check passed on this result, "
            "and no new review ran."
        ) in body
        assert "Looks right." in body
    assert world.task().attempt == 0
    assert (runs_of(world, "engineer"), runs_of(world, "reviewer")) == (1, 1)
    assert list(world.github.pulls) == [1]


def test_each_waiting_pull_keeps_its_own_approval(world: World) -> None:
    approved(world, {"Makefile": "a"})
    world.steps(1)
    second = world.add(allow_protected=True)
    world.agents.plan()
    world.agents.good()
    world.agents.tree_of = commit_change(world.root, world.github.base, {"tools": "b"})
    world.steps(6)
    reviewed = [world.task(id).head_sha for id in (1, second)]
    world.github.move_base()
    for turn, other in ((1, second), (second, 1)):
        world.loop.refresh()
        assert world.task(turn).state == "check"
        assert world.task(other).state == "waits_merge"
        world.agents.add("check")
        world.steps(2)
        assert world.task(turn).state == "waits_merge"
    for id, commit_id in zip((1, second), reviewed, strict=True):
        assert KEPT_NOTICE.format(commit_id) in world.github.pulls[id]["body"]
    assert runs_of(world, "reviewer") == 2


def test_restarts_keep_the_approval(world: World) -> None:
    approved(world, {"src/a.py": "a"})
    world.github.move_base()
    world.steps(1)
    world.restart()
    check_forward(world, reviewer=False)
    world.restart()
    world.steps(1)
    assert world.task().state == "merged"
    assert (runs_of(world, "check"), runs_of(world, "reviewer")) == (2, 1)
    assert len(world.github.merges) == 1


def test_repair_needs_a_review_that_later_moves_keep(world: World) -> None:
    old = open_before_merge(world)
    world.github.move_base()
    world.steps(1)
    world.agents.add("check", status="failed")
    world.steps(1)
    assert world.github.pushed == {PULL_BRANCH: old.head_sha}
    world.agents.good()
    world.github.fail = "merge"
    world.steps(4)
    repaired = world.task().head_sha
    assert runs_of(world, "reviewer") == 2
    assert world.github.pushed == {PULL_BRANCH: repaired}
    assert "before the last move" not in world.github.pulls[1]["body"]

    world.github.fail = ""
    world.clock.time += timedelta(hours=1)
    world.github.move_base()
    world.steps(1)
    check_forward(world, reviewer=False)
    world.steps(1)
    assert world.task().state == "merged"
    assert KEPT_NOTICE.format(repaired) in world.github.pulls[1]["body"]


def test_revision_after_a_kept_approval_is_reviewed(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    approved(world, {"Makefile": "a"})
    world.steps(1)
    world.github.move_base()
    world.loop.refresh()
    check_forward(world, reviewer=False)
    world.steps(1)
    assert send_back()[0] == 0
    world.agents.good()
    world.steps(4)
    assert_waits_for_the_owner(world, 1)
    assert runs_of(world, "reviewer") == 2
    assert "before the last move" not in world.github.pulls[1]["body"]


@pytest.mark.parametrize("step", ["review", "check"])
@pytest.mark.parametrize("name", ["retry", "answer"])
def test_requested_review_is_not_replaced_by_the_kept_approval(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    step: str,
) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    work = world.task().head_sha
    assert work
    work = git(world.root, "rev-parse", f"{work}^")
    world.github.move_base()
    world.steps(1)
    check_forward(world, reviewer=False)
    # The publishing stops before a PR: somebody rewrote main.
    good = world.github.base
    world.github.base = git(world.root, "commit-tree", "main^{tree}", "-m", "new root")
    world.steps(1)
    assert (world.task().state, world.task().pull) == ("needs_owner", None)
    world.github.base = good

    if name == "answer":
        say(monkeypatch, "Look again.")
    assert command(name, "1", "--from", step)[0] == 0
    if step == "check":
        check_forward(world, reviewer=False)
        assert world.task().state == "review"
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(1)
    assert world.task().state == "needs_owner"
    assert runs_of(world, "reviewer") == 2
    assert world.github.merges == []
    prompt = world.agents.calls[-1][1]
    assert ("Look again." in prompt) == (name == "answer")
    # The reviewer of a commit with a merge reads what the summary does not cover.
    summary = summary_part(prompt)
    assert f"about commit {work}." in summary
    assert "later commits" in summary


def test_new_check_command_runs_before_the_kept_approval_counts(
    world: World,
) -> None:
    approved(world, {"src/a.py": "a"})
    world.github.move_base()
    world.steps(1)
    check_forward(world, reviewer=False)
    world.save_config_with(check_command="make strict")
    world.steps(1)
    assert (world.task().state, world.github.merges) == ("check", [])
    check_forward(world, reviewer=False)
    assert world.agents.calls[-1][1] == "make strict"
    world.steps(1)
    assert world.task().state == "merged"
    assert runs_of(world, "reviewer") == 1


def test_scheduled_review_still_runs_after_a_clean_move(world: World) -> None:
    """An older version of the platform scheduled it."""
    approved(world, {"src/a.py": "a"})
    world.github.move_base()
    world.steps(1)
    assert world.store.update(world.task(), state="review")
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(1)
    assert (world.task().state, world.github.merges) == ("implement", [])


def test_move_that_is_not_recorded_keeps_no_approval(world: World) -> None:
    approved(world, {"src/a.py": "a"})
    world.github.move_base()
    world.steps(1)
    assert world.store.update(world.task(), base_moves=())
    world.agents.add("check")
    world.steps(1)
    assert (world.task().state, world.github.merges) == ("review", [])


@pytest.mark.parametrize("rule", ["manual", "auto"])
def test_approved_pull_of_a_manual_project_waits_after_a_base_move(
    world: World, rule: str
) -> None:
    old_head = waiting_manual_pull(world)
    save_merge_rule(world, rule)
    world.github.move_base()
    world.loop.refresh()
    check_forward(world, reviewer=False)

    world.steps(1)

    task = world.task()
    assert (task.state, task.pull) == ("waits_merge", 1)
    assert task.head_sha != old_head
    assert world.github.pushed == {PULL_BRANCH: task.head_sha}
    assert list(world.github.pulls) == [1]
    assert runs_of(world, "reviewer") == 1
    assert world.github.merges == []
