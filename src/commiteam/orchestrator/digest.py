"""The weekly digest for the maintainer. It is made from the store, without an LLM."""

import os
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path

from commiteam.orchestrator.evidence import work_commit
from commiteam.orchestrator.stats import (
    Period,
    cautions,
    local_midnight,
    row_lines,
    stat_rows,
)
from commiteam.orchestrator.store import (
    Event,
    Run,
    State,
    Store,
    Task,
    whose_turn,
)
from commiteam.orchestrator.task_time import (
    STEPS,
    is_merged,
    merged_tasks,
    top_step_line,
)
from commiteam.orchestrator.text import _plain
from commiteam.runner.artifact import Artifact

NOTE_LENGTH = 300
SENT_BACK = "sent back by the maintainer"
WINDOWS = {"five_hour": "5-hour window", "seven_day": "week"}
# What to say about the wait of the task whose turn it is. None: it does not wait.
WaitText = Callable[[Task], str | None]
# The task as the loop takes it now: the queue can still have a pause that ended.
Present = Callable[[Task], Task]


def week_digest(
    store: Store,
    start: datetime,
    end: datetime,
    wait_text: WaitText = lambda _: None,
    present: Present = lambda task: task,
) -> str:
    """Markdown about [start, end). Times are shown in the local zone.

    Merged tasks and the usage belong to the week. The other sections show the queue
    as it is now.
    """
    # One read: a change meanwhile cannot give the wait to a task that is shown as
    # something else.
    tasks = [present(task) for task in store.tasks()]
    current = whose_turn(tasks)
    why = wait_text(current) if current else None
    wait = (current.id, why) if current and why else None
    period = Period(start, end)
    merged = merged_tasks(merged_timelines(tasks, store), period)
    most_work = top_step_line(merged.counted)
    first_day = start.astimezone()
    last_day = (end - timedelta(microseconds=1)).astimezone()
    sections = [
        [f"# Week {first_day:%d.%m.%Y} – {last_day:%d.%m.%Y}"],
        _done(tasks, start, end, most_work),
        _waiting(tasks),
        _in_work(tasks, store.now(), wait),
        _usage(store.all_runs(), period),
    ]
    return "\n\n".join("\n".join(lines) for lines in sections if lines) + "\n"


def merged_timelines(
    tasks: Sequence[Task], store: Store
) -> list[tuple[Task, Sequence[Event]]]:
    """Each merged task with its timeline, for merged_tasks."""
    # A merged task does not change any more, so its timeline fits the task, also
    # if something was saved since the tasks were read.
    return [(task, store.timeline(task.id)) for task in tasks if is_merged(task)]


def week_start(day: date) -> datetime:
    """The local midnight at the start of the ISO week of the day."""
    monday = day - timedelta(days=day.weekday())
    return local_midnight(monday)


def write_due(
    store: Store,
    folder: Path,
    now: datetime,
    wait_text: WaitText = lambda _: None,
    present: Present = lambda task: task,
) -> Path | None:
    """Write the digest of the last finished ISO week, if it is not there yet."""
    end = week_start(now.astimezone().date())
    start = week_start(end.date() - timedelta(days=7))
    year, week, _ = start.isocalendar()
    path = folder / f"{year}-W{week:02}.md"
    if path.exists() or not any(task.created_at < end for task in store.tasks()):
        return None
    folder.mkdir(parents=True, exist_ok=True)
    draft = path.with_suffix(".tmp")
    with draft.open("w") as file:
        file.write(week_digest(store, start, end, wait_text, present))
        file.flush()
        os.fsync(file.fileno())
    draft.replace(path)
    return path


def agent_of_shares(run: Artifact) -> str:
    """Whose subscription the shares of a run are about."""
    # Records without an agent: only the Claude reader has ever saved shares.
    return run.agent or "claude"


def base_move_text(task: Task) -> str | None:
    """Report the latest base advance and what the platform did."""
    if not task.base_moves:
        return None
    move = task.base_moves[-1]
    text = f"{move.base} moved from {move.old_base[:12]} to {move.new_base[:12]}"
    pull = move.pull if move.pull is not None else task.pull
    if pull is not None:
        text += f", PR #{pull}"
    if move.conflicts:
        paths = ", ".join(move.conflicts[:3])
        if len(move.conflicts) > 3:
            paths += ", …"
        count = len(move.conflicts)
        text += f". The platform sent the conflicts in {count} paths to the engineer"
        text += f" ({paths})."
        if move.resolution and move.resolution.reasons is not None:
            text += " The engineer kept the merged files as they are"
            if work_commit(task, task.head_sha) == move.commit:
                text += "."
            else:
                text += " in an earlier commit, and changed files later."
        elif move.resolution:
            commit = move.resolution.commit[:12]
            text += f" The engineer resolved the conflicts in commit {commit}."
    else:
        text += ". The platform carried the work forward."
    if len(task.base_moves) > 1:
        text += f" It moved {len(task.base_moves)} times during the task."
    return _one_line(text)


