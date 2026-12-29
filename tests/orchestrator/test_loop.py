"""Whole loop: the order of the steps, checks, merge and the work of the loop
(machine.py, step_result.py). Plain values are in the files of tests/."""

import fcntl
import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from commiteam.orchestrator import (
    agent_input,
    machine,
    pull_text,
)
from commiteam.orchestrator import git as git_calls
from commiteam.orchestrator.answers import Verdict, parse_answer
from commiteam.orchestrator.digest import week_digest
from commiteam.orchestrator.machine import Orchestrator
from commiteam.orchestrator.store import (
    FORMAT,
    QueueError,
    SqliteStore,
    Task,
)
from commiteam.runner.artifact import Artifact, Status
from commiteam.runner.process import RunError

from .world import (
    APPROVE,
    CHANGES,
    CO_AUTHORS,
    FOR_AUTHOR,
    FOR_REVIEWER,
    PLAN,
    QUESTIONS,
    START,
    TASK,
    Crash,
    World,
    assert_nothing_published,
    git,
    use_token,
)


def test_good_path(
    world: World,
    caplog: pytest.LogCaptureFixture,
    command: Callable[..., tuple[int, str]],
) -> None:
    caplog.set_level(logging.INFO)
    base = world.github.base
    world.add()
    world.agents.plan()
    world.agents.good()
    world.steps(6)

    task = world.task()
    assert (task.state, task.attempt, task.pull) == ("merged", 0, 1)
    assert not world.loop.step()
    tip = git(world.root, "rev-parse", "agent/run-3")
    # The commit of the engineer is under the commit of the platform with the folder.
    work = git(world.root, "rev-parse", "agent/run-3^")
    assert world.github.merges == [(1, tip, "Add zero (#1)")]
    analyst, architect, author, check, review = world.agents.calls
    assert analyst == ("analyst", TASK, "commiteam/main")
    assert architect == (
        "architect",
        TASK + PLAN.split("\n\n# Design")[0],
        "commiteam/main",
    )
    engineer_input = f"{agent_input.COMMIT_RULE}\n\n{TASK}{PLAN}{FOR_AUTHOR}"
    assert author == ("engineer", engineer_input, "commiteam/main")
    assert check == ("check", "make check", "agent/run-3")
    assert review[2] == "agent/run-3"
    assert base in review[1] and "BASE" in review[1] and "Support zero." in review[1]
    assert review[1].endswith(
        f"{base}.\n\n{TASK}{PLAN}{FOR_REVIEWER}"
        "\n\n# Summary of the engineer, a claim and no proof"
        "\n\nThe quoted text is the final message of the engineer, an agent, about "
        f"commit {work}. It is a claim and no proof: check it against the code."
        "\n\nThe final message of the engineer:\n\n> I wrote it."
    )
    body = world.github.pulls[1]["body"]
    assert f"## Commit\n\nThis text describes commit `{tip}`." in body
    parts = ("Support zero.", "I wrote it.", "run-3.py", "`make check` passed")
    for part in (*parts, "`reviewer`", "`codex-model`", "no findings.", "Looks right."):
        assert part in body
    order = (
        "## Task",
        "## Specification",
        "Zero is",
        "## Design",
        "Change a.py",
        "## What the author says",
        "## Changed files",
        "## Check",
        "## Review",
    )
    assert sorted(order, key=body.index) == list(order)
    assert world.runs() == 5
    assert "task 1: publish -> merged" in caplog.messages
    code, history = command("timeline", "1")
    assert code == 0
    assert history.startswith("Task 1: Add zero\n")
    assert history.endswith("2026-12-14 09:05:00 | finished | merged | merged | -\n")
    assert command("timeline", "9") == (
        1,
        "Error: no task 9. `status` shows the unfinished tasks.\n",
    )
    assert set(world.state.iterdir()) == {world.store.path}
    assert list(world.state.parent.rglob("queue.db")) == [world.store.path]
    digest = week_digest(world.store, START, START + timedelta(days=7))
    for output in (
        repr(world.agents.calls),
        repr(world.github.pulls),
        repr(world.github.merges),
        digest,
    ):
        assert "dispatched" not in output and "2026-12-14 09:00:00" not in output


