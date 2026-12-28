"""Where the time of merged tasks went, from plain tasks and events."""

from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

import pytest

from commiteam.orchestrator.stats import Period, chosen_period
from commiteam.orchestrator.store import Cause, Event, Kind, State, Task
from commiteam.orchestrator.task_time import (
    STEPS,
    Merged,
    merged_tasks,
    time_section,
    top_step_line,
)

START = datetime(2026, 12, 14, tzinfo=UTC)


class Row(NamedTuple):
    """An event and how long it lasts, up to the next one."""

    kind: Kind
    step: State
    cause: Cause
    minutes: float = 0
    # A pause has a time for the retry, after this many minutes.
    retry_after: float | None = None


class Saved(NamedTuple):
    task: Task
    events: list[Event]


def work(step: State, minutes: float = 0) -> Row:
    return Row("work", step, "dispatched", minutes)


def event(
    at: datetime | None,
    kind: Kind,
    step: State,
    cause: Cause,
    retry_at: datetime | None = None,
) -> Event:
    return Event(at=at, kind=kind, step=step, cause=cause, note=None, retry_at=retry_at)


def timeline(*rows: Row, first_wait: float = 0, start: datetime = START) -> list[Event]:
    """The addition, the rows and then the merge."""
    events = [event(start, "queue", "analyze", "added")]
    moment = start + timedelta(minutes=first_wait)
    for row in rows:
        retry_at = None
        if row.retry_after is not None:
            retry_at = moment + timedelta(minutes=row.retry_after)
        events.append(event(moment, row.kind, row.step, row.cause, retry_at))
        moment += timedelta(minutes=row.minutes)
    return [*events, event(moment, "finished", "merged", "merged")]


def interrupted(step: State) -> Event:
    return event(None, "unknown", step, "interrupted")


def saved(
    events: list[Event],
    id: int = 1,
    title: str = "A",
    state: State = "merged",
    updated_at: datetime | None = None,
) -> Saved:
    fields = dict.fromkeys(Task.model_fields) | {
        "id": id,
        "title": title,
        "text": "text",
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
        "created_at": START,
        "updated_at": updated_at or events[-1].at or START,
    }
    return Saved(Task.model_validate(fields), events)


def measured(*tasks: Saved, period: Period | None = None) -> Merged:
    return merged_tasks(tasks, period)


def section(*tasks: Saved, period: Period | None = None) -> str:
    return time_section(measured(*tasks, period=period), period)


def minutes(*values: float) -> list[timedelta]:
    return [timedelta(minutes=value) for value in values]


# A has every part: a question, a limit of the subscription and one of the reserve,
# an error, returns of the check, the reviewer and the architect, the last attempt
# and a PR that was updated while it waited for the merge.
A = timeline(
    work("analyze", 4),
    Row("questions", "needs_owner", "questions", 6),
    Row("queue", "analyze", "answer", 5),
    work("analyze", 3),
    Row("queue", "design", "done"),
    work("design", 4),
    Row("queue", "analyze", "bad_spec"),
    work("analyze", 3),
    Row("queue", "design", "done"),
    work("design", 6),
    Row("queue", "implement", "done"),
    work("implement", 5),
    Row("queue", "check", "done"),
    work("check", 2),
    Row("queue", "implement", "check_failed"),
    # The loop was stopped long after the time for the retry.
    Row("failure", "implement", "failure", 5, retry_after=1),
    work("implement", 5),
    Row("queue", "check", "done"),
    work("check", 2),
    Row("no_attempts", "needs_owner", "check_failed"),
    Row("queue", "implement", "retry"),
    Row("limit", "implement", "limit", 6, retry_after=2),
    work("implement", 5),
    Row("queue", "check", "done"),
    work("check", 3),
    Row("queue", "review", "done"),
    work("review", 4),
    Row("queue", "implement", "changes_requested"),
    # A wait for the reserve has no time for a retry.
    Row("limit", "implement", "limit", 4),
    work("implement", 5),
    Row("queue", "check", "done"),
    work("check", 3),
    Row("queue", "review", "done"),
    work("review", 6),
    Row("queue", "publish", "done"),
    work("publish", 2),
    Row("manual_merge", "waits_merge", "done", 4),
    work("waits_merge", 1),
    Row("manual_merge", "waits_merge", "base_moved", 5),
    Row("queue", "publish", "send_back"),
    work("publish", 2),
    first_wait=2,
)
B = timeline(work("implement", 10), work("check", 5), work("publish", 5), first_wait=40)
REPORT = """\
## Time of the merged tasks

All saved merged tasks. A task counts by the merge that the queue recorded, with its \
whole time.

The time of a task goes from the start of its first step to its merge.
The time of a step includes time while the loop was stopped during that step.
The wait for a limit includes the part of the limit that is kept for the maintainer.
The update of a PR that waits for the merge is publishing.
After a cancellation, the time until the merge of the PR is a wait for the maintainer.

### All counted tasks: 2

- Median wait before the first step, not in the task time: 21 min 0 s
- analysis: median 5 min 0 s, share 8.3%
- design: median 5 min 0 s, share 8.3%
- implementation: median 15 min 0 s, share 25.0%
- check: median 7 min 30 s, share 12.5%
- review: median 5 min 0 s, share 8.3%
- publishing: median 5 min 0 s, share 8.3%
- wait for a turn: median 2 min 30 s, share 4.2%
- wait for a limit: median 5 min 0 s, share 8.3%
- wait after an error: median 2 min 30 s, share 4.2%
- wait for the maintainer: median 7 min 30 s, share 12.5%

### The slowest tenth of them: 1

- Median wait before the first step, not in the task time: 2 min 0 s
- analysis: median 10 min 0 s, share 10.0%
- design: median 10 min 0 s, share 10.0%
- implementation: median 20 min 0 s, share 20.0%
- check: median 10 min 0 s, share 10.0%
- review: median 10 min 0 s, share 10.0%
- publishing: median 5 min 0 s, share 5.0%
- wait for a turn: median 5 min 0 s, share 5.0%
- wait for a limit: median 10 min 0 s, share 10.0%
- wait after an error: median 5 min 0 s, share 5.0%
- wait for the maintainer: median 15 min 0 s, share 15.0%

### Work sent back, in all counted tasks

- check: returns 2, tasks 1
- reviewer: returns 1, tasks 1
- architect: returns 1, tasks 1

### Repeated runs, in all counted tasks

Each run of a step after the first one in the same task.
- analysis: runs 2, time 6 min 0 s
- design: runs 1, time 6 min 0 s
- implementation: runs 3, time 15 min 0 s
- check: runs 3, time 8 min 0 s
- review: runs 1, time 6 min 0 s
- publishing: runs 2, time 3 min 0 s

### Longest tasks

- task 1: A, 1 h 40 min 0 s
- task 2: B, 20 min 0 s
"""


