"""The statistics of the saved runs, from plain run records."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from commiteam.orchestrator.stats import (
    PRICE_CAUTION,
    Period,
    chosen_period,
    row_lines,
    stat_rows,
    stats_text,
)
from commiteam.orchestrator.store import Run, SqliteStore
from commiteam.runner.artifact import Artifact, Status, Usage

START = datetime(2026, 12, 14, 12, tzinfo=UTC)
WEEK = timedelta(days=7)
MICROSECOND = timedelta(microseconds=1)
APPROVE = json.dumps({"verdict": "approve", "findings": [], "summary": "Good."})
CHANGES = json.dumps(
    {
        "verdict": "request_changes",
        "findings": [{"file": "a.py", "problem": "Zero fails."}],
        "summary": "Not yet.",
    }
)


def artifact(
    *,
    role: str = "engineer",
    status: Status = "ok",
    summary: str = "",
    commits: tuple[str, ...] = (),
    agent: str | None = "claude",
    model: str | None = "opus",
    effort: str | None = "high",
    started_at: datetime = START,
    duration_s: float = 10,
    usage: Usage | None = None,
    peak_memory_mb: int | None = None,
    cpu_time_us: int | None = None,
    cpu_wait_us: int | None = None,
) -> Artifact:
    return Artifact(
        task_id="run",
        role=role,
        base_ref="main",
        status=status,
        branch=None,
        commits=list(commits),
        changed_paths=["a.py"] if commits else [],
        summary=summary,
        started_at=started_at,
        duration_s=duration_s,
        peak_memory_mb=peak_memory_mb,
        cpu_time_us=cpu_time_us,
        cpu_wait_us=cpu_wait_us,
        usage=usage,
        agent=agent,
        model=model,
        effort=effort,
    )


def code(
    task: int = 1,
    model: str | None = "opus",
    *,
    commits: tuple[str, ...] = ("c",),
    role: str = "engineer",
    status: Status = "ok",
    effort: str | None = "high",
    agent: str | None = "claude",
    started_at: datetime = START,
    duration_s: float = 10,
    usage: Usage | None = None,
) -> Run:
    made = artifact(
        role=role,
        status=status,
        commits=commits,
        agent=agent,
        model=model,
        effort=effort,
        started_at=started_at,
        duration_s=duration_s,
        usage=usage,
    )
    return Run(task_id=task, step="implement", artifact=made)


def review(
    task: int = 1,
    summary: str = APPROVE,
    *,
    status: Status = "ok",
    model: str = "sol",
    started_at: datetime = START,
) -> Run:
    made = artifact(
        role="reviewer",
        status=status,
        summary=summary,
        agent="codex",
        model=model,
        started_at=started_at,
    )
    return Run(task_id=task, step="review", artifact=made)


def usage(cost: float | None, tokens_in: int | None, tokens_out: int | None) -> Usage:
    return Usage(
        cost_usd=cost, input_tokens=tokens_in, output_tokens=tokens_out, limits={}
    )


def lines(*runs: Run, period: Period | None = None) -> dict[str, str]:
    """The text of each row, by its role and identity."""
    split = [line.split(": ", 1) for line in row_lines(stat_rows(runs, period))]
    return {head.removeprefix("- "): figures for head, figures in split}


def shares(*runs: Run, period: Period | None = None) -> dict[str, str]:
    """The last figure of each row that has a share."""
    return {
        head: figures[figures.index(title) :]
        for head, figures in lines(*runs, period=period).items()
        for title in ("approved by", "asked for")
        if title in figures
    }


def measured(
    seconds: float = 10,
    peak: int | None = None,
    cpu: float | None = None,
    wait: float | None = None,
    **changes: object,
) -> Run:
    """A run of the engineer with its memory in MB and its CPU numbers in seconds."""
    run = code(duration_s=seconds)
    numbers = {
        "peak_memory_mb": peak,
        "cpu_time_us": None if cpu is None else round(cpu * 1_000_000),
        "cpu_wait_us": None if wait is None else round(wait * 1_000_000),
    }
    made = run.artifact.model_copy(update=numbers | changes)
    return Run(task_id=run.task_id, step=run.step, artifact=made)


def resources(*runs: Run) -> str:
    """The figures about memory and CPU of the only row."""
    (row,) = lines(*runs).values()
    start = row.index("memory peak: ")
    return row[start:].split("; approved by")[0].split("; asked for")[0]


UNKNOWN = (
    "memory peak: unknown; average CPUs: unknown; time with a wait for a CPU: unknown"
)
ENGINEER = "**engineer**, claude, opus, high"
OTHER = "**engineer**, claude, sonnet, high"
REVIEWER = "**reviewer**, codex, sol, high"


def test_whole_rows_of_two_models() -> None:
    first = [
        code(1, duration_s=10, usage=usage(0.10, 100, 10)),
        code(1, status="limit", duration_s=30, usage=usage(0.20, 200, 20)),
        code(2, status="timeout", duration_s=80, usage=usage(0.30, 300, 30)),
    ]
    second = [code(3, "sonnet", duration_s=10), code(3, "sonnet", duration_s=20)]

    assert row_lines(stat_rows([*first, *second], None)) == [
        "- **engineer**, claude, opus, high: tasks 2; runs 3; "
        "failed 2 (limit 1, timeout 1); median time 30 s; total time 2 min 0 s; "
        "tokens: input 600, output 60; estimate 0.60 USD; "
        f"{UNKNOWN}; "
        "approved by the first review: unknown (0 tasks)",
        "- **engineer**, claude, sonnet, high: tasks 1; runs 2; failed 0; "
        "median time 15 s; total time 30 s; tokens: input unknown, output unknown; "
        "estimate unknown; runs without usage data: 2; "
        f"{UNKNOWN}; "
        "approved by the first review: unknown (0 tasks)",
    ]


@pytest.mark.parametrize(
    "other", [code(agent="codex"), code(effort="low"), code(role="worker")]
)
def test_each_identity_has_a_row(other: Run) -> None:
    assert len(stat_rows([code(), other], None)) == 2


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [
        (9.5, "9.5 s"),
        (59.96, "1 min 0 s"),
        (125, "2 min 5 s"),
        (5400, "1 h 30 min 0 s"),
    ],
)
def test_time(seconds: float, shown: str) -> None:
    assert f"median time {shown};" in lines(code(duration_s=seconds))[ENGINEER]


@pytest.mark.parametrize(
    ("answer", "approved", "asked"),
    [
        (APPROVE, "1 of 1 tasks (100%)", "0 of 1 reviews (0%), from 1 tasks"),
        (
            f"```json\n{CHANGES}\n```",
            "0 of 1 tasks (0%)",
            "1 of 1 reviews (100%), from 1 tasks",
        ),
    ],
)
def test_readable_verdict(answer: str, approved: str, asked: str) -> None:
    assert shares(code(), review(summary=answer)) == {
        ENGINEER: f"approved by the first review: {approved}",
        REVIEWER: f"asked for changes: {asked}",
    }


@pytest.mark.parametrize(
    "unread",
    [review(summary=f"I say {CHANGES}"), review(summary=CHANGES, status="failed")],
)
def test_review_without_a_verdict_is_only_a_run(unread: Run) -> None:
    assert shares(code(), unread) == {
        ENGINEER: "approved by the first review: unknown (0 tasks)",
        REVIEWER: "asked for changes: unknown (0 reviews, 0 tasks)",
    }
    assert "runs 1;" in lines(code(), unread)[REVIEWER]
    # It does not take the place of the first verdict.
    assert shares(code(), unread, review())[ENGINEER].endswith("1 of 1 tasks (100%)")


def test_discarded_reviews_count(tmp_path: Path) -> None:
    """A restart discards the first review, and the platform refuses the third."""
    store = SqliteStore(tmp_path / "queue.db", lambda: START)

    def save(task: int, run: Run, id: str, *, discard_run: bool = False) -> None:
        made = run.artifact.model_copy(update={"task_id": id})
        assert store.update_with_run(store.get(task), made, discard_run=discard_run)

    for task in (1, 2):
        store.add(f"Task {task}", "text")
        assert store.update(store.get(task), state="implement")
        save(task, code(task), f"code-{task}")
        assert store.update(store.get(task), state="review")
    save(1, review(1, CHANGES), "first")
    assert store.send_back(store.get(1), None, discard_steps=("review",))
    save(1, review(1), "second")
    save(2, review(2), "refused", discard_run=True)
    assert len(store.runs(START, START + WEEK, current_only=True)) == 3

    found = shares(*store.all_runs())

    assert found[REVIEWER] == "asked for changes: 1 of 3 reviews (33%), from 2 tasks"
    assert found[ENGINEER] == "approved by the first review: 1 of 2 tasks (50%)"


@pytest.mark.parametrize(
    "second", [code(model="sonnet"), code(effort="low")], ids=["model", "effort"]
)
def test_task_of_two_combinations_is_mixed(second: Run) -> None:
    rows = lines(code(), second, review())

    assert rows["**engineer**, mixed"] == (
        "tasks 0; runs 0; failed 0; no measured time, tokens or price; "
        f"{UNKNOWN}; "
        "approved by the first review: 1 of 1 tasks (100%)"
    )
    others = [figures for head, figures in rows.items() if "claude" in head]
    assert len(others) == 2
    assert all("runs 1;" in row and "unknown (0 tasks)" in row for row in others)


def test_only_earlier_runs_with_commits_decide_the_row() -> None:
    rows = shares(
        code(),
        code(status="rejected"),
        code(model="haiku", commits=()),
        review(),
        code(model="fable"),
        review(summary=CHANGES),
    )

    assert rows[ENGINEER] == "approved by the first review: 1 of 1 tasks (100%)"
    for model in ("haiku", "fable"):
        row = rows[f"**engineer**, claude, {model}, high"]
        assert row == "approved by the first review: unknown (0 tasks)"


KEEP = json.dumps(
    {"decision": "keep_merge_result", "reasons": [{"conflict": 1, "reason": "Right."}]}
)


@pytest.mark.parametrize("message", [KEEP, "Nothing to change."], ids=["keep", "other"])
def test_empty_commit_counts(message: str) -> None:
    """As the runner saves it: a failed run with a commit that changes no path."""
    made = artifact(
        model="sonnet",
        status="failed",
        summary=f"The commits change nothing.\n{message}",
        commits=("empty",),
    ).model_copy(update={"changed_paths": []})

    rows = shares(code(), Run(task_id=1, step="implement", artifact=made), review())

    assert rows["**engineer**, mixed"].endswith("1 of 1 tasks (100%)")


@pytest.mark.parametrize("shift", [-timedelta(days=1), timedelta(0)])
def test_week_of_the_first_verdict(shift: timedelta) -> None:
    """Save order decides what was first, also if the clock went back."""
    week = Period(START, START + WEEK)
    runs = [
        code(started_at=START - WEEK),
        review(started_at=START + timedelta(days=2)),
        review(summary=CHANGES, started_at=START + timedelta(days=2) + shift),
        review(summary=CHANGES, started_at=START + WEEK),
    ]

    this = lines(*runs, period=week)
    later = shares(*runs, period=Period(week.end, week.end + WEEK))

    assert this[ENGINEER].startswith("tasks 0; runs 0;")
    assert this[ENGINEER].endswith("1 of 1 tasks (100%)")
    assert "1 of 2 reviews (50%), from 1 tasks" in this[REVIEWER]
    assert later == {REVIEWER: "asked for changes: 1 of 1 reviews (100%), from 1 tasks"}


@pytest.mark.parametrize(
    ("earlier", "row"),
    [
        ([], "**engineer**, unknown"),
        ([code(model=None, role="worker")], "**worker**, unknown"),
        ([code(effort=None)], "**engineer**, unknown"),
        ([code(), code(agent=None)], "**engineer**, unknown"),
        ([code(), code(model="sonnet"), code(agent=None)], "**engineer**, mixed"),
        # A renamed role: the last name before the verdict.
        ([code(), code(role="writer")], "**writer**, claude, opus, high"),
    ],
)
def test_who_wrote_the_code(earlier: list[Run], row: str) -> None:
    found = [
        head
        for head, share in shares(*earlier, review()).items()
        if share.endswith("1 of 1 tasks (100%)")
    ]
    assert found == [row]


def test_check_has_no_model() -> None:
    old = artifact(role="check", agent=None, model=None, effort=None)

    assert list(lines(Run(task_id=1, step="check", artifact=old))) == [
        "**check**, no model"
    ]


def test_partial_and_zero_usage() -> None:
    row = lines(
        code(usage=usage(None, 1_000_000, 0)),
        code(usage=usage(None, 200_000, 0)),
        code(usage=usage(None, None, 0)),
    )[ENGINEER]

    assert (
        "tokens: input 1 200 000 (known for 2 of 3 runs), output 0; "
        "estimate unknown; runs without usage data: 1;"
    ) in row


def test_run_without_one_of_the_token_counts_has_no_usage_data() -> None:
    row = lines(
        code(usage=usage(None, 100, None)),
        code(usage=usage(None, None, 10)),
        code(usage=usage(None, 200, 20)),
    )[ENGINEER]

    assert "runs without usage data: 2;" in row


@pytest.mark.parametrize(
    ("costs", "shown"),
    [
        ((0.0, 0.0), "0.00 USD"),
        ((0.001, 0.001), "less than 0.01 USD"),
        ((0.5, None), "0.50 USD (known for 1 of 2 runs)"),
    ],
)
def test_price(costs: tuple[float | None, ...], shown: str) -> None:
    runs = [code(usage=usage(cost, 1, 1)) for cost in costs]

    assert f"estimate {shown};" in lines(*runs)[ENGINEER]
    assert PRICE_CAUTION in stats_text(runs, None)


def test_no_price_means_no_words_about_money() -> None:
    assert "USD" not in stats_text([code(usage=usage(None, 1, 1))], None)


def test_names_are_plain_text() -> None:
    assert list(lines(code(model="a_b\n[x]"))) == [
        r"**engineer**, claude, a\_b \[x\], high"
    ]


def test_text_of_all_saved_runs() -> None:
    months = [code(started_at=START - timedelta(days=days)) for days in (0, 60, 400)]

    text = stats_text(months, None)

    assert text.startswith("# Statistics\n\nAll saved runs.\n\n- **engineer**")
    assert "tasks 1; runs 3;" in text
    assert "Tasks differ in size, so a difference between two models is no proof." in (
        text
    )
    assert "also discarded ones and ones that the platform refused" in text
    assert "does not prove good code" in text


@pytest.mark.usefixtures("berlin_zone")
def test_period_of_local_dates() -> None:
    """Berlin goes from +2 to +1 between the two borders."""
    period = chosen_period(date(2026, 10, 1), date(2026, 12, 1))
    assert period == Period(
        datetime(2026, 9, 30, 22, tzinfo=UTC), datetime(2026, 11, 30, 23, tzinfo=UTC)
    )
    runs = [
        code(1, started_at=period.start - MICROSECOND),
        code(2, started_at=period.start),
        code(3, started_at=period.end - MICROSECOND, duration_s=7200),
        code(4, started_at=period.end),
    ]

    text = stats_text(runs, period)

    assert (
        "\n\nRuns that started from 2026-10-01 up to, but not including, "
        "2026-12-01 (local midnight).\n\n"
    ) in text
    assert "tasks 2; runs 2;" in text


@pytest.mark.parametrize(
    ("first", "until"),
    [
        (date(2026, 10, 1), None),
        (None, date(2026, 10, 1)),
        (date(2026, 10, 1), date(2026, 10, 1)),
        (date(2026, 10, 2), date(2026, 10, 1)),
        (date(1, 1, 1), date(2026, 10, 1)),
    ],
)
@pytest.mark.usefixtures("berlin_zone")
def test_refused_period(first: date | None, until: date | None) -> None:
    with pytest.raises(ValueError, match="--from before --until"):
        chosen_period(first, until)


def test_memory_and_cpu_of_runs_with_missing_numbers() -> None:
    runs = [
        measured(10, 600, cpu=3, wait=0),
        measured(20, 800, cpu=40, wait=4),
        measured(40, 1000, cpu=40),
        measured(10, wait=1),
    ]

    assert resources(*runs) == (
        "memory peak: median 800 MB, highest 1 000 MB (known for 3 of 4 runs); "
        "average CPUs: median 1.00, highest 2.00 (known for 3 of 4 runs); "
        "time with a wait for a CPU: median 10.0%, highest 20.0% "
        "(known for 3 of 4 runs)"
    )


def test_each_run_has_its_own_ratio_and_zero_is_a_value() -> None:
    """The ratio of the sums would be 0.10 CPUs."""
    runs = [measured(10, 600, cpu=3, wait=0), measured(30, 700, cpu=1, wait=0)]

    assert resources(*runs) == (
        "memory peak: median 650 MB, highest 700 MB (known for 2 of 2 runs); "
        "average CPUs: median 0.17, highest 0.30 (known for 2 of 2 runs); "
        "time with a wait for a CPU: median 0.0%, highest 0.0% "
        "(known for 2 of 2 runs)"
    )


def test_old_runs_have_only_their_memory() -> None:
    assert resources(measured(peak=600), measured(peak=900)) == (
        "memory peak: median 750 MB, highest 900 MB (known for 2 of 2 runs); "
        "average CPUs: unknown; time with a wait for a CPU: unknown"
    )


def test_run_of_zero_seconds_has_only_its_memory() -> None:
    assert resources(measured(0, 600, cpu=1, wait=1)) == (
        "memory peak: median 600 MB, highest 600 MB (known for 1 of 1 runs); "
        "average CPUs: unknown; time with a wait for a CPU: unknown"
    )


@pytest.mark.parametrize(
    ("cpu", "wait", "shown"),
    [
        (0.099, 0.0099, ("less than 0.01", "less than 0.1%")),
        (0.1, 0.01, ("0.01", "0.1%")),
    ],
)
def test_small_value_is_not_shown_as_zero(
    cpu: float, wait: float, shown: tuple[str, str]
) -> None:
    row = resources(measured(10, cpu=cpu, wait=wait))

    assert f"average CPUs: median {shown[0]}, highest {shown[0]} (" in row
    assert f"wait for a CPU: median {shown[1]}, highest {shown[1]} (" in row


def test_check_has_the_numbers_of_its_runs() -> None:
    made = measured(peak=600, cpu=5, wait=1, agent=None, model=None, effort=None)

    row = lines(Run(task_id=1, step="check", artifact=made.artifact))

    assert (
        "memory peak: median 600 MB, highest 600 MB (known for 1 of 1 runs); "
        "average CPUs: median 0.50, highest 0.50 (known for 1 of 1 runs); "
        "time with a wait for a CPU: median 10.0%, highest 10.0% "
        "(known for 1 of 1 runs)"
    ) in row["**engineer**, no model"]


def test_memory_and_cpu_of_a_period(tmp_path: Path) -> None:
    """Also of failed and discarded runs, each identity alone, and the same when the
    report is made a second time."""
    store = SqliteStore(tmp_path / "queue.db", lambda: START)
    store.add("Task", "text")
    saved = [
        (measured(peak=100, started_at=START - MICROSECOND), False),
        (measured(peak=200, started_at=START), False),
        (measured(peak=300, status="failed"), True),
        (measured(peak=400, model="sonnet"), False),
        (measured(peak=500, started_at=START + WEEK), False),
    ]
    for number, (run, discard) in enumerate(saved):
        made = run.artifact.model_copy(update={"task_id": str(number)})
        assert store.update_with_run(store.get(1), made, discard_run=discard)
    week = Period(START, START + WEEK)

    rows = lines(*store.all_runs(), period=week)

    assert "median 250 MB, highest 300 MB (known for 2 of 2 runs)" in rows[ENGINEER]
    assert "median 400 MB, highest 400 MB (known for 1 of 1 runs)" in rows[OTHER]
    assert stats_text(store.all_runs(), week) == stats_text(store.all_runs(), week)


def test_cautions_explain_memory_and_cpu() -> None:
    text = stats_text([code()], None)

    assert '"highest" is the highest value of one run' in text
    assert "After a change of the limits, compare two periods." in text


@pytest.mark.parametrize(
    ("runs", "period", "said"),
    [
        ([], None, "No saved runs."),
        ([code()], Period(START + WEEK, START + 2 * WEEK), "No runs in this period."),
    ],
)
def test_no_runs(runs: list[Run], period: Period | None, said: str) -> None:
    text = stats_text(runs, period)

    assert text.endswith(f"\n\n{said}\n")
    assert "**" not in text and "proof" not in text