def test_check_fails_then_passes(world: World) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check", "failed", "x" * 20_000 + "test_zero failed")
    world.steps(2)
    task = world.task()
    assert (task.state, task.attempt, task.branch) == ("implement", 1, "agent/run-3")
    world.agents.good()
    world.steps(4)

    assert (world.task().state, world.task().attempt) == ("merged", 1)
    _, text, base_ref = world.agents.calls[4]
    assert base_ref == "agent/run-3"
    assert "Support zero." in text and "already on this branch" in text
    assert "`make check` failed" in text and "test_zero failed" in text
    # The limit is for the task and the report, not for the fixed rule.
    assert len(text) < 11_000 + len(agent_input.COMMIT_RULE) + len(FOR_AUTHOR)
    # The list has the files of both attempts.
    body = world.github.pulls[1]["body"]
    assert "run-3.py" in body and "run-5.py" in body


def test_findings_reach_the_author(world: World) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(3)
    assert (world.task().state, world.task().attempt) == ("implement", 1)
    world.agents.good()
    world.steps(1)
    assert "- a.py: zero is lost" in world.agents.calls[5][1]
    assert world.task().feedback is None
    world.steps(3)
    assert world.task().state == "merged"
    # The fake engineer writes its run id as the message of its commit.
    assert world.github.merge_texts == [f"run-6\n\n{CO_AUTHORS}"]


