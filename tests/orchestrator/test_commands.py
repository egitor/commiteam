"""Whole loop: the commands of the maintainer (__main__.py)."""

import io
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from commiteam.orchestrator.__main__ import main
from commiteam.orchestrator.store import (
    OwnerFeedback,
    Run,
    SqliteStore,
    Task,
)

from .world import NO_SHARES, Output, World, after_shares, assert_nothing_published


def test_add_and_status(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert command("status") == (0, f"{NO_SHARES}No unfinished tasks.\n")
    for id in ("1", "2", "3"):
        monkeypatch.setattr("sys.stdin", io.StringIO("Long\ntext\n"))
        assert command("add", f"Title {id}") == (0, f"{id}\n")
    assert world.task().text == "Long\ntext\n"
    later = datetime.now(UTC) + timedelta(days=1)
    assert world.store.update(world.task(1), not_before=later, note="Limit")
    assert world.store.update(world.task(2), state="needs_owner", pull=7, attempt=3)
    assert world.store.update(world.task(3), state="merged")
    code, text = command("status")
    first, second = after_shares(text).splitlines()
    assert code == 0
    assert first == "2 | needs_owner | failed attempts 3 | Title 2 | PR #7"
    assert "paused until" in second and second.endswith("Limit")

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    code, text = command("add", "Empty")
    assert code == 1 and text.startswith("Error: ")
    code, text = command("digest")
    assert code == 0 and "Title 2" in text


@pytest.mark.parametrize(
    ("args", "texts"),
    [
        (["--help"], ["or from an issue"]),
        (
            ["add", "--help"],
            [
                "take the title and the text from this issue, not from a title",
                "close this issue when the PR merges into the default branch",
            ],
        ),
    ],
    ids=["main", "add"],
)
def test_help_names_no_git_host(
    command: Callable[..., tuple[int, str]],
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    texts: list[str],
) -> None:
    with pytest.raises(SystemExit):
        command(*args)

    shown = " ".join(capsys.readouterr().out.split())
    assert all(text in shown for text in texts) and "GitHub" not in shown


def test_cancel_and_retry(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.store.add("Add zero", "Support zero.", issue=9)
    changes: dict[str, Any] = {
        "branch": "agent/1",
        "base_sha": "a",
        "feedback": "b",
        "note": "c",
    }
    changes |= {"spec": "d", "design": "e", "head_sha": "f"}
    changes |= {"owner_feedback": "g", "pull_branch": "agent/2", "pull_head": "h"}
    entry = OwnerFeedback(text="g")
    assert world.store.update(
        world.task(), add_feedback=entry, state="needs_owner", attempt=3, **changes
    )
    assert command("retry", "1", "--from", "analyze") == (
        0,
        "Task 1 starts again from the step analyze. It keeps no earlier results. "
        "Failed attempts start from zero.\n",
    )
    task = world.task()
    assert (task.state, task.fresh) == ("analyze", True)
    assert task.issue == 9
    assert task.owner_history == (entry,)
    for name in changes:
        assert getattr(task, name) is None
    assert command("retry", "1")[0] == 1

    assert world.store.update(task, state="waits_merge", pull=8)
    code, text = command("cancel", "1")
    assert code == 0 and "PR #8 stays open" in text
    assert world.task().state == "cancelled"
    code, text = command("cancel", "1")
    assert (code, text.count("\n")) == (1, 1)
    assert command("cancel", "9") == (
        1,
        "Error: no task 9. `status` shows the unfinished tasks.\n",
    )


def test_cancel_after_the_loop_moves_the_task(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.planned()
    world.agents.good()
    world.steps(2)
    assert world.task().state == "review"
    update = SqliteStore.update
    moved: list[str] = []

    def move_first(self: SqliteStore, task: Task, **changes: Any) -> bool:
        # The loop runs between the read and the first write of the command.
        if changes.get("state") == "cancelled" and not moved:
            world.steps(1)
            moved.append(world.task().state)
        return update(self, task, **changes)

    monkeypatch.setattr(SqliteStore, "update", move_first)
    code, text = command("cancel", "1")
    assert moved == ["publish"]
    worked = world.loop.step()
    assert world.github.merges == []
    assert_nothing_published(world)
    assert not worked
    assert world.task().state == "cancelled"
    assert code == 0 and "Task 1 is cancelled." in text


TIME = (
    "## Time of the merged tasks\n\nAll saved merged tasks. A task counts by the "
    "merge that the queue recorded, with its whole time.\n\n"
)
NO_MERGES = f"{TIME}There are no merged tasks.\n"


def test_stats_of_one_project(
    world: World, command: Callable[..., tuple[int, str]], tmp_path: Path
) -> None:
    """A second call and a call after a new run."""
    empty = f"# Statistics\n\nAll saved runs.\n\nNo saved runs.\n\n{NO_MERGES}"
    assert command("stats") == (0, empty)
    world.planned()
    world.agents.add("engineer")
    world.steps(1)
    tasks = world.store.tasks()

    code, first = command("stats")

    assert code == 0
    assert "- **engineer**, claude, " in first
    assert command("stats") == (0, first)
    assert world.store.tasks() == tasks
    other = yaml.safe_load(world.config_file.read_text())
    other["state_dir"] = str(tmp_path / "other")
    other_file = world.config_file.with_name("other.yaml")
    other_file.write_text(yaml.safe_dump(other))
    assert main(["--config", str(other_file), "stats"]) == 0
    assert (tmp_path / "other/queue.db").exists()

    world.agents.add("check")
    world.steps(1)
    later = command("stats")[1]
    assert "- **check**, no model: tasks 1; runs 1;" in later
    period = ("--from", "2000-01-01", "--until", "2000-02-01")
    code, text = command("stats", *period)
    assert code == 0 and "\nNo runs in this period.\n\n## Time" in text
    assert text.endswith("\nNo tasks were merged in this period.\n")


def test_stats_of_a_merged_task(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    """A whole loop. Each run of an agent takes one minute."""
    world.planned()
    world.agents.good()
    world.steps(4)
    assert world.task().state == "merged"
    before = (world.store.tasks(), world.store.timeline(1), world.store.all_runs())

    code, text = command("stats")

    assert code == 0
    assert "### All counted tasks: 1\n" in text
    for step in ("analysis", "design", "implementation", "check", "review"):
        assert f"- {step}: median 1 min 0 s, share 20.0%\n" in text
    assert "- publishing: median 0 s, share 0.0%\n" in text
    assert "- task 1: Add zero, 5 min 0 s\n" in text
    assert command("stats") == (0, text)
    after = (world.store.tasks(), world.store.timeline(1), world.store.all_runs())
    assert after == before


def test_merge_saved_during_stats(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    read = SqliteStore.tasks

    def merge_after_the_read(self: SqliteStore) -> list[Task]:
        tasks = read(self)
        monkeypatch.setattr(SqliteStore, "tasks", read)
        world.steps(1)
        return tasks

    monkeypatch.setattr(SqliteStore, "tasks", merge_after_the_read)

    code, text = command("stats")

    assert world.task().state == "merged"
    assert code == 0 and text.endswith("\nThere are no merged tasks.\n")
    assert "### All counted tasks: 1\n" in command("stats")[1]


def test_run_saved_during_stats(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.planned()
    read = SqliteStore.all_runs

    def save_after_the_read(self: SqliteStore) -> list[Run]:
        runs = read(self)
        monkeypatch.setattr(SqliteStore, "all_runs", read)
        world.agents.add("engineer")
        world.steps(1)
        return runs

    monkeypatch.setattr(SqliteStore, "all_runs", save_after_the_read)

    code, text = command("stats")

    assert code == 0 and "**engineer**" not in text
    assert "**engineer**" in command("stats")[1]


@pytest.mark.parametrize(
    "dates",
    [
        ("--from", "2026-10-01"),
        ("--until", "2026-10-01"),
        ("--from", "2026-10-01", "--until", "2026-10-01"),
        ("--from", "2026-10-02", "--until", "2026-10-01"),
    ],
)
def test_stats_with_a_wrong_period(
    world: World, output: Output, dates: tuple[str, ...]
) -> None:
    world.add()
    tasks = world.store.tasks()

    code, out, err = output("stats", *dates)

    assert (code, out) == (1, "")
    assert "--from before --until" in err
    assert world.store.tasks() == tasks


def test_help_of_stats(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--config", "none.yaml", "stats", "--help"])

    text = " ".join(capsys.readouterr().out.split())
    assert "up to, but not including, local midnight of --until" in text
    assert "A task counts for its time if it was merged in this period" in text


@pytest.mark.parametrize("value", ["20261001", "2026-02-30", "1.10.2026"])
def test_wrong_date_names_the_form(
    world: World, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--config", str(world.config_file), "stats", "--from", value])

    captured = capsys.readouterr()
    assert (stop.value.code, captured.out) == (2, "")
    assert "not a date YYYY-MM-DD" in captured.err
