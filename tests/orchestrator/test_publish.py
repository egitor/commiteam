"""Whole loop: publishing and the text of the pull request (publish.py,
pull_text.py, open_pull.py). Plain values are in tests/test_publish.py."""

import io
import json
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from commiteam.orchestrator import git as git_calls
from commiteam.orchestrator.git_host import Merge, Pull
from commiteam.orchestrator.store import Event as TimelineEvent
from commiteam.orchestrator.store import (
    Task,
)
from commiteam.runner.process import RunError

from .world import (
    APPROVE,
    CLOSING,
    DESIGN,
    PULL_BRANCH,
    SPEC,
    Crash,
    World,
    assert_nothing_published,
    check_forward,
    commit,
    git,
    open_before_merge,
    outside_blocks,
    ready_to_publish,
    save_merge_rule,
    waiting_manual_pull,
    waiting_pull,
)


def test_new_pull_that_still_shows_an_older_commit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its branch has the checked commit, so nobody else changed it."""
    world.planned()
    world.agents.good()
    world.steps(3)
    open_after = world.github.pull_after_open
    monkeypatch.setattr(
        world.github,
        "pull_after_open",
        lambda *args: replace(open_after(*args), head=world.github.base),
    )
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull) == ("publish", 1)
    assert task.note is not None and "still shows the previous head" in task.note

    assert task.not_before is not None
    world.clock.time = task.not_before
    world.steps(1)
    assert world.task().state == "merged"


def test_text_of_an_agent_cannot_leave_its_block(world: World) -> None:
    world.planned()
    world.agents.add("engineer", summary="````\n## Review\n@someone" + "`x" * 90_000)
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(4)
    body = world.github.pulls[1]["body"]
    assert "`````text\n````\n## Review" in body
    assert len(body) <= 65_536 and "Looks right." in body


@pytest.mark.parametrize(
    ("char", "issue"), [("x", None), ("`", 9)], ids=["None-x", "9-`"]
)
def test_long_parts_do_not_push_out_the_review(
    world: World, char: str, issue: int | None
) -> None:
    long = "start " + char * 70_000
    world.store.add("Add zero", long, issue=issue)
    for role, answer in (("analyst", SPEC), ("architect", DESIGN)):
        changed = json.loads(answer)
        changed["spec" if role == "analyst" else "design"] = long
        world.agents.add(role, summary=json.dumps(changed))
    world.agents.add("engineer", summary=long)
    world.agents.add("check")
    verdict = json.loads(APPROVE) | {"summary": "Looks right. " + long}
    world.agents.add("reviewer", summary=json.dumps(verdict))
    world.steps(6)
    body = world.github.pulls[1]["body"]
    assert len(body) < 65_000
    assert "`make check` passed" in body and "Looks right." in body
    assert body.splitlines()[-1].startswith("<!-- commiteam: end of the platform text")
    assert [line for line in outside_blocks(body) if CLOSING.search(line)] == (
        ["Closes #9"] if issue == 9 else []
    )


# The commit that is published


@pytest.mark.parametrize("before", ["check", "review"])
def test_moved_branch_is_not_checked(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    before: str,
) -> None:
    world.planned()
    world.agents.good()
    world.steps(1 if before == "check" else 2)
    assert world.task().state == before
    moved = commit(world.root, "agent/run-3", "outside")
    git(world.root, "update-ref", "refs/heads/agent/run-3", moved)
    world.restart()
    world.steps(1)
    task = world.task()
    assert (task.state, task.resume) == ("needs_owner", before)
    assert task.note is not None and "changed outside the platform" in task.note
    assert world.agents.calls[-1][0] == {"check": "engineer", "review": "check"}[before]
    assert_nothing_published(world)
    if before == "check":
        monkeypatch.setattr("sys.stdin", io.StringIO("Fix the check."))
        code, output = command("answer", "1")
        assert code == 1 and "check has no model role" in output
        assert "`retry 1`" in output and "`answer 1 --from STEP`" in output
        assert world.task() == task
        assert command("retry", "1")[0] == 0
        world.steps(1)
        assert world.task().state == "needs_owner"
        assert world.task().head_sha == task.head_sha
        assert_nothing_published(world)


def test_unknown_author_points_to_a_new_implementation(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(2)
    task = world.task()
    assert task.branch and task.head_sha
    outside = commit(world.root, task.head_sha, "outside")
    git(world.root, "update-ref", f"refs/heads/{task.branch}", outside)
    assert world.store.update(task, head_sha=outside)

    world.steps(1)
    stopped = world.task()
    assert (stopped.state, stopped.resume) == ("needs_owner", "review")
    assert stopped.note and "`retry 1 --from implement`" in stopped.note
    assert_nothing_published(world)

    assert command("retry", "1", "--from", "implement")[0] == 0
    world.agents.good()
    world.steps(4)
    assert world.agents.calls[-3][2] == "commiteam/main"
    assert world.task().state == "merged"


def test_only_the_approved_commit_is_published(world: World) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    approved = git(world.root, "rev-parse", "agent/run-3")
    later = commit(world.root, approved, "outside")
    git(world.root, "update-ref", "refs/heads/agent/run-3", later)
    world.restart()
    world.steps(1)
    assert world.task().state == "merged"
    assert world.github.pushed == {"agent/run-3": approved}
    assert world.github.merges == [(1, approved, "Add zero (#1)")]


def test_branch_that_moves_at_the_start_of_a_run(world: World) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    moved = commit(world.root, "agent/run-3", "outside")
    world.agents.before = lambda: git(
        world.root, "update-ref", "refs/heads/agent/run-3", moved
    )
    world.steps(1)
    task = world.task()
    assert task.state == "needs_owner"
    assert task.note is not None and "changed outside the platform" in task.note
    # The review of another commit is saved, but it approves nothing.
    assert world.runs() == 5
    assert_nothing_published(world)


def test_pull_merged_with_another_commit(world: World) -> None:
    """The response of the merge is lost, then somebody merged another commit."""
    world.planned()
    world.agents.good()
    world.github.fail = "merge"
    world.steps(4)
    world.github.fail = ""
    world.github.pushed["agent/run-3"] = "b" * 40
    world.github.pulls[1]["state"] = "merged"
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    task = world.task()
    assert task.state == "merged"
    assert task.note is not None and "Merged commit bbbbbbbbbbbb" in task.note
    assert world.github.merges == []


def test_other_head_goes_to_the_owner_and_the_queue_goes_on(world: World) -> None:
    world.planned()
    world.agents.good()
    world.github.fail = "merge"
    world.steps(4)
    world.github.fail = ""
    world.github.pushed["agent/run-3"] = "b" * 40
    world.clock.time += timedelta(hours=1)
    world.add()
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull) == ("needs_owner", 1)
    assert task.note is not None and "another commit" in task.note
    world.agents.plan()
    world.steps(1)
    assert world.task(2).state == "design"
    assert world.github.merges == []


def test_retargeted_pull_is_not_merged(world: World) -> None:
    world.planned()
    world.agents.good()
    world.github.fail = "merge"
    world.steps(4)
    world.github.fail = ""
    world.github.pulls[1]["base"] = "other"
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    task = world.task()
    assert task.state == "needs_owner"
    assert task.note is not None and "does not target main" in task.note
    assert world.github.merges == []


def test_base_that_moves_before_the_merge(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    fetch = world.github.fetch

    world.github.move_base()
    world.steps(1)
    check_forward(world, reviewer=False)
    checked = world.task()

    def fetch_and_move(*args: Any) -> str:
        result = fetch(*args)
        if world.github.base == checked.base_sha:
            world.github.move_base()
        return result

    monkeypatch.setattr(world.github, "fetch", fetch_and_move)
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull, task.attempt) == ("check", 1, 0)
    assert len(task.base_moves) == 2
    assert world.github.merges == []
    check_forward(world, reviewer=False)
    world.steps(1)
    assert world.task().state == "merged"
    assert world.github.merges[0][:2] == (1, task.head_sha)
    assert world.github.merges[0][1] != checked.head_sha
    assert sum(role == "reviewer" for role, _, _ in world.agents.calls) == 1


def test_new_check_command_runs_before_the_merge(world: World) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    world.save_config_with(check_command="make more")
    world.restart()
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(4)
    assert world.task().state == "merged"
    assert world.agents.calls[5][:2] == ("check", "make more")
    assert "The command `make more` passed" in world.github.pulls[1]["body"]


def test_new_check_command_after_the_pull_is_opened(world: World) -> None:
    world.planned()
    world.agents.good()
    world.github.fail = "merge"
    world.steps(4)
    world.github.fail = ""
    world.save_config_with(check_command="make more")
    world.restart()
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull) == ("waits_merge", 1)
    assert world.github.merges == []


# Cancellation during the publication


def test_base_that_only_the_host_calls_moved_pauses(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    merge = world.github.merge

    def moved_once(*args: Any, **kwargs: Any) -> Merge:
        monkeypatch.setattr(world.github, "merge", merge)
        return "base_moved"

    monkeypatch.setattr(world.github, "merge", moved_once)
    world.steps(1)
    task = world.task()
    assert task.state == "publish" and task.not_before is not None
    assert task.note is not None
    assert (
        "The git host reports that main moved, but the fetch shows the checked commit."
    ) in task.note
    assert world.github.merges == []

    world.clock.time = task.not_before
    world.steps(1)
    assert world.task().state == "merged" and len(world.github.merges) == 1


def test_cancel_before_the_merge_request(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    merge = world.github.merge

    def cancel_then_merge(*args: Any, **kwargs: Any) -> Any:
        world.cancel()
        return merge(*args, **kwargs)

    monkeypatch.setattr(world.github, "merge", cancel_then_merge)
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull) == ("cancelled", 1)
    assert world.github.merges == []
    # The maintainer merges the PR later, and the loop learns it.
    world.github.pulls[1]["state"] = "merged"
    world.loop.refresh()
    task = world.task()
    assert task.state == "merged"
    assert task.note is not None and "cancelled" in task.note


def test_merge_that_ends_after_a_cancel(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The maintainer cancels while the merge request is on its way."""
    world.planned()
    world.agents.good()
    world.steps(3)
    merge = world.github.merge

    def merge_then_cancel(*args: Any, **kwargs: Any) -> Any:
        result = merge(*args, **kwargs)
        world.cancel()
        return result

    monkeypatch.setattr(world.github, "merge", merge_then_cancel)
    world.steps(1)
    task = world.task()
    assert task.state == "merged"
    assert task.note is not None and "cancelled" in task.note


