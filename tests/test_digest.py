"""The weekly digest, from a real store with a clock that the test moves."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from commiteam.orchestrator import __main__ as commands
from commiteam.orchestrator.digest import week_digest, write_due
from commiteam.orchestrator.stats import Period, row_lines, stat_rows
from commiteam.orchestrator.store import (
    BaseMove,
    OwnerFeedback,
    Resolution,
    SqliteStore,
    State,
    Store,
    Task,
)
from commiteam.runner.agents import read_claude_log, read_codex_log
from commiteam.runner.artifact import Artifact, Status, Usage
from commiteam.runner.config import load_config

ZONE = ZoneInfo("Europe/Berlin")
START = datetime(2026, 12, 14, tzinfo=ZONE)
END = datetime(2026, 12, 21, tzinfo=ZONE)
DAY = timedelta(days=1)
CONFIG = Path(__file__).parent / "fixtures/config/config.yaml"
WORKFLOW = load_config(CONFIG).workflow

FULL = """\
# Week 14.12.2026 – 20.12.2026

## Done

- Merged (task 1, PR #11)
- Changed (task 2) — Merged commit b, but checked a.

## Waiting for the maintainer: 2

- **Merge or close the PR:** Ready (task 3, PR #12)
- **Decision needed:** Disputed (task 4) — three failed attempts

## In progress

- Current (task 5): review, attempt 2, paused until 22.12.2026 15:00 — \
subscription limit
- New tasks in the queue: 1

## Usage

- **checker**, unknown: tasks 1; runs 1; failed 0; median time 9 s; total time 9 s; \
tokens: input 500, output 20; estimate unknown; memory peak: unknown; \
average CPUs: unknown; time with a wait for a CPU: unknown
- **worker**, unknown: tasks 1; runs 3; failed 2 (limit 1, timeout 1); \
median time 30 min 0 s; total time 1 h 30 min 0 s; \
tokens: input 1 200 000 (known for 2 of 3 runs), \
output 30 000 (known for 2 of 3 runs); estimate 1.75 USD (known for 2 of 3 runs); \
runs without usage data: 1; memory peak: unknown; average CPUs: unknown; \
time with a wait for a CPU: unknown
- Subscription limits of claude, weekly maximum: \
5-hour window 100%, other 10%, week 42%

Tasks differ in size, so a difference between two models is no proof.
The shares count the answers of the models, also discarded ones and ones that the \
platform refused. They do not show what the platform accepted.
A task counts for the engineer at its first review with a readable verdict. All runs \
with commits before it decide the row, also if their code was thrown away. "mixed" \
means more than one combination of agent, model and effort.
An approval in the first review does not prove good code, and defects found after the \
merge are not known here.
Only saved runs count, so the older history can be incomplete.
The memory, the CPUs and the wait are of the whole sandbox, with its start. \
"highest" is the highest value of one run. The peak of the memory can contain files \
that the system keeps only for speed.
The average CPUs are the CPU time divided by the time of the run, so short peaks are \
hidden, also in the highest value. The wait is the share of the time of the run in \
which at least one process waited for a CPU. A small wait is normal. A wait because \
the host itself is busy is not visible.
The limits of a role are not saved with a run. After a change of the limits, compare \
two periods.
The USD cost is an estimate at API prices. \
This money was not spent beyond the subscription.
"""


class Clock:
    def __init__(self) -> None:
        self.time = START + DAY

    def __call__(self) -> datetime:
        return self.time


pytestmark = pytest.mark.usefixtures("berlin_zone")


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> Store:
    return SqliteStore(tmp_path / "queue.db", clock)


@pytest.mark.parametrize("state", ["waits_merge", "merged", "needs_owner", "cancelled"])
def test_task_out_of_work_has_no_wait(store: Store, state: str) -> None:
    add(store, "Left", state=state)
    asked: list[Task] = []

    def wait_text(task: Task) -> str:
        asked.append(task)
        return "waits for the reserve"

    text = week_digest(store, START, END, wait_text)

    assert "waits for the reserve" not in text and not asked


def add(store: Store, title: str, **changes: object) -> None:
    task = store.get(store.add(title, "text"))
    assert store.update(
        task, add_feedback=None, cause=None, kind=None, result=False, **changes
    )


def add_run(
    store: Store,
    run_id: str,
    role: str = "worker",
    status: Status = "ok",
    usage: Usage | None = None,
    duration_s: float = 1800,
    started_at: datetime = START + DAY,
    agent: str | None = None,
    step: State | None = None,
    task: int = 1,
    summary: str = "",
    model: str | None = None,
    peak_memory_mb: int | None = None,
    cpu_time_us: int | None = None,
    cpu_wait_us: int | None = None,
) -> None:
    artifact = Artifact(
        task_id=run_id,
        role=role,
        base_ref="main",
        status=status,
        branch=None,
        commits=["c"] if step == "implement" else [],
        changed_paths=[],
        summary=summary,
        started_at=started_at,
        duration_s=duration_s,
        peak_memory_mb=peak_memory_mb,
        cpu_time_us=cpu_time_us,
        cpu_wait_us=cpu_wait_us,
        usage=usage,
        agent=agent or ("claude" if model else None),
        model=model,
        effort="high" if model else None,
    )
    if not store.tasks():
        add(store, "Cancelled", state="cancelled")
    if step:
        assert store.update(store.get(task), state=step)
    assert store.update_with_run(store.get(task), artifact)


def usage(
    cost: float | None, tokens_in: int, tokens_out: int, **limits: float
) -> Usage:
    return Usage(
        cost_usd=cost, input_tokens=tokens_in, output_tokens=tokens_out, limits=limits
    )


def test_week_with_all_sections(store: Store) -> None:
    add(store, "Merged", state="merged", pull=11)
    add(store, "Changed", state="merged", note="Merged commit b, but checked a.")
    add(store, "Ready", state="waits_merge", pull=12)
    add(store, "Disputed", state="needs_owner", note="three failed attempts")
    paused = datetime(2026, 12, 22, 14, 0, tzinfo=UTC)
    changes = {"attempt": 1, "note": "subscription limit", "not_before": paused}
    add(store, "Current", state="review", **changes)
    store.add("New", "text")
    add(store, "Cancelled", state="cancelled")
    first = usage(1.5, 1_000_000, 25_000, five_hour=0.6, seven_day=0.42)
    second = usage(0.25, 200_000, 5_000, five_hour=1.0, seven_day=0.4)
    add_run(store, "1", usage=first)
    add_run(store, "2", status="limit", usage=second)
    add_run(store, "3", status="timeout")
    add_run(store, "4", "checker", usage=usage(None, 500, 20, other=0.1), duration_s=9)
    add_run(store, "5", "old", started_at=START - DAY)
    assert week_digest(store, START, END) == FULL


def test_maximum_of_each_agent(store: Store, tmp_path: Path) -> None:
    runs = [
        # A record from before the agent was saved is of Claude.
        (None, usage(None, 1, 1, seven_day=0.6), START + DAY),
        ("claude", usage(None, 1, 1, seven_day=0.2, five_hour=0.3), START + DAY),
        ("codex", usage(None, 1, 1, five_hour=0.0, seven_day=0.19), START + DAY),
        ("codex", usage(None, 1, 1, seven_day=0.05), START + 2 * DAY),
        ("codex", usage(None, 1, 1, seven_day=0.9), START - DAY),
        ("shell", usage(None, 1, 1), START + DAY),
    ]
    for number, (agent, used, at) in enumerate(runs):
        add_run(store, str(number), usage=used, started_at=at, agent=agent)
    expected = (
        "- Subscription limits of claude, weekly maximum: "
        "5-hour window 30%, week 60%\n"
        "- Subscription limits of codex, weekly maximum: "
        "5-hour window 0%, week 19%\n"
    )

    text = week_digest(store, START, END)
    path = write_due(store, tmp_path, END + DAY)

    assert expected in text and text.count("Subscription limits") == 2
    assert "- **worker**, unknown: tasks 1; runs 4; failed 0;" in text
    assert "- **worker**, no model: tasks 1; runs 1; failed 0;" in text
    assert path is not None and expected in path.read_text()


def test_empty_week(store: Store) -> None:
    assert week_digest(store, START, END) == (
        "# Week 14.12.2026 – 20.12.2026\n\n## Done\n\nNothing was merged this week.\n"
    )


def test_send_back_marker_in_the_digest(store: Store) -> None:
    feedback = "Keep zero valid."
    add(store, "Revising", state="implement", pull=11, owner_feedback=feedback)
    add(store, "Revised", state="waits_merge", pull=12, owner_feedback=feedback)
    digest = week_digest(store, START, END)
    assert (
        "Revising (task 1, PR #11, sent back by the maintainer): implementation"
        in digest
    )
    assert (
        "Merge or close the PR:** Revised (task 2, PR #12, sent back by the maintainer)"
        in digest
    )
    assert feedback not in digest


def test_base_warning_in_the_digest(store: Store) -> None:
    add(
        store,
        "Waiting",
        state="waits_merge",
        note="Waiting for your decision.",
        base_warning="Warning: main moved.",
    )
    add(store, "Revising", state="implement", base_warning="Old revision warning.")
    add(store, "Merged", state="merged", base_warning="Old merge warning.")
    digest = week_digest(store, START, END)
    assert (
        "Waiting (task 1) — Waiting for your decision. — Warning: main moved." in digest
    )
    assert "Old revision warning." not in digest
    assert "Old merge warning." not in digest


def test_base_moves_in_the_digest(store: Store) -> None:
    move = BaseMove(
        base="main",
        old_base="a" * 40,
        new_base="b" * 40,
        old_head="c" * 40,
        commit="d" * 40,
        conflicts=(),
        pull=None,
    )
    conflict = move.model_copy(
        update={
            "old_base": move.new_base,
            "new_base": "e" * 40,
            "pull": 7,
            "conflicts": ("a.py", "b.py", "c.py", "d.py"),
        }
    )
    add(store, "Checking", state="check", base_moves=(move,))
    add(store, "Finished", state="merged", base_moves=(move, conflict), pull=7)
    text = week_digest(store, START, END)
    assert "main moved from aaaaaaaaaaaa to bbbbbbbbbbbb. The platform carried" in text
    done = next(line for line in text.splitlines() if line.startswith("- Finished"))
    assert "main moved from bbbbbbbbbbbb to eeeeeeeeeeee, PR #7" in done
    assert "conflicts in 4 paths to the engineer (a.py, b.py, c.py, …)" in done
    assert "It moved 2 times during the task." in done


@pytest.mark.parametrize(
    ("reasons", "head", "expected"),
    [
        (("Moved.",), "d", "The engineer kept the merged files as they are."),
        (
            ("Moved.",),
            "e",
            "The engineer kept the merged files as they are in an earlier commit, "
            "and changed files later.",
        ),
        (None, "f", "The engineer resolved the conflicts in commit ffffffffffff."),
    ],
)
def test_resolution_in_the_digest(
    store: Store, reasons: tuple[str, ...] | None, head: str, expected: str
) -> None:
    move = BaseMove(
        base="main",
        old_base="a" * 40,
        new_base="b" * 40,
        old_head="c" * 40,
        commit="d" * 40,
        conflicts=("a.py",),
        pull=None,
        resolution=Resolution(run_id="run-1", commit="f" * 40, reasons=reasons),
    )
    add(store, "Checking", state="check", base_moves=(move,), head_sha=head * 40)
    assert f"to the engineer (a.py). {expected}" in week_digest(store, START, END)


def test_feedback_history_has_no_marker_in_the_digest(store: Store) -> None:
    id = store.add("Restarted", "Text")
    feedback = "Keep zero valid."
    assert store.update(
        store.get(id),
        add_feedback=OwnerFeedback(text=feedback, pull=11),
        state="implement",
    )
    digest = week_digest(store, START, END)
    assert "Restarted (task 1): implementation" in digest
    assert "sent back by the maintainer" not in digest
    assert feedback not in digest


def test_no_cost_means_no_words_about_money(store: Store) -> None:
    add_run(store, "1", usage=usage(None, 500, 20))
    assert "USD" not in week_digest(store, START, END)


def test_run_of_a_restarted_check_still_counts(store: Store) -> None:
    """The restart drops the proof of the check, but its tokens stay used."""
    work = {"branch": "agent/run-1", "head_sha": "a" * 40, "base_sha": "b" * 40}
    add(store, "Checked", state="check", spec="Spec.", design="Design.", **work)
    add_run(store, "1", role="check", usage=usage(1.25, 1500, 20))
    runs = store.runs(START, END, current_only=True)
    assert [(run.step, run.artifact.task_id) for run in runs] == [("check", "1")]
    assert store.update(
        store.get(1), cause=None, kind=None, state="needs_owner", resume="publish"
    )
    commands._retry(CONFIG, store, WORKFLOW, 1, "check")
    assert store.get(1).state == "check"
    assert store.runs(START, END, current_only=True) == []
    assert store.runs(START, END) == runs
    line = (
        "- **check**, no model: tasks 1; runs 1; failed 0; median time 30 min 0 s; "
        "total time 30 min 0 s; tokens: input 1 500, output 20; estimate 1.25 USD; "
        "memory peak: unknown; average CPUs: unknown; "
        "time with a wait for a CPU: unknown\n"
    )
    assert line in week_digest(store, START, END)


def test_merged_tasks_of_other_weeks_are_left_out(store: Store, clock: Clock) -> None:
    moments = {
        "before": START - timedelta(seconds=1),
        "first": START,
        "last": END - timedelta(seconds=1),
        "after": END,
    }
    for title, clock.time in moments.items():
        add(store, title, state="merged")
    lines = week_digest(store, START, END).splitlines()
    assert [line for line in lines if line.startswith("- ")] == [
        "- first (task 2)",
        "- last (task 3)",
    ]


def test_finished_pause_is_not_shown(store: Store, clock: Clock) -> None:
    changes = {"attempt": 1, "not_before": START + 2 * DAY, "note": "limit"}
    add(store, "a", state="implement", **changes)
    clock.time = START + 3 * DAY
    digest = week_digest(store, START, END)
    assert "- a (task 1): implementation, attempt 2\n" in digest


@pytest.mark.parametrize(
    ("state", "name"),
    [("design", "design"), ("implement", "implementation"), ("check", "check")],
)
def test_first_attempt_is_shown(store: Store, state: str, name: str) -> None:
    add(store, "a", state=state)
    digest = week_digest(store, START, END)
    assert f"- a (task 1): {name}, attempt 1\n" in digest


def test_paused_analysis_is_in_work(store: Store) -> None:
    add(store, "a", not_before=START + 2 * DAY, note="limit")
    digest = week_digest(store, START, END)
    assert "- a (task 1): analysis, attempt 1, paused until" in digest
    assert "New tasks" not in digest


def test_odd_text_stays_on_one_line_and_is_not_markdown(store: Store) -> None:
    note = "line\n\n# Head\r\n- [x](http://a) <b>\u2028\x1b[31m`red`" + "*" * 1000
    add(store, "a_b*c*", state="needs_owner", note=note)
    [line] = [
        line
        for line in week_digest(store, START, END).splitlines()
        if "Decision needed" in line
    ]
    head, text = line.split(" — ")
    assert head == r"- **Decision needed:** a\_b\*c\* (task 1)"
    shown = r"line # Head - \[x\](http://a) \<b\> \[31m\`red\`"
    assert text.startswith(shown + r"\*")
    assert len(text.replace("\\", "")) == 301
    assert text.endswith("*…")


def test_digest_is_written_once(store: Store, tmp_path: Path) -> None:
    store.add("a", "a")
    folder = tmp_path / "state/digests"
    assert write_due(store, folder, END - timedelta(seconds=1)) is None
    path = write_due(store, folder, END)
    assert path == folder / "2026-W51.md"
    assert path.read_text() == week_digest(store, START, END)
    path.write_text("edited by the maintainer")
    assert write_due(store, folder, END + 6 * DAY) is None
    assert path.read_text() == "edited by the maintainer"
    assert list(folder.iterdir()) == [path]


def test_crash_leaves_no_digest(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(_: int) -> None:
        raise OSError("disk is full")

    store.add("a", "a")
    with monkeypatch.context() as patch:
        patch.setattr("os.fsync", crash)
        with pytest.raises(OSError):
            write_due(store, tmp_path, END)
    assert not list(tmp_path.glob("*.md"))
    assert write_due(store, tmp_path, END) is not None


def test_no_digest_before_the_first_task(
    store: Store, clock: Clock, tmp_path: Path
) -> None:
    clock.time = END
    store.add("a", "a")
    assert write_due(store, tmp_path, END + DAY) is None
    assert write_due(store, tmp_path, END + 7 * DAY) == tmp_path / "2026-W52.md"


@pytest.mark.parametrize(
    ("now", "name", "days"),
    [
        (datetime(2027, 1, 4, tzinfo=ZONE), "2026-W53", "28.12.2026 – 03.01.2027"),
        (datetime(2027, 1, 11, tzinfo=ZONE), "2027-W01", "04.01.2027 – 10.01.2027"),
    ],
)
def test_iso_year(
    store: Store, tmp_path: Path, now: datetime, name: str, days: str
) -> None:
    store.add("a", "a")
    path = write_due(store, tmp_path, now)
    assert path == tmp_path / f"{name}.md"
    assert path.read_text().startswith(f"# Week {days}\n")


def test_week_with_a_change_of_the_clock(
    store: Store, clock: Clock, tmp_path: Path
) -> None:
    """Berlin goes from +1 to +2 on 2027-03-28, so this week has 167 hours."""
    for title, clock.time in {
        "sunday before": datetime(2027, 3, 21, 22, 59, tzinfo=UTC),
        "monday": datetime(2027, 3, 21, 23, 0, tzinfo=UTC),
        "sunday": datetime(2027, 3, 28, 21, 59, tzinfo=UTC),
        "next monday": datetime(2027, 3, 28, 22, 0, tzinfo=UTC),
    }.items():
        add(store, title, state="merged")
    path = write_due(store, tmp_path, datetime(2027, 3, 31, 12, tzinfo=ZONE))
    assert path is not None
    text = path.read_text()
    assert "- monday " in text and "- sunday " in text
    assert "sunday before" not in text and "next monday" not in text


def merged_at(store: Store, clock: Clock, title: str, moment: datetime) -> None:
    clock.time = moment
    add(store, title, state="merged")


@pytest.mark.parametrize(
    ("sunday", "monday"),
    [
        # Berlin goes from +1 to +2 on 2027-03-28 and back on 2027-10-31.
        (
            datetime(2027, 3, 21, 22, 59, tzinfo=UTC),
            datetime(2027, 3, 21, 23, tzinfo=UTC),
        ),
        (
            datetime(2027, 3, 28, 21, 59, tzinfo=UTC),
            datetime(2027, 3, 28, 22, tzinfo=UTC),
        ),
        (
            datetime(2027, 10, 31, 22, 59, tzinfo=UTC),
            datetime(2027, 10, 31, 23, tzinfo=UTC),
        ),
        (
            datetime(2027, 11, 7, 22, 59, tzinfo=UTC),
            datetime(2027, 11, 7, 23, tzinfo=UTC),
        ),
    ],
    ids=["before-spring", "spring", "autumn", "after-autumn"],
)
def test_week_ends_at_local_midnight(
    store: Store, clock: Clock, tmp_path: Path, sunday: datetime, monday: datetime
) -> None:
    """The loop gives the time in UTC, in a week with another offset."""
    merged_at(store, clock, "sunday", sunday)
    merged_at(store, clock, "monday", monday)
    before = write_due(store, tmp_path, monday + 2 * DAY)
    after = write_due(store, tmp_path, monday + 9 * DAY)
    assert before is not None and after is not None
    assert "- sunday " in before.read_text() and "- monday " not in before.read_text()
    assert "- monday " in after.read_text() and "- sunday " not in after.read_text()


def test_each_merge_is_in_one_week(store: Store, clock: Clock, tmp_path: Path) -> None:
    moments = [
        datetime(2027, 3, 1, tzinfo=UTC) + timedelta(hours=hours)
        for hours in range(0, 24 * 7 * 40, 7)
    ]
    for number, moment in enumerate(moments):
        merged_at(store, clock, f"m{number}", moment)
    text = ""
    for week in range(42):
        path = write_due(store, tmp_path, moments[0] + timedelta(weeks=week))
        text += path.read_text() if path else ""
    for number in range(len(moments)):
        assert text.count(f"- m{number} (") == 1


def test_digest_command_takes_the_local_week(
    store: Store, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sunday 23:30 in Berlin, the week after the change of the clock."""
    merged_at(store, clock, "monday", datetime(2027, 3, 28, 22, 30, tzinfo=UTC))
    merged_at(store, clock, "sunday", datetime(2027, 3, 21, 22, 30, tzinfo=UTC))
    clock.time = datetime(2027, 4, 4, 21, 30, tzinfo=UTC)
    commands._digest(store)
    text = capsys.readouterr().out
    assert text.startswith("# Week 29.03.2027 – 04.04.2027\n")
    assert "- monday " in text and "- sunday " not in text


def test_usage_from_the_logs(store: Store) -> None:
    """A run with a usage object can still have no numbers. Zero is a number."""
    login = '{"type": "error", "message": "Not logged in"}'
    measured = (
        '{"type": "turn.completed", "usage": {"input_tokens": 0, "output_tokens": 0}}'
    )
    limit = json.dumps(
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "rejected",
                "unifiedWindows": {"seven_day": {"utilization": 1}},
            },
        }
    )
    claude = read_claude_log(limit)
    for number, outcome in enumerate(
        [read_codex_log(login, START), read_codex_log(measured, START), claude]
    ):
        assert outcome.usage is not None
        add_run(store, str(number), usage=outcome.usage)
    line = next(
        line for line in week_digest(store, START, END).splitlines() if "worker" in line
    )
    assert (
        "tokens: input 0 (known for 1 of 3 runs), output 0 (known for 1 of 3 runs);"
        in line
    )
    assert "runs without usage data: 2;" in line
    assert line.endswith(
        "memory peak: unknown; average CPUs: unknown; "
        "time with a wait for a CPU: unknown"
    )


