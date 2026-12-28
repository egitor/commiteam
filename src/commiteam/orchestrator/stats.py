"""How the models did in each role, from the saved runs.

Without input and output. The command `stats` and the digest use the same rows, so
their numbers cannot differ.
"""

import math
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Literal, NamedTuple

from commiteam.orchestrator.answers import Verdict, _answer
from commiteam.orchestrator.store import Run
from commiteam.orchestrator.text import _number, _plain
from commiteam.runner.artifact import Artifact

PERIOD_USE = (
    "give both --from and --until as dates YYYY-MM-DD, --from before --until, or "
    "give none of them"
)
CAUTIONS = (
    "Tasks differ in size, so a difference between two models is no proof.",
    "The shares count the answers of the models, also discarded ones and ones that "
    "the platform refused. They do not show what the platform accepted.",
    "A task counts for the engineer at its first review with a readable verdict. All "
    "runs with commits before it decide the row, also if their code was thrown away. "
    '"mixed" means more than one combination of agent, model and effort.',
    "An approval in the first review does not prove good code, and defects found "
    "after the merge are not known here.",
    "Only saved runs count, so the older history can be incomplete.",
    "The memory, the CPUs and the wait are of the whole sandbox, with its start. "
    '"highest" is the highest value of one run. The peak of the memory can contain '
    "files that the system keeps only for speed.",
    "The average CPUs are the CPU time divided by the time of the run, so short peaks "
    "are hidden, also in the highest value. The wait is the share of the time of the "
    "run in which at least one process waited for a CPU. A small wait is normal. A "
    "wait because the host itself is busy is not visible.",
    "The limits of a role are not saved with a run. After a change of the limits, "
    "compare two periods.",
)
PRICE_CAUTION = (
    "The USD cost is an estimate at API prices. "
    "This money was not spent beyond the subscription."
)


class Period(NamedTuple):
    start: datetime  # included
    end: datetime  # not included


class Identity(NamedTuple):
    agent: str
    model: str
    effort: str


type Who = Identity | Literal["unknown", "mixed", "no model"]


class Key(NamedTuple):
    role: str
    who: Who


class Answer(NamedTuple):
    """One readable verdict."""

    task_id: int
    approved: bool


@dataclass(frozen=True)
class Row:
    key: Key
    runs: tuple[Run, ...]  # started in the period
    answers: tuple[Answer, ...]  # reviewer: the verdicts of these runs
    first_answers: tuple[Answer, ...]  # engineer: the tasks of this row


def local_midnight(day: date) -> datetime:
    # A time without a zone is local, so it gets the offset of that date, not of now.
    return datetime.combine(day, time()).astimezone()


def chosen_period(first: date | None, until: date | None) -> Period | None:
    """None means all saved runs."""
    if first is None and until is None:
        return None
    if first is None or until is None or first >= until:
        raise ValueError(PERIOD_USE)
    try:
        return Period(local_midnight(first), local_midnight(until))
    except (ValueError, OverflowError, OSError) as error:
        # A date at the edge of the calendar has no local time.
        raise ValueError(PERIOD_USE) from error


def stat_rows(runs: Sequence[Run], period: Period | None) -> list[Row]:
    """The rows of the period. `runs` are all saved runs in the order of saving:
    a task can have its code and its first verdict before the period."""
    started: defaultdict[Key, list[Run]] = defaultdict(list)
    answers: defaultdict[Key, list[Answer]] = defaultdict(list)
    first_answers: defaultdict[Key, list[Answer]] = defaultdict(list)
    for run in runs:
        if _in_period(run, period):
            key = Key(run.artifact.role, _who(run))
            started[key].append(run)
            if answer := _verdict(run):
                answers[key].append(answer)
    for review, key, answer in _first_verdicts(runs):
        if _in_period(review, period):
            first_answers[key].append(answer)
    return [
        Row(key, tuple(started[key]), tuple(answers[key]), tuple(first_answers[key]))
        for key in sorted(started.keys() | first_answers.keys(), key=_order)
    ]


def _in_period(run: Run, period: Period | None) -> bool:
    return period is None or period.start <= run.artifact.started_at < period.end