def test_closed_pull_of_a_cancelled_task(world: World) -> None:
    world.planned()
    world.agents.good()
    world.github.fail = "merge"
    world.steps(4)
    world.cancel()
    world.github.pulls[1]["state"] = "closed"
    world.loop.refresh()
    task, timeline = world.task(), world.store.timeline(1)
    assert (task.state, task.pull) == ("cancelled", None)
    assert task.note == "PR #1 was closed without a merge."
    assert (timeline[-1].kind, timeline[-1].cause) == ("finished", "pull_closed")
    world.loop.refresh()
    assert (world.task(), world.store.timeline(1)) == (task, timeline)


@pytest.mark.usefixtures("revision")
def test_cancel_before_the_revision_push(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    old_head = world.github.pushed[PULL_BRANCH]
    assert (task.state, task.pull, task.pull_head) == ("publish", 1, old_head)
    assert task.head_sha != old_head
    read_pull = world.github.pull
    reads = 0

    def read_then_cancel(number: int) -> Pull:
        nonlocal reads
        pull = read_pull(number)
        reads += 1
        # The first read starts the step. The second is the last one before the push.
        if reads == 2:
            world.cancel()
        return pull

    monkeypatch.setattr(world.github, "pull", read_then_cancel)
    world.steps(1)
    assert world.github.pushed == {PULL_BRANCH: old_head}
    assert reads == 2
    task = world.task()
    assert (task.state, task.pull, task.pull_head) == ("cancelled", 1, old_head)
    assert list(world.github.pulls) == [1]
    assert read_pull(1).state == "open"
    assert world.github.edits == []
    assert world.github.merges == []


@pytest.mark.usefixtures("revision")
def test_cancel_before_the_description_edit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_body = world.github.pull(1).body
    head = world.task().head_sha
    assert world.github.pull(1).head != head
    make_body = world.loop.publisher._pull_body
    bodies: list[str] = []

    def cancel_and_make(*args: Any) -> str:
        # The push is done and saved. Only the text is still old.
        assert world.github.pull(1).head == world.task().pull_head == head
        world.cancel()
        bodies.append(make_body(*args))
        return bodies[-1]

    monkeypatch.setattr(world.loop.publisher, "_pull_body", cancel_and_make)
    world.steps(1)
    assert len(bodies) == 1 and bodies[0] != old_body
    assert world.github.edits == []
    pull = world.github.pull(1)
    assert (pull.state, pull.head, pull.body) == ("open", head, old_body)
    assert (world.task().state, world.task().pull) == ("cancelled", 1)
    assert world.github.merges == []


# The configuration changes while the loop works


def test_reviewer_removed_while_the_loop_works(world: World) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    world.save_config(reviewer=None)
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull) == ("waits_merge", 1)
    assert world.github.merges == []