def test_memory_and_cpu_in_the_digest(store: Store) -> None:
    second = 1_000_000
    for number, (duration_s, peak, cpu, wait) in enumerate(
        [
            (10, 600, 3 * second, 0),
            (20, 800, 40 * second, 4 * second),
            (40, 1000, 40 * second, None),
            (10, None, None, second),
        ]
    ):
        add_run(
            store,
            str(number),
            duration_s=duration_s,
            peak_memory_mb=peak,
            cpu_time_us=cpu,
            cpu_wait_us=wait,
        )

    assert (
        "memory peak: median 800 MB, highest 1 000 MB (known for 3 of 4 runs); "
        "average CPUs: median 1.00, highest 2.00 (known for 3 of 4 runs); "
        "time with a wait for a CPU: median 10.0%, highest 20.0% "
        "(known for 3 of 4 runs)\n"
    ) in week_digest(store, START, END)


def test_rows_of_the_statistics(store: Store, tmp_path: Path) -> None:
    """The code of task 1 is from the week before, and task 2 has two authors."""
    approve = json.dumps({"verdict": "approve", "findings": [], "summary": "Good."})
    before = START - DAY
    old = usage(None, 1, 1, five_hour=0.9)
    add_run(store, "1", "engineer", usage=old, started_at=before, step="implement")
    add_run(store, "2", "reviewer", step="review", summary=approve)
    add(store, "Two authors", state="review")
    for id, model in (("3", "opus"), ("4", "sonnet")):
        add_run(store, id, "engineer", step="implement", task=2, model=model)
    new = usage(None, 1, 1, five_hour=0.2)
    add_run(store, "5", "reviewer", step="review", task=2, summary=approve, usage=new)
    rows = row_lines(stat_rows(store.all_runs(), Period(START, END)))

    path = write_due(store, tmp_path, END)

    assert path is not None
    assert [row.split(":")[0] for row in rows] == [
        "- **engineer**, claude, opus, high",
        "- **engineer**, claude, sonnet, high",
        "- **engineer**, mixed",
        "- **engineer**, unknown",
        "- **reviewer**, unknown",
    ]
    assert "approved by the first review: 1 of 1 tasks (100%)" in rows[3]
    for text in (week_digest(store, START, END), path.read_text()):
        assert "\n".join(["## Usage", "", *rows]) in text
        assert "weekly maximum: 5-hour window 20%\n" in text