def _who(run: Run) -> Who:
    artifact = run.artifact
    if run.step == "check" or artifact.agent == "shell":
        return "no model"
    if artifact.agent is None or artifact.model is None or artifact.effort is None:
        return "unknown"
    return Identity(artifact.agent, artifact.model, artifact.effort)


def _verdict(run: Run) -> Answer | None:
    if run.step != "review":
        return None
    verdict = _answer(Verdict, run.artifact)
    return Answer(run.task_id, verdict.verdict == "approve") if verdict else None


def _first_verdicts(runs: Sequence[Run]) -> Iterator[tuple[Run, Key, Answer]]:
    """For each task: its first review with a verdict, and the row of the authors of
    the code before it. The order of saving counts, because the clock can go back."""
    written: defaultdict[int, list[Run]] = defaultdict(list)
    judged: set[int] = set()
    for run in runs:
        # Every saved commit counts, also an empty one that keeps a merge result.
        if run.step == "implement" and run.artifact.commits:
            written[run.task_id].append(run)
        answer = _verdict(run)
        if answer and run.task_id not in judged:
            judged.add(run.task_id)
            yield run, _author_key(written[run.task_id]), answer


def _author_key(earlier: Sequence[Run]) -> Key:
    """The row of the engineer for the runs that wrote the code of a task."""
    authors = {_who(run) for run in earlier}
    if sum(isinstance(who, Identity) for who in authors) > 1:
        return Key("engineer", "mixed")
    # Today's role names say nothing about old work, so the last saved one counts.
    role = earlier[-1].artifact.role if earlier else "engineer"
    only = next(iter(authors)) if len(authors) == 1 else None
    return Key(role, only if isinstance(only, Identity) else "unknown")


def _order(key: Key) -> tuple[str, bool, tuple[str, ...]]:
    """By role, then the models by name, then the labels."""
    if isinstance(key.who, Identity):
        return key.role, False, key.who
    return key.role, True, (key.who,)


def row_lines(rows: Sequence[Row]) -> list[str]:
    return [
        f"- **{_plain(row.key.role)}**, {_who_text(row.key.who)}: "
        f"{'; '.join(_figures(row))}"
        for row in rows
    ]


def _who_text(who: Who) -> str:
    return ", ".join(map(_plain, who)) if isinstance(who, Identity) else who


def _figures(row: Row) -> list[str]:
    artifacts = [run.artifact for run in row.runs]
    return [
        f"tasks {len({run.task_id for run in row.runs})}",
        f"runs {len(row.runs)}",
        _failed_runs(artifacts),
        *_measures(artifacts),
        *_resources(artifacts),
        *_shares(row),
    ]


def _failed_runs(artifacts: list[Artifact]) -> str:
    bad = Counter(run.status for run in artifacts if run.status != "ok")
    if not bad:
        return "failed 0"
    statuses = ", ".join(f"{status} {bad[status]}" for status in sorted(bad))
    return f"failed {bad.total()} ({statuses})"


def _measures(artifacts: list[Artifact]) -> list[str]:
    """Time, tokens and price of the runs."""
    if not artifacts:
        return ["no measured time, tokens or price"]
    durations = [run.duration_s for run in artifacts]
    usages = [run.usage for run in artifacts]
    tokens_in = [usage.input_tokens if usage else None for usage in usages]
    tokens_out = [usage.output_tokens if usage else None for usage in usages]
    costs = [usage.cost_usd if usage else None for usage in usages]
    parts = [
        f"median time {_duration(statistics.median(durations))}",
        f"total time {_duration(math.fsum(durations))}",
        f"tokens: input {_known(tokens_in, _tokens)}, "
        f"output {_known(tokens_out, _tokens)}",
        f"estimate {_known(costs, _usd)}",
    ]
    # A usage can be there and still have no numbers, for example after a failed login.
    if missing := sum(None in pair for pair in zip(tokens_in, tokens_out, strict=True)):
        parts.append(f"runs without usage data: {missing}")
    return parts


def _known[T](values: list[T | None], total: Callable[[list[T]], str]) -> str:
    """The total of the known values, and how many runs it covers if not all. A
    total of nothing is unknown, because 0 would lie."""
    known = [value for value in values if value is not None]
    if not known:
        return "unknown"
    if len(known) == len(values):
        return total(known)
    return f"{total(known)} (known for {len(known)} of {len(values)} runs)"


def _tokens(counts: list[int]) -> str:
    return _number(sum(counts))


