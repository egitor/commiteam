"""The rule that keeps a part of the subscription limit for the maintainer, and its
values in the configuration. Only plain values."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from commiteam.orchestrator.reserve import (
    HeldWindow,
    Hold,
    hold,
    hold_text,
    row_note,
    start_text,
    task_hold,
    to_tell,
)
from commiteam.orchestrator.store import State, Task
from commiteam.runner.artifact import Artifact, Usage
from commiteam.runner.config import Reserve, load_config
from commiteam.runner.roles import Role, load_role

FIXTURE = Path(__file__).parent / "fixtures/config"
FLOW = load_config(FIXTURE / "config.yaml").workflow
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
WEEK = {"used_percent": 80, "hours_before_reset": 24}
FIVE = {"used_percent": 90, "hours_before_reset": 1}
RESERVE = Reserve.model_validate({"seven_day": WEEK, "five_hour": FIVE})


def run(
    limits: dict[str, float] | None = None,
    resets: dict[str, datetime] | None = None,
    agent: str | None = "claude",
) -> Artifact:
    usage = Usage(
        cost_usd=None,
        input_tokens=None,
        output_tokens=None,
        limits=limits or {},
        limit_resets=resets or {},
    )
    return Artifact(
        task_id="run",
        role="engineer",
        base_ref="main",
        status="ok",
        branch=None,
        commits=[],
        changed_paths=[],
        summary="",
        started_at=NOW - HOUR,
        duration_s=1,
        peak_memory_mb=None,
        usage=usage,
        agent=agent,
    )


def week(share: float, left: float, agent: str | None = "claude") -> Artifact:
    """A report of the week with so many hours to its reset."""
    return run({"seven_day": share}, {"seven_day": NOW + left * HOUR}, agent)


@pytest.mark.parametrize(
    ("share", "left", "waits"),
    [
        (0.75, 72, False),
        (0.85, 72, True),
        (0.85, 10, False),
        (0.75, 10, False),
        (0.80, 72, True),
        (0.85, 24, False),
        (0.85, 24.01, True),
    ],
    ids=["below-far", "above-far", "above-near", "below-near", "share", "time", "over"],
)
@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_week(agent: str, share: float, left: float, waits: bool) -> None:
    found = hold(agent, RESERVE, [week(share, left, agent)], NOW)
    until = NOW + (left - 24) * HOUR
    expected = Hold(agent, (HeldWindow("seven_day", share, until),))
    assert found == (expected if waits else None)


@pytest.mark.parametrize(
    "runs",
    [
        [run({"seven_day": 0.99}, agent="codex")],
        [week(0.99, -1, agent="codex")],
        [week(0.99, 72)],
    ],
    ids=["no-time", "past", "report-of-claude"],
)
def test_codex_without_a_usable_report_runs(runs: list[Artifact]) -> None:
    assert hold("codex", RESERVE, runs, NOW) is None


def test_both_windows_and_the_later_time() -> None:
    resets = {"seven_day": NOW + 72 * HOUR, "five_hour": NOW + 4 * HOUR}
    found = hold(
        "claude", RESERVE, [run({"seven_day": 0.9, "five_hour": 1}, resets)], NOW
    )
    assert found is not None
    assert [window.name for window in found.windows] == ["five_hour", "seven_day"]
    assert found.until == NOW + 48 * HOUR

    only = hold(
        "claude", RESERVE, [run({"seven_day": 0.1, "five_hour": 1}, resets)], NOW
    )
    assert only is not None
    assert [window.name for window in only.windows] == ["five_hour"]
    assert only.until == NOW + 3 * HOUR


@pytest.mark.parametrize(
    "runs",
    [
        [],
        [run({"seven_day": 0.99})],
        [week(0.99, -1)],
        [week(0.99, 0)],
        [week(0.99, 72, agent="codex")],
        # The newer report has no time, so nobody knows the present share.
        [week(0.99, 72), run({"seven_day": 0.99})],
        [week(0.99, 72), week(0.1, 72)],
    ],
    ids=["none", "no-time", "past", "now", "other-agent", "newer-no-time", "newer"],
)
def test_unknown_or_low_share_runs(runs: list[Artifact]) -> None:
    assert hold("claude", RESERVE, runs, NOW) is None


@pytest.mark.parametrize(
    "runs",
    [
        [week(0.1, 72), week(0.99, 72)],
        # A run without shares says nothing about them.
        [week(0.99, 72), run()],
        [week(0.99, 72, agent=None)],
    ],
    ids=["newer", "no-shares-after", "record-without-agent"],
)
def test_last_report_of_a_window_counts(runs: list[Artifact]) -> None:
    assert hold("claude", RESERVE, runs, NOW) is not None


@pytest.mark.parametrize("reserve", [None, Reserve()], ids=["none", "empty"])
def test_no_values_no_wait(reserve: Reserve | None) -> None:
    assert hold("claude", reserve, [week(0.99, 72)], NOW) is None


def test_window_without_values_has_no_rule() -> None:
    reserve = Reserve.model_validate({"five_hour": FIVE})
    assert hold("claude", reserve, [week(0.99, 72)], NOW) is None


def roles(**agents: str) -> dict[str, Role]:
    found = {}
    for name in ("analyst", "architect", "engineer", "check", "reviewer"):
        role = load_role(FIXTURE / "roles", name)
        if name in agents:
            role = role.model_copy(update={"agent": agents[name]})
        found[name] = role
    return found


def task(state: State) -> Task:
    values: dict[str, Any] = dict.fromkeys(Task.model_fields)
    values |= {
        "id": 1,
        "title": "t",
        "text": "t",
        "allow_protected": False,
        "state": state,
        "attempt": 0,
        "base_moves": (),
        "platform_commits": (),
        "plan_ready": False,
        "owner_history": (),
        "spec_rounds": 0,
        "design_rounds": 0,
        "manual_merge": False,
        "created_at": NOW,
        "updated_at": NOW,
    }
    return Task.model_validate(values)


@pytest.mark.parametrize(
    ("state", "waits"),
    [
        # The role of the step is claude, the others of the fixture are codex.
        ("analyze", False),
        ("design", True),
        ("implement", False),
        ("check", False),
        ("review", True),
        ("publish", False),
        ("waits_merge", False),
    ],
)
def test_the_agent_of_the_step_counts(state: State, waits: bool) -> None:
    found = task_hold(task(state), FLOW, roles(), RESERVE, [week(0.99, 72)], NOW)
    assert (found is not None) == waits


@pytest.mark.parametrize(
    ("state", "missing"),
    [("analyze", "analyst"), ("design", "architect"), ("review", "reviewer")],
)
def test_step_without_its_role_does_not_wait(state: State, missing: str) -> None:
    every = roles(analyst="claude", architect="claude", reviewer="claude")
    runs = [week(0.99, 72)]
    assert task_hold(task(state), FLOW, every, RESERVE, runs, NOW) is not None
    flow = FLOW.model_copy(update={missing: None})
    assert task_hold(task(state), flow, every, RESERVE, runs, NOW) is None


HELD = Hold("claude", (HeldWindow("seven_day", 0.85, NOW + 48 * HOUR),))


@pytest.mark.parametrize(
    ("pause", "told"),
    [(None, True), (-1, True), (47, True), (48, False), (49, False)],
)
def test_long_pause_needs_no_other_text(pause: int | None, told: bool) -> None:
    not_before = None if pause is None else NOW + pause * HOUR
    assert to_tell(HELD, not_before) == (HELD if told else None)
    assert to_tell(None, not_before) is None


def test_texts() -> None:
    both = Hold(
        "claude",
        (
            HeldWindow("five_hour", 0.95, NOW + HOUR),
            HeldWindow("seven_day", 0.85, NOW + 48 * HOUR),
        ),
    )
    start = start_text(NOW + 48 * HOUR)
    assert start == f"{(NOW + 48 * HOUR).astimezone():%d.%m.%Y %H:%M}"
    assert hold_text(both) == (
        f"no new claude run starts before {start}, to keep a part of the subscription "
        "for the maintainer: 5-hour window 95% used, week 85% used, by the last saved "
        "report of each window"
    )
    note = row_note(both)
    assert "claude 5-hour window 95% used, week 85% used" in note
    assert "`status`" in note and start not in note


def test_time_without_a_local_form_is_given_in_utc() -> None:
    last = datetime.max.replace(tzinfo=UTC)
    assert "9999" in start_text(last)


def load_with(folder: Path, reserve: str) -> Reserve | None:
    data = yaml.safe_load((FIXTURE / "config.yaml").read_text())
    path = folder / "config.yaml"
    path.write_text(f"{yaml.safe_dump(data)}{reserve}\n")
    return load_config(path).reserve


@pytest.mark.parametrize(
    "text",
    ["", "reserve:", "reserve: {}", "reserve: {five_hour: null}"],
    ids=["missing", "null", "empty", "null-window"],
)
def test_config_without_values(tmp_path: Path, text: str) -> None:
    loaded = load_with(tmp_path, text)
    assert loaded is None or loaded == Reserve()


@pytest.mark.parametrize(
    ("window", "percent", "hours"),
    [
        ("five_hour", 1, 0),
        ("five_hour", 100, 4.9),
        ("seven_day", 80.5, 167.9),
    ],
)
def test_config_with_one_window(
    tmp_path: Path, window: str, percent: float, hours: float
) -> None:
    values = f"{{used_percent: {percent}, hours_before_reset: {hours}}}"
    loaded = load_with(tmp_path, f"reserve: {{{window}: {values}}}")
    assert loaded is not None
    assert loaded.model_dump(exclude_none=True) == {
        window: {"used_percent": percent, "hours_before_reset": hours}
    }


@pytest.mark.parametrize(
    "window",
    [
        "five_hour: {used_percent: 80}",
        "five_hour: {hours_before_reset: 1}",
        "five_hour: {used_percent: 80, hours_before_reset: null}",
        "five_hour: {used_percent: 0.8, hours_before_reset: 1}",
        "five_hour: {used_percent: 101, hours_before_reset: 1}",
        "five_hour: {used_percent: 80, hours_before_reset: -1}",
        "five_hour: {used_percent: 80, hours_before_reset: 5}",
        "seven_day: {used_percent: 80, hours_before_reset: 168}",
        "seven_day: {used_percent: '80', hours_before_reset: 24}",
        "seven_day: {used_percent: 80, hours_before_reset: true}",
        "seven_day: {used_percent: .nan, hours_before_reset: 24}",
        "seven_day: {used_percent: 80, hours_before_reset: .inf}",
        "seven_day: {used_percent: 80, hours_before_reset: 24, MARKER: 1}",
        "month: {used_percent: 80, hours_before_reset: 24}",
    ],
)
def test_wrong_value_is_refused(tmp_path: Path, window: str) -> None:
    with pytest.raises(ValueError, match="reserve"):
        load_with(tmp_path, f"reserve: {{{window}}}")


@pytest.mark.parametrize(
    "text",
    [
        "reserve: MARKER",
        "reserve: {seven_day: MARKER}",
        "reserve: {seven_day: {used_percent: MARKER, hours_before_reset: 24}}",
    ],
)
def test_error_shows_no_value(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match="reserve") as error:
        load_with(tmp_path, text)
    assert "MARKER" not in str(error.value)