def test_wait_for_the_subscription(store: Store) -> None:
    add(store, "Held")
    add(store, "Behind")
    text = week_digest(store, START, END, lambda _: "no new run starts before <noon>")
    assert (
        "## In progress\n\n- Held (task 1): analysis, attempt 1, "
        "no new run starts before \\<noon\\>\n- New tasks in the queue: 1\n"
    ) in text


def test_wait_stands_beside_the_end_of_a_pause(store: Store) -> None:
    paused = datetime(2026, 12, 22, 14, 0, tzinfo=UTC)
    add(store, "Held", state="review", note="subscription limit", not_before=paused)
    text = week_digest(store, START, END, lambda _: "later")
    assert "paused until 22.12.2026 15:00, later — subscription limit" in text


def test_digest_shows_the_task_as_the_loop_takes_it(store: Store) -> None:
    add(store, "Paused", state="review", not_before=START + timedelta(days=9))

    def present(task: Task) -> Task:
        return task.model_copy(update={"not_before": None})

    assert "paused until" in week_digest(store, START, END)
    assert "paused until" not in week_digest(store, START, END, present=present)


def work_on(store: Store, clock: Clock, id: int, state: State, hours: int) -> None:
    """One step of the task that takes these hours and moves it to the state."""
    assert store.start(store.get(id))
    clock.time += timedelta(hours=hours)
    assert store.update(store.get(id), cause="done", result=True, state=state)


def test_digest_names_the_step_with_the_most_work(
    store: Store, clock: Clock, tmp_path: Path
) -> None:
    """All the work was in the week before the merge."""
    clock.time = START - 3 * DAY
    id = store.add("Earlier", "text")
    work_on(store, clock, id, "implement", 2)
    work_on(store, clock, id, "publish", 3)
    work_on(store, clock, id, "waits_merge", 1)
    clock.time = START + DAY
    assert store.update(store.get(id), cause="merged", state="merged")
    line = (
        "Most work time in the merged tasks: implementation, 3 h 0 min 0 s in total "
        "(tasks counted: 1)."
    )

    text = week_digest(store, START, END)
    path = write_due(store, tmp_path, END)

    assert f"- Earlier (task 1)\n\n{line}\n" in text
    assert text.count("Most work time") == 1
    assert path is not None and path.read_text() == text
    assert "Most work time" not in week_digest(store, START - 7 * DAY, START)


def test_merge_without_a_timeline_has_no_line_about_work(store: Store) -> None:
    add(store, "Old", state="merged")

    text = week_digest(store, START, END)

    assert "- Old (task 1)" in text and "Most work time" not in text