def _base_move(task: Task) -> str:
    text = base_move_text(task)
    return f" — {_plain(text)}" if text else ""


def _done(
    tasks: list[Task], start: datetime, end: datetime, most_work: str | None
) -> list[str]:
    merged = [t for t in tasks if is_merged(t) and start <= t.updated_at < end]
    # A note here says that something went another way, for example another commit.
    lines = [f"- {_name(task)}{_note(task)}{_base_move(task)}" for task in merged]
    section = ["## Done", "", *(lines or ["Nothing was merged this week."])]
    return [*section, "", most_work] if most_work else section


def _waiting(tasks: list[Task]) -> list[str]:
    actions: dict[State, str] = {
        "waits_merge": "Merge or close the PR",
        "needs_owner": "Decision needed",
    }
    waiting = [task for task in tasks if task.state in actions]
    if not waiting:
        return []
    lines = []
    for task in waiting:
        line = (
            f"- **{actions[task.state]}:** {_name(task)}{_note(task)}{_base_move(task)}"
        )
        if warning := task.merge_warning:
            line += f" — {_plain(warning)}"
        lines.append(line)
    return [f"## Waiting for the maintainer: {len(waiting)}", "", *lines]


def _in_work(
    tasks: list[Task], now: datetime, wait: tuple[int, str] | None
) -> list[str]:
    lines = []
    waiting, why = wait or (None, "")
    for task in tasks:
        # A new task that waits is listed here too, so that the maintainer sees why.
        if not (task.started or task.id == waiting):
            continue
        # task.attempt counts the failed attempts.
        line = f"- {_name(task)}: {STEPS[task.state]}, attempt {task.attempt + 1}"
        waits = f", {_plain(why)}" if task.id == waiting else ""
        if task.not_before and task.not_before > now:
            until = task.not_before.astimezone()
            # The reserve comes beside the end of the pause, before the long note.
            line += f", paused until {until:%d.%m.%Y %H:%M}{waits}"
            line += _note(task)
        else:
            line += waits
        lines.append(line + _base_move(task))
    if new := sum(task.fresh and task.id != waiting for task in tasks):
        lines.append(f"- New tasks in the queue: {new}")
    return ["## In progress", "", *lines] if lines else []


def _usage(runs: Sequence[Run], period: Period) -> list[str]:
    rows = stat_rows(runs, period)
    if not rows:
        return []
    artifacts = [run.artifact for row in rows for run in row.runs]
    lines = ["## Usage", "", *row_lines(rows), *_limit_maxima(artifacts)]
    return [*lines, "", *cautions(rows)]


def _limit_maxima(artifacts: list[Artifact]) -> list[str]:
    """One line for each agent with shares: each has its own subscription."""
    maxima: dict[str, dict[str, float]] = {}
    for artifact in artifacts:
        if artifact.usage is None:
            continue
        for window, share in artifact.usage.limits.items():
            limits = maxima.setdefault(agent_of_shares(artifact), {})
            limits[window] = max(share, limits.get(window, 0))
    lines = []
    for agent, limits in sorted(maxima.items()):
        shares = ", ".join(
            f"{WINDOWS.get(w, w)} {limits[w]:.0%}" for w in sorted(limits)
        )
        lines.append(
            f"- Subscription limits of {_plain(agent)}, weekly maximum: {shares}"
        )
    return lines


def _name(task: Task) -> str:
    pull = f", PR #{task.pull}" if task.pull is not None else ""
    sent_back = f", {SENT_BACK}" if task.owner_feedback is not None else ""
    return f"{_plain(task.title)} (task {task.id}{pull}{sent_back})"


def _note(task: Task) -> str:
    if not task.note:
        return ""
    note = _one_line(task.note)
    if len(note) > NOTE_LENGTH:
        note = note[:NOTE_LENGTH].rstrip() + "…"
    return f" — {_plain(note)}"


def _one_line(text: str) -> str:
    """Also drop control characters: a note can come from a sandbox."""
    line = " ".join(text.split())
    return "".join(char for char in line if char.isprintable())