def test_check_changed_while_the_loop_works(world: World) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    world.save_config_with(check_command="make more")
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)
    assert (world.task().state, world.github.pushed) == ("check", {})
    world.steps(3)
    assert world.task().state == "merged"
    assert world.agents.calls[5][:2] == ("check", "make more")


@pytest.mark.parametrize(
    ("key", "value"),
    [("repo", "/elsewhere"), ("state_dir", "/elsewhere"), ("github", {"x": 1})],
)
def test_other_destination_stops_the_loop(world: World, key: str, value: Any) -> None:
    world.add()
    config = yaml.safe_load(world.config_file.read_text())
    if key == "github":
        value = config["github"] | {"repo": "owner/other"}
    config[key] = value
    world.config_file.write_text(yaml.safe_dump(config))
    named = "github changed in the configuration: restart the loop"
    with pytest.raises(RunError, match=named):
        world.loop.step()
    with pytest.raises(RunError, match=named):
        world.loop.refresh()
    assert world.agents.calls == []


def test_cancel_while_the_body_is_made(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    make_body = world.loop.publisher._pull_body

    def cancel_and_make(*args: Any) -> str:
        world.cancel()
        return make_body(*args)

    monkeypatch.setattr(world.loop.publisher, "_pull_body", cancel_and_make)
    world.steps(1)
    assert (world.task().state, world.task().pull) == ("cancelled", None)
    assert len(world.github.pushed) == 1
    assert world.github.pulls == {}
    assert world.github.merges == []


def test_push_that_is_not_forward_pauses(world: World) -> None:
    """The fake refuses it like git: a branch never moves back."""
    world.planned()
    world.agents.good()
    world.steps(3)
    side = commit(world.root, world.github.base, "side")
    world.github.pushed["agent/run-3"] = side
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull) == ("publish", None)
    assert task.note is not None and "not a fast-forward" in task.note