def test_unreadable_message_pauses_before_the_merge(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_message(root: Path, commit: str) -> str:
        raise RunError("git cat-file: broken")

    world.planned()
    world.agents.good()
    with monkeypatch.context() as broken:
        broken.setattr(git_calls, "message", no_message)
        world.steps(4)
    task = world.task()
    assert (task.state, task.pull) == ("publish", 1)
    assert task.note is not None and "cat-file: broken" in task.note
    assert world.github.merges == []
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    assert world.task().state == "merged"
    assert world.github.merge_texts == [f"run-3\n\n{CO_AUTHORS}"]


def test_unreadable_result_pauses_and_uses_no_attempt(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = git_calls.read_place

    def only_base(root: Path, commit: str, path: str) -> Any:
        # The check before the run still has to read the base.
        if commit != world.github.base:
            raise RunError("git cat-file: broken")
        return read(root, commit, path)

    world.planned()
    attempt = world.task().attempt
    world.agents.good()
    monkeypatch.setattr(git_calls, "read_place", only_base)
    world.steps(1)

    task = world.task()
    assert (task.state, task.attempt, task.head_sha) == ("implement", attempt, None)
    assert task.note is not None and "cat-file: broken" in task.note
    assert_nothing_published(world)


BAD_VERDICTS = [
    "",
    "approve",
    f"Here it is: {APPROVE}",
    f"{APPROVE}\n{APPROVE}",
    f"```\n{APPROVE}\n```",
    f"[{APPROVE}]",
    CHANGES.replace("request_changes", "approve"),
    APPROVE.replace("approve", "request_changes"),
    APPROVE.replace("approve", "Approve"),
    APPROVE.replace('"findings": [], ', ""),
    APPROVE.replace("[]", "null"),
    APPROVE.replace("{", '{"note": "", ', 1),
    APPROVE.replace("{", '{"verdict": "request_changes", ', 1),
    APPROVE.replace("Looks right.", "\\ud800"),
    "[" * 200_000,
]


@pytest.mark.parametrize("text", BAD_VERDICTS, ids=range(len(BAD_VERDICTS)))
def test_bad_verdict_is_no_verdict(text: str) -> None:
    assert parse_answer(Verdict, text) is None


def test_good_verdict() -> None:
    verdict = parse_answer(Verdict, f"\n```json\n{APPROVE}\n```\n")
    assert verdict is not None and verdict.verdict == "approve"


@pytest.mark.parametrize(
    ("status", "answer"),
    [
        ("ok", "no json"),
        ("ok", CHANGES.replace("request_changes", "approve")),
        ("ok", f"Here it is: {APPROVE}"),
        ("failed", APPROVE),
        ("rejected", APPROVE),
        ("timeout", APPROVE),
    ],
)
def test_review_without_a_verdict_never_merges(
    world: World, status: Status, answer: str
) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    for _ in range(3):
        world.agents.add("reviewer", status, answer)
    world.steps(3)
    assert (world.task().state, world.task().attempt) == ("review", 1)
    world.steps(2)
    assert world.task().state == "needs_owner"
    assert_nothing_published(world)


@pytest.mark.parametrize(
    ("status", "reset", "pause"),
    [
        ("limit", timedelta(hours=3), timedelta(hours=3)),
        ("limit", timedelta(hours=-1), timedelta(minutes=31)),
        ("error", None, timedelta(minutes=31)),
    ],
)
def test_pause_repeats_the_same_step(
    world: World, status: Status, reset: timedelta | None, pause: timedelta
) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", status, "x" * 5000)
    world.steps(2)
    world.agents.resets_at = START + reset if reset else None
    world.steps(1)
    task = world.task()
    # One minute of the pause without a known reset is the run itself.
    until = START + reset if reset and reset > timedelta() else None
    assert task.not_before == (until or world.clock.time + timedelta(minutes=30))
    assert (task.state, task.attempt) == ("review", 0)
    assert task.note is not None and len(task.note) < 600

    assert not world.loop.step()
    world.agents.add("reviewer", summary=APPROVE)
    world.clock.time = task.not_before
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt) == ("publish", 0)
    assert (task.note, task.not_before) == (None, None)
    assert world.agents.calls[4] == world.agents.calls[5]
    assert world.runs() == 6


@pytest.mark.parametrize("steps", [0, 1, 2])
def test_error_of_github_is_a_pause(world: World, steps: int) -> None:
    world.add()
    world.agents.plan()
    world.steps(steps)
    world.github.fail = "fetch"
    world.steps(1)
    task = world.task()
    state = ("analyze", "design", "implement")[steps]
    assert (task.state, task.attempt) == (state, 0)
    assert task.note == "Failure: fetch: no network"
    assert task.not_before == world.clock.time + timedelta(minutes=30)


@pytest.mark.parametrize(
    ("case", "section"),
    [
        ("pause", "## In progress"),
        ("questions", "## Waiting for the maintainer: 1"),
    ],
)
def test_digest_shows_notes_of_the_loop_in_english(
    world: World, case: str, section: str
) -> None:
    world.add()
    if case == "pause":
        world.github.fail = "fetch"
    else:
        world.agents.add("analyst", summary=QUESTIONS)
    world.steps(1)

    task = world.task()
    assert task.note
    digest = week_digest(world.store, START, START + timedelta(days=7))
    assert section in digest
    assert "(task 1)" in digest
    assert " ".join(task.note.split()) in digest
    assert not any("\u0400" <= char <= "\u052f" for char in digest)


def test_second_task_waits_for_the_paused_one(world: World) -> None:
    world.add()
    world.add()
    world.agents.add("analyst", "limit")
    world.steps(1)
    assert not world.loop.step()
    assert world.task(2).fresh
    world.clock.time += timedelta(hours=1)
    world.agents.plan()
    world.agents.good()
    world.steps(6)
    assert world.task(1).state == "merged"
    world.agents.plan()
    world.agents.good()
    world.steps(6)
    # The merge of the first task is in the base of the second one.
    assert (world.task(2).state, world.task(2).attempt) == ("merged", 0)


@pytest.mark.parametrize(
    ("pull_state", "state"), [("merged", "merged"), ("closed", "cancelled")]
)
def test_without_a_reviewer_the_owner_merges(
    world: World, pull_state: str, state: str, caplog: pytest.LogCaptureFixture
) -> None:
    world.save_config(reviewer=None)
    world.restart()
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(3)
    assert world.task().state == "waits_merge"
    assert world.github.merges == []
    assert pull_text.NO_REVIEW in world.github.pulls[1]["body"]

    world.loop.refresh()
    assert world.task().state == "waits_merge"
    world.github.pulls[1]["state"] = pull_state
    world.github.fail = "pull"
    world.loop.refresh()
    assert world.task().state == "waits_merge"
    assert any(
        "no network" in record.message and record.levelname == "WARNING"
        for record in caplog.records
    )
    world.github.fail = ""
    world.loop.refresh()
    assert world.task().state == state


def test_reviewer_added_before_publish_must_review(world: World) -> None:
    world.save_config(reviewer=None)
    world.restart()
    world.planned()
    world.agents.good()
    world.steps(2)
    assert world.task().state == "publish"
    world.save_config()
    world.restart()
    world.steps(1)
    assert world.task().state == "review"
    assert_nothing_published(world)
    world.steps(2)
    assert world.task().state == "merged"


@pytest.mark.parametrize("call", ["fetch", "push", "open_pull", "merge"])
def test_crash_in_publish(world: World, call: str) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    world.github.crash_after = call
    with pytest.raises(Crash):
        world.loop.step()
    assert world.task().state == "publish"
    world.restart()
    world.steps(1)
    assert (world.task().state, world.task().attempt) == ("merged", 0)
    assert len(world.github.pulls) == len(world.github.merges) == 1


def test_crash_after_the_number_is_saved(world: World) -> None:
    world.planned()
    world.agents.good()
    world.github.fail = "merge"
    world.steps(4)
    world.github.fail = ""
    world.clock.time += timedelta(hours=1)
    world.github.crash_after = "pull"
    with pytest.raises(Crash):
        world.loop.step()
    world.restart()
    world.steps(1)
    assert world.task().state == "merged"
    assert len(world.github.pulls) == len(world.github.merges) == 1


@pytest.mark.parametrize("steps", [1, 3, 5])
def test_cancel_during_a_run(world: World, steps: int) -> None:
    world.add()
    world.agents.plan()
    world.agents.good()
    world.steps(steps - 1)
    world.agents.during = world.cancel
    world.steps(1)
    assert world.task().state == "cancelled"
    assert not world.loop.step()
    assert world.runs() == steps
    assert_nothing_published(world)
    work, interrupted, cancelled = world.store.timeline(1)[-3:]
    assert work.kind == "work"
    assert (interrupted.at, interrupted.kind, interrupted.step, interrupted.cause) == (
        None,
        "unknown",
        work.step,
        "interrupted",
    )
    assert (cancelled.at, cancelled.kind, cancelled.cause) == (
        work.at,
        "finished",
        "cancelled",
    )


@pytest.mark.parametrize(
    ("call", "pushed", "pulls"), [("fetch", 0, 0), ("push", 1, 0), ("open_pull", 1, 1)]
)
def test_cancel_during_publish(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    call: str,
    pushed: int,
    pulls: int,
) -> None:
    caplog.set_level(logging.INFO)
    world.planned()
    world.agents.good()
    world.steps(3)
    original = getattr(world.github, call)

    def cancel_after(*args: Any) -> Any:
        result = original(*args)
        world.cancel()
        return result

    monkeypatch.setattr(world.github, call, cancel_after)
    world.steps(1)
    assert world.task().state == "cancelled"
    assert len(world.github.pushed) == pushed
    assert len(world.github.pulls) == pulls
    assert world.github.merges == []
    # The loop must learn the end of a PR that is already open.
    assert world.task().pull == (1 if pulls else None)
    assert ("task 1: PR #1 is already open" in caplog.messages) == bool(pulls)


def test_feedback_stays_after_a_timeout(world: World) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check", "failed", "test_zero failed")
    world.agents.add("engineer", "timeout", "stopped after 5 min")
    world.steps(3)
    world.agents.good()
    world.steps(1)
    _, text, base_ref = world.agents.calls[5]
    assert base_ref == "agent/run-3"
    assert "test_zero failed" in text and "stopped after 5 min" in text


def test_rejected_first_attempt_explains_itself(world: World) -> None:
    world.planned()
    world.agents.add("engineer", "rejected", "a.py: outside the write zone")
    world.agents.add("engineer")
    world.steps(2)
    _, text, base_ref = world.agents.calls[3]
    assert base_ref == "commiteam/main"
    assert "outside the write zone" in text


def test_work(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """It sleeps only when there is nothing to do, and writes the digest."""
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        raise KeyboardInterrupt

    monkeypatch.setattr(machine, "time", SimpleNamespace(sleep=sleep))
    world.add()
    world.clock.time += timedelta(days=8)
    world.agents.plan()
    world.agents.good()
    with pytest.raises(KeyboardInterrupt):
        world.loop.work()
    assert sleeps == [60]
    assert world.task().state == "merged"
    assert len(list((world.state / "digests").iterdir())) == 1


def test_second_loop_is_refused(world: World) -> None:
    with (world.state / "orchestrator.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(RunError, match="another loop"):
            world.loop.work()


def test_loop_checks_format_again_after_taking_lock(world: World) -> None:
    with closing(sqlite3.connect(world.store.path, autocommit=True)) as connection:
        connection.execute(f"PRAGMA user_version = {FORMAT + 1}")

    with pytest.raises(QueueError, match=r"the queue .* is from a newer version"):
        world.loop.work()
    with (world.state / "orchestrator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_run_command(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    code, text = command("run")
    assert code == 1 and "cannot read the git host token" in text

    def stop(_: Orchestrator) -> None:
        raise KeyboardInterrupt

    use_token(monkeypatch)
    monkeypatch.setattr(Orchestrator, "work", stop)
    assert command("run") == (0, "")
    assert caplog.messages[-1] == "loop stopped"
    world.config_file.write_text("repo: 5")
    code, text = command("run")
    assert (code, text.count("\n")) == (1, 1)


# Crashes between the run and its result


@pytest.mark.parametrize("answer", ["questions", "changes", "limit"])
def test_crash_after_a_run_keeps_its_result(
    world: World, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """The process dies right after the result is saved. Nobody asks the model again."""
    world.add()
    if answer == "questions":
        world.agents.add("analyst", summary=QUESTIONS)
    else:
        world.agents.plan()
        world.agents.add("engineer")
        world.agents.add("check")
        world.steps(4)
        world.agents.add(
            "reviewer", *(("ok", CHANGES) if answer == "changes" else ("limit", ""))
        )
    update = world.store.update_with_run

    def update_and_crash(task: Task, run: Artifact | None, **changes: Any) -> bool:
        result = update(task, run, **changes)
        if run is not None:
            raise Crash("after the commit")
        return result

    monkeypatch.setattr(world.store, "update_with_run", update_and_crash)
    with pytest.raises(Crash):
        world.loop.step()
    monkeypatch.undo()
    world.store = SqliteStore(world.store.path, world.clock)
    world.restart()
    task = world.task()
    calls = len(world.agents.calls)
    if answer == "questions":
        assert task.state == "needs_owner" and task.note is not None
        assert "Which zero?" in task.note
    elif answer == "changes":
        assert (task.state, task.attempt) == ("implement", 1)
        assert task.feedback is not None and "zero is lost" in task.feedback
    else:
        assert (task.state, task.attempt) == ("review", 0)
        assert task.not_before is not None and not world.loop.step()
    assert len(world.agents.calls) == calls == world.runs()


def test_crash_before_the_result_repeats_the_run(world: World) -> None:
    """Nothing of the run is saved, so it is not a decision yet."""
    world.planned()
    world.agents.add("engineer")
    started = world.clock.time

    def crash() -> None:
        raise Crash("before the result")

    world.agents.during = crash
    with pytest.raises(Crash, match="before the result"):
        world.loop.step()
    assert (world.task().state, world.runs()) == ("implement", 2)
    world.store = SqliteStore(world.store.path, world.clock)
    world.restart()
    before = world.store.timeline(1)
    assert (before[-1].at, before[-1].kind, before[-1].step) == (
        started,
        "work",
        "implement",
    )
    world.clock.time += timedelta(hours=1)
    resumed = world.clock.time
    world.agents.during = lambda: None
    world.agents.good()
    world.steps(4)
    assert world.task().state == "merged"
    history = world.store.timeline(1)
    assert history[: len(before)] == before
    interrupted, retried = history[len(before) : len(before) + 2]
    assert (interrupted.at, interrupted.kind, interrupted.step, interrupted.cause) == (
        None,
        "unknown",
        "implement",
        "interrupted",
    )
    assert (retried.at, retried.kind, retried.step, retried.cause) == (
        resumed,
        "work",
        "implement",
        "dispatched",
    )


# Work that takes itself back


def test_attempt_that_takes_back_all_work(world: World) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check", "failed", "test_zero failed")
    world.steps(2)
    world.agents.tree_of = world.github.base
    world.agents.add("engineer")
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.branch) == ("implement", 2, "agent/run-3")
    assert task.feedback is not None and "no change against the base" in task.feedback
    assert "test_zero failed" in task.feedback
    world.agents.good()
    world.steps(4)
    assert world.task().state == "merged"


def test_an_error_of_the_loop_keeps_its_traceback(
    command: Callable[..., tuple[int, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: Orchestrator) -> None:
        raise ValueError("a bug")

    use_token(monkeypatch)
    monkeypatch.setattr(Orchestrator, "work", fail)
    with pytest.raises(ValueError, match="a bug"):
        command("run")