def _usd(costs: list[float]) -> str:
    cost = math.fsum(costs)
    # Two digits would show such a price as free.
    return "less than 0.01 USD" if 0 < cost < 0.005 else f"{cost:.2f} USD"


def _duration(seconds: float) -> str:
    seconds = round(seconds, 1)
    if seconds < 60:
        return f"{seconds:g} s"
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min {rest} s" if hours else f"{minutes} min {rest} s"


def _resources(artifacts: list[Artifact]) -> list[str]:
    """Memory, CPUs and wait for a CPU of the runs."""
    memory = [run.peak_memory_mb for run in artifacts]
    cpus = [_per_second(run.cpu_time_us, run.duration_s) for run in artifacts]
    waits = [_per_second(run.cpu_wait_us, run.duration_s) for run in artifacts]
    return [
        f"memory peak: {_spread(memory, _megabytes)}",
        f"average CPUs: {_spread(cpus, _cpus)}",
        f"time with a wait for a CPU: {_spread(waits, _wait_share)}",
    ]


def _per_second(microseconds: int | None, seconds: float) -> float | None:
    """The seconds of the counter for each second of the run."""
    # A very short run is saved with 0 seconds.
    if microseconds is None or seconds <= 0:
        return None
    return microseconds / (1_000_000 * seconds)


def _spread(values: Sequence[float | None], shown: Callable[[float], str]) -> str:
    """The median and the highest of the known values, and of how many runs they
    are."""
    known = [value for value in values if value is not None]
    if not known:
        return "unknown"
    return (
        f"median {shown(statistics.median(known))}, highest {shown(max(known))} "
        f"(known for {len(known)} of {len(values)} runs)"
    )


def _megabytes(megabytes: float) -> str:
    return f"{_number(round(megabytes))} MB"


def _cpus(cpus: float) -> str:
    # Two digits would show such a value as not used.
    return "less than 0.01" if 0 < cpus < 0.01 else f"{cpus:.2f}"


def _wait_share(share: float) -> str:
    # One digit would show such a value as no wait.
    return "less than 0.1%" if 0 < share < 0.001 else f"{share:.1%}"


def _shares(row: Row) -> list[str]:
    """The share of the engineer and of the reviewer. Other roles have none."""
    steps = {run.step for run in row.runs}
    parts = []
    if "implement" in steps or row.first_answers:
        parts.append(_approved_first(row.first_answers))
    if "review" in steps:
        parts.append(_asked_for_changes(row.answers))
    return parts


def _approved_first(tasks: tuple[Answer, ...]) -> str:
    title = "approved by the first review"
    if not tasks:
        return f"{title}: unknown (0 tasks)"
    approved = sum(answer.approved for answer in tasks)
    return f"{title}: {approved} of {len(tasks)} tasks ({approved / len(tasks):.0%})"


def _asked_for_changes(reviews: tuple[Answer, ...]) -> str:
    title = "asked for changes"
    if not reviews:
        return f"{title}: unknown (0 reviews, 0 tasks)"
    asked = sum(not answer.approved for answer in reviews)
    tasks = len({answer.task_id for answer in reviews})
    return (
        f"{title}: {asked} of {len(reviews)} reviews ({asked / len(reviews):.0%}), "
        f"from {tasks} tasks"
    )


def cautions(rows: Sequence[Row]) -> list[str]:
    """What the reader of the rows must know."""
    usages = (run.artifact.usage for row in rows for run in row.runs)
    priced = any(usage and usage.cost_usd is not None for usage in usages)
    return [*CAUTIONS, *([PRICE_CAUTION] if priced else [])]


def stats_text(runs: Sequence[Run], period: Period | None) -> str:
    """The answer of the command `stats`."""
    rows = stat_rows(runs, period)
    lines = ["# Statistics", "", _period_text(period), ""]
    if rows:
        lines += [*row_lines(rows), "", *cautions(rows)]
    else:
        lines.append("No saved runs." if period is None else "No runs in this period.")
    return "\n".join(lines) + "\n"


def _period_text(period: Period | None) -> str:
    if period is None:
        return "All saved runs."
    return (
        f"Runs that started from {period.start.date().isoformat()} up to, but not "
        f"including, {period.end.date().isoformat()} (local midnight)."
    )
