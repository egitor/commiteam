"""Keep a part of the subscription limit for the maintainer: when a step with an agent
waits, and what the maintainer reads about it. No input and no output.

Nothing of a wait is saved. So changed values count at the next look.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from commiteam.orchestrator.digest import WINDOWS
from commiteam.orchestrator.limits import local_time, reports
from commiteam.orchestrator.store import State, Task
from commiteam.runner.artifact import Artifact
from commiteam.runner.config import FiveHourReserve, Reserve, WeekReserve, Workflow
from commiteam.runner.roles import Role


class HeldWindow(NamedTuple):
    """A window that holds a step back."""

    name: str
    share: float
    # From this time on, the rest of the window would be lost anyway.
    until: datetime


class Hold(NamedTuple):
    agent: str
    # Never empty.
    windows: tuple[HeldWindow, ...]

    @property
    def until(self) -> datetime:
        return max(window.until for window in self.windows)


def configured(reserve: Reserve | None) -> bool:
    return bool(_rules(reserve))


def role_of(state: State, flow: Workflow) -> str | None:
    """The role of the agent that the step of this state starts. None: it has none."""
    roles: dict[State, str | None] = {
        "analyze": flow.analyst,
        "design": flow.architect,
        "implement": flow.author,
        "review": flow.reviewer,
    }
    return roles.get(state)


def may_hold(task: Task, flow: Workflow, reserve: Reserve | None) -> bool:
    """Can the step of the task wait at all? If not, nothing has to be read for it."""
    return configured(reserve) and role_of(task.state, flow) is not None


def hold(
    agent: str, reserve: Reserve | None, runs: Sequence[Artifact], now: datetime
) -> Hold | None:
    """What holds back a run of the agent. None: it can start. runs: all saved runs
    in the order they were saved."""
    latest = reports(agent, runs)
    held = []
    for name, rule in _rules(reserve).items():
        report = latest.get(name)
        # Without a reset in the future, the present share is unknown.
        if report is None or report.reset is None or report.reset <= now:
            continue
        near = timedelta(hours=rule.hours_before_reset)
        if report.share >= rule.used_percent / 100 and report.reset - now > near:
            held.append(HeldWindow(name, report.share, report.reset - near))
    return Hold(agent, tuple(held)) if held else None


def task_hold(
    task: Task,
    flow: Workflow,
    roles: Mapping[str, Role],
    reserve: Reserve | None,
    runs: Sequence[Artifact],
    now: datetime,
) -> Hold | None:
    """What holds back the agent of the next step of the task."""
    name = role_of(task.state, flow)
    if name is None:
        return None
    return hold(roles[name].agent, reserve, runs, now)


def to_tell(found: Hold | None, not_before: datetime | None) -> Hold | None:
    """What the reports tell beside a pause of the task. If the pause lasts long
    enough, the texts about it are true alone."""
    if found and not_before and not_before >= found.until:
        return None
    return found


def start_text(moment: datetime) -> str:
    """In the local time of the maintainer, if the time has one."""
    # The time comes from a sandbox log.
    return local_time(moment) or f"{moment.astimezone(UTC):%d.%m.%Y %H:%M} UTC"


def hold_text(found: Hold) -> str:
    # About the next start, so that it stays true while an agent already runs.
    return (
        f"no new {found.agent} run starts before {start_text(found.until)}, to keep "
        f"a part of the subscription for the maintainer: {_shares(found)}, by the last "
        "saved report of each window"
    )


def row_note(found: Hold) -> str:
    """For the timeline. It names no time, because the maintainer can change it."""
    return (
        "The wait for the part of the subscription that is kept for the maintainer "
        f"began: {found.agent} {_shares(found)}. `status` shows the present start "
        "time."
    )


def _rules(reserve: Reserve | None) -> dict[str, FiveHourReserve | WeekReserve]:
    """The configured windows by the names that the runs report."""
    if reserve is None:
        return {}
    windows = {"five_hour": reserve.five_hour, "seven_day": reserve.seven_day}
    return {name: rule for name, rule in windows.items() if rule is not None}


def _shares(found: Hold) -> str:
    return ", ".join(
        f"{WINDOWS[window.name]} {window.share:.0%} used" for window in found.windows
    )
