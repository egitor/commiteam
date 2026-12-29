"""Whole loop: the commands `status` and `show` (__main__.py, show.py)."""

import json
from collections.abc import Callable
from datetime import datetime, timedelta

import pytest

from commiteam.orchestrator.store import (
    SqliteStore,
)
from commiteam.runner.artifact import Usage

from .world import DESIGN, NO_SHARES, SPEC, START, World, conflicted

ALL_OF_IT = "zero is lost in this place. " * 30 + "END"


@pytest.mark.parametrize(
    "stop",
    ["review", "engineer", "check", "limit", "reviewer", "architect", "markers"],
)
def test_show_has_the_whole_reason_of_the_loop(
    world: World, command: Callable[..., tuple[int, str]], stop: str
) -> None:
    """`show` finds the run behind each note that the loop saves."""
    expected = ALL_OF_IT
    if stop == "markers":
        conflicted(world)
        world.agents.add("engineer")
        world.steps(2)
        expected = "> - src/a.md"
    elif stop == "architect":
        answer = {"status": "bad_spec", "design": "", "problems": [ALL_OF_IT]}
        world.add()
        world.agents.add("analyst", summary=SPEC)
        world.agents.add("architect", summary=json.dumps(answer))
        world.steps(2)
    else:
        world.planned()
        if stop == "review":
            findings = [{"file": "a.py", "problem": ALL_OF_IT}]
            verdict = {"verdict": "request_changes", "findings": findings}
            world.agents.add("engineer")
            world.agents.add("check")
            world.agents.add("reviewer", summary=json.dumps(verdict | {"summary": ""}))
            world.steps(3)
        elif stop == "engineer":
            world.agents.add("engineer", "failed", ALL_OF_IT)
            world.steps(1)
        elif stop == "limit":
            world.agents.add("engineer", "limit", ALL_OF_IT)
            world.steps(1)
        elif stop == "check":
            world.agents.add("engineer")
            world.agents.add("check", "failed", ALL_OF_IT)
            world.steps(2)
        else:
            world.agents.add("engineer")
            world.agents.add("check")
            world.agents.add("reviewer", summary=ALL_OF_IT)
            world.steps(3)

    code, text = command("show", "1")

    assert code == 0
    part = text.split("## What waits for the maintainer\n")[1]
    assert expected in part
    # Only a run gives these headings, so the note was matched with it.
    assert "Reason (platform, can quote an agent):" not in part
    assert "The platform cut this text." not in part


FIVE_HOUR_RESET = START + timedelta(hours=5)


WEEK_RESET = START + timedelta(days=6)


SHARES = Usage(
    cost_usd=None,
    input_tokens=None,
    output_tokens=None,
    limits={"five_hour": 0.48, "seven_day": 0.61},
    limit_resets={"five_hour": FIVE_HOUR_RESET, "seven_day": WEEK_RESET},
)


def local(moment: datetime) -> str:
    return f"{moment.astimezone():%d.%m.%Y %H:%M}"


@pytest.fixture
def status_at_world_time(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[], tuple[int, str]]:
    """`status` with the clock of the world instead of the clock of the host."""
    monkeypatch.setattr(
        "commiteam.orchestrator.__main__.SqliteStore",
        lambda path: SqliteStore(path, world.clock),
    )
    return lambda: command("status")


def test_status_shows_the_subscription_before_and_after_a_reset(
    world: World, status_at_world_time: Callable[[], tuple[int, str]]
) -> None:
    world.agents.usage = SHARES
    world.planned()
    # The run of the architect, the only one of Claude.
    run = f"the run of {local(START + timedelta(minutes=2))}"
    week = f"week: 61% used, resets at {local(WEEK_RESET)}, reported by {run}"
    codex = NO_SHARES.splitlines()[1]

    claude, second, task = status_at_world_time()[1].splitlines()

    assert claude == (
        "Subscription of claude: 5-hour window: 48% used, resets at "
        f"{local(FIVE_HOUR_RESET)}, reported by {run} | {week}"
    )
    assert second == codex
    assert task.startswith("1 | implement |")

    world.clock.time = FIVE_HOUR_RESET
    claude = status_at_world_time()[1].splitlines()[0]
    assert claude == (
        "Subscription of claude: 5-hour window: reset at "
        f"{local(FIVE_HOUR_RESET)}, after the report of {run}, so the present share "
        f"is unknown | {week}"
    )


@pytest.mark.parametrize("end", ["discarded", "cancelled", "limit"])
def test_status_counts_a_run_that_gave_no_result(
    world: World, status_at_world_time: Callable[[], tuple[int, str]], end: str
) -> None:
    world.agents.usage = SHARES
    world.add()
    world.agents.add("analyst", summary=SPEC)
    world.agents.add("architect", "limit" if end == "limit" else "ok", DESIGN)
    world.steps(2)
    if end == "discarded":
        task = world.task()
        assert world.store.send_back(
            task, None, discard_steps=("design",), state="design"
        )
        assert world.store.task_runs(1, "design", current_only=True) == []
    elif end == "cancelled":
        world.cancel()

    code, status = status_at_world_time()

    assert code == 0
    assert status.startswith("Subscription of claude: 5-hour window: 48% used")


def test_status_has_no_line_for_a_role_that_is_absent(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.save_config(analyst=None, architect=None, reviewer=None)

    claude = NO_SHARES.splitlines()[0]
    assert command("status") == (0, f"{claude}\nNo unfinished tasks.\n")


def test_status_without_usable_roles_has_no_subscription_lines(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.add()
    (world.roles / "check.yaml").unlink()

    code, status = command("status")

    assert code == 0
    warning, task = status.splitlines()
    assert warning.startswith("Configuration: the roles cannot be used")
    assert task == "1 | analyze | failed attempts 0 | Add zero"


def test_title_is_printed_without_control_characters(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    title = "Fixes #42: \x1b[31mred\x1b[0m\u202e total"
    world.store.add(title, "Text")
    shown = "Fixes #42: [31mred[0m total"

    for _ in range(2):
        status = command("status")[1]
        assert status.endswith(f"1 | analyze | failed attempts 0 | {shown}\n")
        assert command("timeline", "1")[1].splitlines()[0] == f"Task 1: {shown}"
    assert command("show", "1")[1].splitlines()[0] == f"Task 1: {shown}"
    assert world.task().title == title
