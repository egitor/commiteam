"""Where the time of the merged tasks went, from their saved timelines.

Without input and output. The command `stats` and the digest use the same selection
and measurement, so their numbers cannot differ.
"""

import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, NamedTuple

from commiteam.orchestrator.stats import Period, _duration
from commiteam.orchestrator.store import Cause, Event, Kind, State, Task
from commiteam.orchestrator.text import _plain

type Part = State | Literal["queue", "limit", "failure", "owner"]

# The order counts: the report lists the parts so, and of two equal steps the first
# one wins.
STEPS: dict[State, str] = {
    "analyze": "analysis",
    "design": "design",
    "implement": "implementation",
    "check": "check",
    "review": "review",
    "publish": "publishing",
}
WAITS: dict[Part, str] = {
    "queue": "wait for a turn",
    "limit": "wait for a limit",
    "failure": "wait after an error",
    "owner": "wait for the maintainer",
}
# Who sent the work back, by the cause of the event.
RETURNS: dict[Cause, str] = {
    "check_failed": "check",
    "changes_requested": "reviewer",
    "bad_spec": "architect",
}
# Events after which the task waits for the maintainer.
_OWNER_KINDS: frozenset[Kind] = frozenset(
    {"questions", "no_attempts", "blocked", "manual_merge"}
)
_LONGEST = 5


class Visit(NamedTuple):
    part: Part
    time: timedelta


@dataclass(frozen=True)
class TaskTime:
    id: int
    title: str
    first_wait: timedelta  # from the addition to the first dispatch
    visits: tuple[Visit, ...]  # in saved order, from the first dispatch to the merge
    returns: tuple[Cause, ...]  # the causes in RETURNS

    @property
    def total(self) -> timedelta:
        return _sum(visit.time for visit in self.visits)

    def spent(self, part: Part) -> timedelta:
        return _sum(visit.time for visit in self.visits if visit.part == part)

    def repeated(self, step: State) -> list[timedelta]:
        """The times of the visits to this step after the first one."""
        return [visit.time for visit in self.visits if visit.part == step][1:]


class Merged(NamedTuple):
    counted: tuple[TaskTime, ...]
    left_out: int  # merged tasks without a usable timeline


def task_time(task: Task, events: Sequence[Event]) -> TaskTime | None:
    """None if the timeline does not tell the whole time of the merged task."""
    # An interruption has no time: the work before it stays open until the next event.
    events = [event for event in events if event.cause != "interrupted"]
    moments = [event.at for event in events if event.at is not None]
    if len(moments) != len(events) or moments != sorted(moments):
        return None
    if not events or events[0].cause != "added" or not _is_merge(events[-1]):
        return None
    works = (index for index, event in enumerate(events) if event.kind == "work")
    first = next(works, None)
    if first is None:
        return None
    visits = []
    for index in range(first, len(events) - 1):
        part = _part(events[index])
        if part is None:
            return None
        visits.append(Visit(part, moments[index + 1] - moments[index]))
    returns = tuple(event.cause for event in events if event.cause in RETURNS)
    first_wait = moments[first] - moments[0]
    return TaskTime(task.id, task.title, first_wait, tuple(visits), returns)


def _is_merge(event: Event) -> bool:
    return event.kind == "finished" and event.step == "merged"


def _part(opening: Event) -> Part | None:
    """The part of the time from this event to the next one. None: unknown."""
    if opening.kind == "work":
        # The update of a PR that waits for the merge is publishing.
        step = "publish" if opening.step == "waits_merge" else opening.step
        return step if step in STEPS else None
    if opening.kind == "queue" or opening.kind == "limit" or opening.kind == "failure":
        return opening.kind
    # A cancelled task with an open PR waits for the maintainer to settle the PR.
    cancelled = opening.kind == "finished" and opening.step == "cancelled"
    return "owner" if cancelled or opening.kind in _OWNER_KINDS else None


def is_merged(task: Task) -> bool:
    return task.state == "merged"


def merged_tasks(
    saved: Iterable[tuple[Task, Sequence[Event]]], period: Period | None
) -> Merged:
    """The tasks that were merged in the period, or all merged ones."""
    counted = []
    left_out = 0
    for task, events in saved:
        if not is_merged(task):
            continue
        if period and not period.start <= _merged_at(task, events) < period.end:
            continue
        if measured := task_time(task, events):
            counted.append(measured)
        else:
            left_out += 1
    return Merged(tuple(counted), left_out)


def _merged_at(task: Task, events: Sequence[Event]) -> datetime:
    """The recorded merge, else the last time that the queue has for the task."""
    merges = [event.at for event in events if _is_merge(event)]
    return (merges[-1] if merges else None) or task.updated_at