def test_report_of_known_tasks() -> None:
    assert section(saved(A), saved(B, id=2, title="B")) == REPORT


@pytest.mark.usefixtures("berlin_zone")
def test_merges_at_the_edges_of_the_period() -> None:
    period = chosen_period(date(2026, 10, 1), date(2026, 12, 1))
    assert period is not None
    second = timedelta(seconds=1)
    merges = [period.start, period.end - second, period.start - second, period.end]
    tasks = []
    for id, merge in enumerate(merges, start=1):
        # Each task began two hours before its merge.
        rows = timeline(work("implement", 120), start=merge - timedelta(hours=2))
        tasks.append(saved(rows, id=id))

    counted = measured(*tasks, period=period).counted

    assert [task.id for task in counted] == [1, 2]
    assert [task.total for task in counted] == minutes(120, 120)
    assert len(measured(*tasks).counted) == 4
    text = section(*tasks, period=period)
    assert "Tasks merged from 2026-10-01 up to, but not including, 2026-12-01" in text


ONE = timeline(work("implement", 10), work("publish", 5))


def changed(index: int, **values: object) -> list[Event]:
    """ONE with other values in one of its events."""
    return [*ONE[:index], ONE[index].model_copy(update=values), *ONE[index + 1 :]]


UNUSABLE = {
    "unrecorded": [event(None, "unknown", "merged", "unrecorded")],
    "no addition": ONE[1:],
    "no dispatch": [ONE[0], ONE[-1]],
    "no merge": ONE[:-1],
    "no events": [],
    "time goes back": changed(2, at=START - timedelta(days=1)),
    "unknown interval": changed(2, kind="finished", step="merged"),
}


@pytest.mark.parametrize("rows", UNUSABLE.values(), ids=UNUSABLE)
def test_task_without_a_usable_timeline_is_left_out(rows: list[Event]) -> None:
    task = saved(rows, updated_at=START)
    period = Period(START - timedelta(days=2), START + timedelta(days=2))

    assert measured(saved(ONE, id=2), task, period=period).left_out == 1
    merged = measured(task, period=period)
    assert merged == Merged((), 1)
    assert top_step_line(merged.counted) is None


def test_unrecorded_history_before_a_merge_is_left_out() -> None:
    rows = [
        event(None, "unknown", "publish", "unrecorded"),
        event(START, "finished", "merged", "merged"),
    ]
    assert measured(saved(rows)) == Merged((), 1)


def test_task_merged_outside_the_period_is_not_left_out() -> None:
    later = Period(START + timedelta(days=1), START + timedelta(days=2))
    # The queue saved something for the task in the period, but the merge is known.
    incomplete = saved(ONE[1:], updated_at=later.start)
    assert measured(incomplete, period=later) == Merged((), 0)
    # Without a recorded merge, the last time of the queue counts.
    unknown = saved(UNUSABLE["unrecorded"], updated_at=later.start)
    assert measured(unknown, period=later) == Merged((), 1)
    assert measured(saved(UNUSABLE["unrecorded"]), period=later) == Merged((), 0)