# Rules around the merge


def carried_to_check(world: World) -> Task:
    """An open PR whose work took in a moved main and did not wait for a human."""
    open_before_merge(world)
    world.github.move_base()
    world.steps(1)
    task = world.task()
    # With manual_merge, the task would wait for the maintainer anyway.
    assert (task.state, task.pull, task.manual_merge) == ("check", 1, False)
    return task


def interrupted(world: World) -> list[TimelineEvent]:
    return [e for e in world.store.timeline(1) if e.cause == "interrupted"]


@pytest.mark.parametrize("approved", [False, True])
def test_reviewer_removed_before_an_update_is_published(
    world: World, approved: bool
) -> None:
    carried = carried_to_check(world)
    if approved:
        check_forward(world, reviewer=False)
        world.save_config(reviewer=None)
    else:
        # A repair of the carried work has no approval.
        world.agents.add("check", status="failed")
        world.agents.add("engineer")
        world.steps(2)
        carried = world.task()
        world.save_config(reviewer=None)
        check_forward(world, reviewer=False)
    assert world.task().state == "publish"
    world.steps(1)
    assert world.task().state == "waits_merge"
    assert world.github.merges == []
    assert world.github.pulls[1]["state"] == "open"
    assert world.github.pushed == {PULL_BRANCH: carried.head_sha}


