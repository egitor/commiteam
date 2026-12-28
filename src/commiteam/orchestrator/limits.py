"""The lines of `status` about the subscription. No input and no output."""

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import NamedTuple

from commiteam.orchestrator.digest import WINDOWS, agent_of_shares
from commiteam.orchestrator.text import _one_line
from commiteam.runner.artifact import Artifact

_TIME = "%d.%m.%Y %H:%M"


class Report(NamedTuple):
    """What one run said about one limit window."""

    share: float
    reset: datetime | None
    at: datetime


def limit_lines(
    agents: Collection[str], runs: Sequence[Artifact], now: datetime
) -> list[str]:
    """One line for each agent but the shell. runs: in the order they were saved."""
    return [
        f"Subscription of {agent}: {_text(reports(agent, runs), now)}"
        for agent in sorted(set(agents) - {"shell"})
    ]


def reports(agent: str, runs: Sequence[Artifact]) -> dict[str, Report]:
    """The last saved report of each window. runs: in the order they were saved."""
    latest: dict[str, Report] = {}
    for run in runs:
        if agent_of_shares(run) != agent or run.usage is None:
            continue
        for window, share in run.usage.limits.items():
            reset = run.usage.limit_resets.get(window)
            latest[window] = Report(share, reset, run.started_at)
    return latest


def _text(latest: dict[str, Report], now: datetime) -> str:
    if latest:
        return " | ".join(
            _window(name, report, now) for name, report in sorted(latest.items())
        )
    return "the used shares are unknown, no saved run reported them"


def _window(name: str, report: Report, now: datetime) -> str:
    # The name comes from a sandbox log.
    label = WINDOWS.get(name) or _one_line(name) or "unnamed window"
    run = f"the run of {report.at.astimezone():{_TIME}}"
    reset = report.reset
    shown = local_time(reset) if reset else None
    if reset is None or shown is None:
        return (
            f"{label}: {run} reported {report.share:.0%} used, "
            "the reset time is unknown"
        )
    if reset <= now:
        return (
            f"{label}: reset at {shown}, after the report of {run}, "
            "so the present share is unknown"
        )
    return f"{label}: {report.share:.0%} used, resets at {shown}, reported by {run}"


def local_time(reset: datetime) -> str | None:
    """In the local time of the maintainer. None if the change of the zone leaves the
    range of times: the time comes from a sandbox log."""
    try:
        return f"{reset.astimezone():{_TIME}}"
    except OverflowError, ValueError, OSError:
        return None