def test_interrupted_work_is_one_step_up_to_the_next_event() -> None:
    rows = timeline(work("implement", 60), work("implement", 10), work("check", 30))
    rows.insert(2, interrupted("implement"))

    merged = measured(saved(rows))

    [task] = merged.counted
    assert task.spent("implement") == timedelta(minutes=70)
    assert task.repeated("implement") == minutes(10)
    assert (task.total, task.returns, merged.left_out) == (
        timedelta(minutes=100),
        (),
        0,
    )
    assert top_step_line(merged.counted) == (
        "Most work time in the merged tasks: implementation, 1 h 10 min 0 s in total "
        "(tasks counted: 1)."
    )
    text = section(saved(rows))
    assert "- implementation: runs 1, time 10 min 0 s\n" in text
    assert "- task 1: A, 1 h 40 min 0 s\n" in text
    assert "includes time while the loop was stopped" in text


def test_publishing_that_was_interrupted_lasts_up_to_the_merge() -> None:
    rows = timeline(work("implement", 20), work("publish", 30))
    rows.insert(3, interrupted("publish"))

    [task] = measured(saved(rows)).counted

    assert task.spent("publish") == timedelta(minutes=30)
    assert task.repeated("publish") == []
    line = top_step_line([task])
    assert line is not None and "publishing, 30 min 0 s" in line


def test_equal_times_count_and_a_total_of_zero_has_no_shares() -> None:
    text = section(saved(timeline(work("implement"), work("publish"))))

    assert "### All counted tasks: 1\n" in text
    assert "- implementation: median 0 s, share unknown\n" in text
    assert "- task 1: A, 0 s\n" in text


def test_tiny_times_are_not_shown_as_nothing() -> None:
    rows = timeline(
        work("implement", 60), Row("queue", "check", "done", 0.0001), work("check", 60)
    )

    text = section(saved(rows))

    assert "wait for a turn: median less than 0.1 s, share less than 0.1%\n" in text


@pytest.mark.parametrize(
    ("tasks", "sentence"),
    [
        ([], "There are no merged tasks."),
        (
            [saved(ONE, state="cancelled"), saved(ONE, id=2, state="publish")],
            "There are no merged tasks.",
        ),
        (
            [saved(ONE[1:])],
            "Merged tasks left out, because the timeline is not complete or its times "
            "go back: 1.\n\nNo merged task with a usable timeline, so there are no "
            "times.",
        ),
    ],
    ids=["no tasks", "none merged", "all left out"],
)
def test_nothing_to_count(tasks: list[Saved], sentence: str) -> None:
    text = section(*tasks)

    assert text.endswith(f"\n{sentence}\n")
    assert "###" not in text and "median" not in text and "%" not in text


def test_no_merge_in_the_period() -> None:
    later = Period(START + timedelta(days=1), START + timedelta(days=2))
    text = section(saved(ONE), period=later)
    assert text.endswith("\n\nNo tasks were merged in this period.\n")
    assert "left out" not in text


@pytest.mark.parametrize(("count", "slowest"), [(10, 1), (11, 2)])
def test_slowest_tenth_and_longest_tasks(count: int, slowest: int) -> None:
    # Two tasks share the longest time, so the lower number comes first.
    lengths = {id: id for id in range(1, count + 1)} | {2: count}
    tasks = [
        saved(timeline(work("implement", length)), id=id, title="*a* [b](c)\n# d")
        for id, length in sorted(lengths.items(), reverse=True)
    ]

    text = section(*tasks)

    assert f"### The slowest tenth of them: {slowest}\n" in text
    longest = text.split("### Longest tasks\n\n")[1].splitlines()
    assert [line.split(":")[0] for line in longest] == [
        "- task 2",
        f"- task {count}",
        f"- task {count - 1}",
        f"- task {count - 2}",
        f"- task {count - 3}",
    ]
    assert longest[0] == rf"- task 2: \*a\* \[b\](c) # d, {count} min 0 s"


def test_waits_before_the_first_step_are_apart() -> None:
    rows = timeline(
        Row("limit", "analyze", "limit", 5),
        Row("blocked", "needs_owner", "blocked", 7),
        Row("queue", "analyze", "retry", 1),
        # Neither a skipped step nor a failed one has to save a run.
        work("analyze"),
        Row("queue", "design", "skipped"),
        work("design", 3),
        Row("failure", "design", "failure", 2),
        work("design", 4),
        first_wait=1,
    )

    [task] = measured(saved(rows)).counted

    assert task.first_wait == timedelta(minutes=14)
    assert task.total == timedelta(minutes=9)
    assert task.repeated("design") == minutes(4)
    assert (task.spent("limit"), task.spent("owner")) == (timedelta(0), timedelta(0))


def test_cancelled_task_counts_once_its_pull_is_merged() -> None:
    cancelled = Row("finished", "cancelled", "cancelled", 30)
    rows = timeline(work("publish", 2), cancelled)

    [task] = measured(saved(rows)).counted

    assert task.spent("owner") == timedelta(minutes=30)
    assert measured(saved(rows[:-1], state="cancelled")) == Merged((), 0)


def test_equal_work_names_the_first_step() -> None:
    rows = timeline(*(work(step, 5) for step in reversed(STEPS)))
    line = top_step_line(measured(saved(rows)).counted)
    assert line is not None and ": analysis, 5 min 0 s" in line