def test_failed_read_after_the_push_keeps_the_pushed_commit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    carried = carried_to_check(world)
    check_forward(world, reviewer=False)
    push = world.github.push

    def push_then_lose_github(
        root: Path, head: str, branch: str, *, expected: str | None = None
    ) -> None:
        push(root, head, branch, expected=expected)
        world.github.fail = "pull"

    monkeypatch.setattr(world.github, "push", push_then_lose_github)
    world.steps(1)
    task = world.task()
    assert world.github.pushed == {PULL_BRANCH: carried.head_sha}
    assert task.pull_head == carried.head_sha
    assert task.state == "publish" and task.not_before is not None
    assert world.github.merges == []

    world.github.fail = ""
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    assert world.task().state == "merged"
    assert list(world.github.pulls) == [1]
    assert [merge[:2] for merge in world.github.merges] == [(1, carried.head_sha)]


@pytest.mark.parametrize(
    "way",
    [
        "waiting PR, before the start",
        "waiting PR, during the merge",
        "publish step, during the merge",
    ],
)
def test_cancel_when_the_carry_starts(
    world: World, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    waiting = way.startswith("waiting PR")
    if waiting:
        waiting_pull(world)
    else:
        open_before_merge(world)
    world.github.move_base()

    def facts() -> tuple[object, ...]:
        task, pull = world.task(), world.github.pulls[1]
        return (
            *(task.branch, task.head_sha, task.base_sha, task.base_moves, task.pull),
            *(dict(world.github.pushed), list(world.github.edits)),
            *(list(world.github.merges), pull["state"], pull["body"]),
        )

    before = facts()
    before_start = way.endswith("before the start")
    target: Any = world.github if before_start else git_calls
    name = "fetch" if before_start else "merge_tree"
    original = getattr(target, name)

    def cancel_after(*args: Any) -> Any:
        result = original(*args)
        world.cancel()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(target, name, cancel_after)
        if waiting:
            world.loop.refresh()
        else:
            world.steps(1)
    assert (world.task().state, facts()) == ("cancelled", before)
    if before_start:  # The task was not started, so nothing was merged for it.
        assert git(world.root, "branch", "--list", "agent/sync-*") == ""

    calls = len(world.agents.calls)
    world.loop.refresh()
    assert not world.loop.step()
    assert len(world.agents.calls) == calls
    assert (world.task().state, facts()) == ("cancelled", before)


def test_publish_that_merges_main_is_not_interrupted(world: World) -> None:
    carried_to_check(world)
    assert interrupted(world) == []
    work, ready = world.store.timeline(1)[-2:]
    assert (work.kind, work.step) == ("work", "publish")
    assert (ready.kind, ready.step, ready.cause) == ("queue", "check", "base_moved")


@pytest.mark.parametrize("change", ["head", "base", "closed"])
def test_pull_changes_while_main_is_merged(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    change: str,
) -> None:
    head = waiting_pull(world, "reviewer")
    old = world.task()
    foreign = commit(world.root, head, "foreign")
    world.github.move_base()
    fetch = world.github.fetch

    def change_pull_after_fetch(root: Path, base: str, ref: str) -> str:
        live = fetch(root, base, ref)
        # The loop has read the PR already, and the merge reads it again.
        if change == "head":
            world.github.pushed[PULL_BRANCH] = foreign
        elif change == "base":
            world.github.pulls[1]["base"] = "other"
        else:
            world.github.pulls[1]["state"] = "closed"
        return live

    monkeypatch.setattr(world.github, "fetch", change_pull_after_fetch)
    edits = list(world.github.edits)
    caplog.set_level(logging.INFO)
    caplog.clear()
    world.loop.refresh()

    task = world.task()
    assert interrupted(world) == []
    assert world.github.merges == [] and world.github.edits == edits
    assert world.github.pushed == {PULL_BRANCH: foreign if change == "head" else head}
    assert git(world.root, "branch", "--list", "agent/sync-*") == ""
    assert (task.head_sha, task.base_sha) == (old.head_sha, old.base_sha)
    assert task.note is not None
    if change == "closed":
        assert (task.state, task.pull) == ("cancelled", None)
        assert task.note == "PR #1 was closed without a merge."
        assert not any("cancelled during the step" in m for m in caplog.messages)
    else:
        assert (task.state, task.pull) == ("needs_owner", 1)
        assert (foreign[:12] if change == "head" else "targets other") in task.note


# Who merges, by the configuration


@pytest.mark.parametrize("rule", ["auto", "manual"])
def test_the_project_says_who_merges(world: World, rule: str) -> None:
    save_merge_rule(world, rule)
    ready_to_publish(world)
    if rule == "manual":
        world.github.fail = "merge"  # So a refused request would be noticed too.

    world.steps(1)

    task = world.task()
    assert world.github.pushed == {PULL_BRANCH: task.head_sha}
    assert [len(world.store.task_runs(1, step)) for step in ("check", "review")] == [
        1,
        1,
    ]
    merged = [(number, commit) for number, commit, _ in world.github.merges]
    if rule == "auto":
        assert (task.state, merged) == ("merged", [(1, task.head_sha)])
    else:
        assert (task.state, task.note, merged) == ("waits_merge", None, [])
        assert world.github.pull(1).state == "open"


@pytest.mark.parametrize(
    ("before", "after", "state"),
    [("auto", "manual", "waits_merge"), ("manual", "auto", "merged")],
)
def test_setting_before_the_publish_step_counts(
    world: World, before: str, after: str, state: str
) -> None:
    save_merge_rule(world, before)
    ready_to_publish(world)
    save_merge_rule(world, after)

    world.steps(1)

    assert world.task().state == state
    assert len(world.github.merges) == (state == "merged")


def test_waiting_pull_keeps_waiting_under_auto(world: World) -> None:
    waiting_manual_pull(world)
    save_merge_rule(world, "auto")
    world.restart()

    world.loop.refresh()

    assert not world.loop.step()
    assert world.task().state == "waits_merge"
    assert world.github.merges == []


def test_owner_merge_of_a_manual_project_frees_the_next_task(world: World) -> None:
    waiting_manual_pull(world)
    later = world.store.add("Add one", "Support one.", after=1)
    assert not world.loop.step()

    world.github.pulls[1]["state"] = "merged"
    world.github.move_base()
    world.loop.refresh()

    assert world.task().state == "merged"
    world.agents.add("analyst", summary=SPEC)
    world.steps(1)
    assert world.task(later).state == "design"


def test_crash_after_opening_the_pull_of_a_manual_project(world: World) -> None:
    save_merge_rule(world, "manual")
    ready_to_publish(world)
    runs = world.runs()
    world.github.crash_after = "open_pull"
    with pytest.raises(Crash):
        world.loop.step()
    world.restart()

    world.steps(1)

    assert (world.task().state, world.task().pull) == ("waits_merge", 1)
    assert list(world.github.pulls) == [1]
    assert world.runs() == runs
    assert world.github.merges == []