def time_section(merged: Merged, period: Period | None) -> str:
    """The section of the command `stats` about the time."""
    lines = ["## Time of the merged tasks", "", _selection(period)]
    if merged.left_out:
        lines.append(
            "Merged tasks left out, because the timeline is not complete or its "
            f"times go back: {merged.left_out}."
        )
    lines.append("")
    if merged.counted:
        lines += _report(merged.counted)
    elif merged.left_out:
        lines.append("No merged task with a usable timeline, so there are no times.")
    elif period is None:
        lines.append("There are no merged tasks.")
    else:
        lines.append("No tasks were merged in this period.")
    return "\n".join(lines) + "\n"


def _selection(period: Period | None) -> str:
    whole = "by the merge that the queue recorded, with its whole time"
    if period is None:
        return f"All saved merged tasks. A task counts {whole}."
    return (
        f"Tasks merged from {period.start.date().isoformat()} up to, but not "
        f"including, {period.end.date().isoformat()} (local midnight). A task counts "
        f"{whole}, also the time before the period."
    )


def _report(counted: Sequence[TaskTime]) -> list[str]:
    longest = sorted(counted, key=lambda task: (-task.total, task.id))
    slowest = longest[: (len(longest) + 9) // 10]
    return [
        "The time of a task goes from the start of its first step to its merge.",
        "The time of a step includes time while the loop was stopped during that step.",
        "The wait for a limit includes the part of the limit that is kept for the "
        "maintainer.",
        "The update of a PR that waits for the merge is publishing.",
        "After a cancellation, the time until the merge of the PR is a wait for the "
        "maintainer.",
        "",
        f"### All counted tasks: {len(counted)}",
        "",
        *_group(counted),
        "",
        f"### The slowest tenth of them: {len(slowest)}",
        "",
        *_group(slowest),
        "",
        "### Work sent back, in all counted tasks",
        "",
        *_returns(counted),
        "",
        "### Repeated runs, in all counted tasks",
        "",
        "Each run of a step after the first one in the same task.",
        *_repeats(counted),
        "",
        "### Longest tasks",
        "",
        *[
            f"- task {task.id}: {_plain(task.title)}, {_time(task.total)}"
            for task in longest[:_LONGEST]
        ],
    ]


def _group(tasks: Sequence[TaskTime]) -> list[str]:
    """For each part the median of one task and the share in the summed time."""
    first_wait = _median([task.first_wait for task in tasks])
    lines = [f"- Median wait before the first step, not in the task time: {first_wait}"]
    total = _sum(task.total for task in tasks)
    for part, name in (STEPS | WAITS).items():
        times = [task.spent(part) for task in tasks]
        lines.append(
            f"- {name}: median {_median(times)}, share {_share(_sum(times), total)}"
        )
    return lines


def _returns(tasks: Sequence[TaskTime]) -> list[str]:
    lines = []
    for cause, name in RETURNS.items():
        counts = [task.returns.count(cause) for task in tasks]
        sent_back = sum(count > 0 for count in counts)
        lines.append(f"- {name}: returns {sum(counts)}, tasks {sent_back}")
    return lines


def _repeats(tasks: Sequence[TaskTime]) -> list[str]:
    lines = []
    for step, name in STEPS.items():
        times = [time for task in tasks for time in task.repeated(step)]
        lines.append(f"- {name}: runs {len(times)}, time {_time(_sum(times))}")
    return lines


def top_step_line(counted: Sequence[TaskTime]) -> str | None:
    """The line of the digest about the step with the most work. None: no task."""
    if not counted:
        return None
    sums = {step: _sum(task.spent(step) for task in counted) for step in STEPS}
    step = max(sums, key=sums.__getitem__)
    return (
        f"Most work time in the merged tasks: {STEPS[step]}, {_time(sums[step])} "
        f"in total (tasks counted: {len(counted)})."
    )


def _sum(times: Iterable[timedelta]) -> timedelta:
    return sum(times, timedelta())


def _median(times: Sequence[timedelta]) -> str:
    seconds = statistics.median(time.total_seconds() for time in times)
    return _time(timedelta(seconds=seconds))


def _time(time: timedelta) -> str:
    seconds = time.total_seconds()
    # The wait between two steps lasts milliseconds, and "0 s" would say none.
    if seconds and not round(seconds, 1):
        return "less than 0.1 s"
    return _duration(seconds)


def _share(part: timedelta, total: timedelta) -> str:
    if not total:
        return "unknown"
    share = f"{part / total:.1%}"
    return "less than 0.1%" if part and share == "0.0%" else share
