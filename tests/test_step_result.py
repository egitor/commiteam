"""When another agent or model ends the pause of a limit, with plain values."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from commiteam.orchestrator.limit_pause import ended
from commiteam.orchestrator.store import Event, Run, State, Task
from commiteam.runner.artifact import Artifact, Status
from commiteam.runner.roles import Role

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
LATER = NOW + timedelta(days=5)


def task(not_before: datetime | None = LATER) -> Task:
    values: dict[str, Any] = dict.fromkeys(Task.model_fields)
    values |= {
        "id": 1,
        "title": "Add zero",
        "text": "Support zero.",
        "allow_protected": False,
        "state": "review",
        "attempt": 0,
        "base_moves": (),
        "platform_commits": (),
        "plan_ready": False,
        "owner_history": (),
        "spec_rounds": 0,
        "design_rounds": 0,
        "manual_merge": False,
        "not_before": not_before,
        "created_at": NOW,
        "updated_at": NOW,
    }
    return Task.model_validate(values)


def event(**change: Any) -> Event:
    values: dict[str, Any] = {
        "at": NOW,
        "kind": "limit",
        "step": "review",
        "cause": "limit",
        "note": None,
        "retry_at": LATER,
    }
    return Event.model_validate(values | change)


def run(
    agent: str | None = "codex",
    model: str | None = "gpt",
    status: Status = "limit",
    step: State = "review",
) -> Run:
    artifact = Artifact(
        task_id="run-1",
        role="reviewer",
        base_ref="main",
        status=status,
        branch=None,
        commits=[],
        changed_paths=[],
        summary="",
        started_at=NOW,
        duration_s=1,
        peak_memory_mb=None,
        agent=agent,
        model=model,
    )
    return Run(task_id=1, step=step, artifact=artifact)


def role(agent: str = "codex", model: str = "gpt", effort: str = "high") -> Role:
    return Role.model_validate(
        {
            "agent": agent,
            "model": model,
            "effort": effort,
            "prompt": "prompt.md",
            "limits": {"memory": "2g", "cpus": 2, "timeout_minutes": 5},
            "network": {"allow": []},
            "write": [],
            "append": [],
            "mounts": [],
            "write_mounts": [],
            "max_added_kb": None,
        }
    )


@pytest.mark.parametrize(
    ("present", "expected"),
    [
        (role("claude", "gpt"), True),
        (role(model="other"), True),
        (role(), False),
        (role(effort="low"), False),
        (None, False),
    ],
    ids=["agent", "model", "same", "effort", "no role"],
)
def test_only_another_agent_or_model_ends_the_pause(
    present: Role | None, expected: bool
) -> None:
    assert ended(task(), [event()], [run()], present, NOW) == expected


@pytest.mark.parametrize(
    "change",
    [
        lambda: ([event(kind="failure", cause="failure")], [run()]),
        lambda: ([event(retry_at=None)], [run()]),
        lambda: ([event(retry_at=LATER - timedelta(seconds=1))], [run()]),
        lambda: ([event(step="implement")], [run()]),
        lambda: ([event(), event(kind="work", cause="dispatched")], [run()]),
        lambda: ([], [run()]),
        lambda: ([event()], []),
        lambda: ([event()], [run(status="error")]),
        lambda: ([event()], [run(), run(status="ok")]),
        lambda: ([event()], [run(step="implement")]),
    ],
    ids=[
        "failure after a limit",
        "wait for the reserve",
        "another time",
        "another step",
        "old event",
        "no event",
        "no run",
        "failed run",
        "later run",
        "run of another step",
    ],
)
def test_only_the_pause_of_a_real_limit_ends(
    change: Callable[[], tuple[list[Event], list[Run]]],
) -> None:
    events, runs = change()
    assert not ended(task(), events, runs, role("claude", "other"), NOW)


@pytest.mark.parametrize(
    ("used", "expected"),
    [
        (run(agent=None, model="old"), True),
        (run(agent="claude", model=None), True),
        (run(agent=None), False),
        (run(model=None), False),
        (run(agent=None, model=None), False),
    ],
    ids=["model differs", "agent differs", "agent unknown", "model unknown", "both"],
)
def test_unknown_name_is_no_proof_of_a_change(used: Run, expected: bool) -> None:
    assert ended(task(), [event()], [used], role(), NOW) == expected


@pytest.mark.parametrize("not_before", [None, NOW, NOW - timedelta(seconds=1)])
def test_without_a_pause_nothing_ends(not_before: datetime | None) -> None:
    events = [event(retry_at=not_before)]
    present = role("claude", "other")
    assert not ended(task(not_before), events, [run()], present, NOW)
