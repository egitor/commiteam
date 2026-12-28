"""The names and texts of the platform, without input and output."""

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from commiteam.orchestrator.git_host import Issue
from commiteam.orchestrator.issue import arguments_refusal, comments_note, issue_refusal
from commiteam.orchestrator.limits import limit_lines
from commiteam.orchestrator.spec_folder import blocked_note, folder_files, folder_path
from commiteam.orchestrator.store import Task
from commiteam.runner.artifact import Artifact, Usage


def task(**values: Any) -> Task:
    fields: dict[str, Any] = {
        "id": 34,
        "title": "Keep the design!",
        "spec": "Zero is valid.",
        "design": None,
        "pull": None,
        "created_at": datetime(2026, 12, 24, 10, 15, tzinfo=UTC),
    }
    return Task.model_construct(**fields | values)


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Keep the design!", "34-keep-the-design"),
        ("../a/b", "34-a-b"),
        ("Ноль", "34"),
        ("x" * 50, f"34-{'x' * 50}"),
        ("x" * 51, f"34-{'x' * 50}"),
        (f"{'x' * 49} y", f"34-{'x' * 49}"),
    ],
)
def test_name_of_the_folder(title: str, name: str) -> None:
    assert folder_path(task(title=title)) == f"docs/spec/2026-12-24-1015-{name}"


def test_time_of_the_folder_is_in_utc() -> None:
    other = datetime(2026, 12, 25, 1, 15, tzinfo=timezone(timedelta(hours=2)))
    assert folder_path(task(created_at=other)) == (
        "docs/spec/2026-12-24-2315-34-keep-the-design"
    )


def test_files_start_with_the_line_and_have_the_full_text() -> None:
    text = "# Title\n\n<!-- fmt: on -->\nNo line end"
    files = folder_files(task(spec=text, design="Ноль"))
    assert files == {
        "spec.md": f"<!-- fmt: off -->\n\n{text}".encode(),
        "design.md": "<!-- fmt: off -->\n\nНоль".encode(),
    }


def test_a_task_without_a_text_has_no_folder() -> None:
    assert folder_files(task(spec=None)) == {}
    assert folder_path(task(spec=None)) is None


@pytest.mark.parametrize(
    ("pull", "in_work", "advice"),
    [
        (None, False, "Fix it in main and run `retry 34`."),
        (
            None,
            True,
            "Fix it in main and run `retry 34 --from implement`, which starts a new "
            "branch.",
        ),
        (
            3,
            False,
            "Fix it in main and use `send-back 34`, or merge or close PR #3 on GitHub.",
        ),
        (3, True, "Merge or close PR #3 on GitHub."),
    ],
)
def test_note_about_a_folder_without_a_place(
    pull: int | None, in_work: bool, advice: str
) -> None:
    note = blocked_note(task(pull=pull), "docs/spec", "main", in_work=in_work)
    assert note == (
        "`docs/spec` is not a folder, so the platform cannot write the specification "
        f"and the design there. {advice}"
    )


@pytest.mark.parametrize(
    ("title", "issues", "closes", "reason"),
    [
        ("Title", [], None, None),
        ("Title", [], 9, None),
        (None, [9], None, None),
        (None, [], None, "give a title"),
        (None, [], 9, "give a title"),
        ("Title", [9], None, "not both"),
        ("", [9], None, "not both"),
        (None, [9], 9, "do not give --closes"),
        (None, [9], 0, "do not give --closes"),
        (None, [9, 9], None, "Give --issue once"),
    ],
)
def test_arguments_of_add(
    title: str | None, issues: list[int], closes: int | None, reason: str | None
) -> None:
    refusal = arguments_refusal(title, issues, closes)
    if reason is None:
        assert refusal is None
    else:
        assert refusal is not None and reason in refusal


@pytest.mark.parametrize(
    ("text", "closed", "is_pull", "reason"),
    [
        ("Text", False, False, None),
        ("<!-- template -->", False, False, None),
        ("Text", False, True, "#9 is a pull request, not an issue."),
        ("", True, True, "#9 is a pull request, not an issue."),
        ("Text", True, False, "the issue #9 is closed."),
        ("", False, False, "the issue #9 has no text."),
        (" \n\t\n", False, False, "the issue #9 has no text."),
    ],
)
def test_issue_that_cannot_be_a_task(
    text: str, closed: bool, is_pull: bool, reason: str | None
) -> None:
    issue = Issue("Title", text, closed=closed, is_pull=is_pull, comments=0)
    assert issue_refusal(9, issue) == reason


@pytest.mark.parametrize(
    ("count", "note"),
    [
        (0, None),
        (1, "Issue #9 has 1 comment. It is not in the task."),
        (2, "Issue #9 has 2 comments. They are not in the task."),
    ],
)
def test_note_about_comments(count: int, note: str | None) -> None:
    assert comments_note(9, count) == note


NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
RAN = NOW - timedelta(hours=2)
HOUR = timedelta(hours=1)
FIVE_HOUR = NOW + timedelta(hours=1)
WEEK = NOW + timedelta(days=4)
NO_SHARES = "the used shares are unknown, no saved run reported them"
CODEX_LINE = f"Subscription of codex: {NO_SHARES}"


def run(
    limits: dict[str, float],
    resets: dict[str, datetime] | None = None,
    *,
    at: datetime = RAN,
    agent: str | None = "claude",
) -> Artifact:
    used = Usage(
        cost_usd=None,
        input_tokens=None,
        output_tokens=None,
        limits=limits,
        limit_resets=resets or {},
    )
    return Artifact.model_construct(agent=agent, usage=used, started_at=at)


BOTH = run(
    {"seven_day": 0.61, "five_hour": 0.48}, {"five_hour": FIVE_HOUR, "seven_day": WEEK}
)


def local(moment: datetime) -> str:
    return f"{moment.astimezone():%d.%m.%Y %H:%M}"


def used(window: str, share: str, reset: datetime, at: datetime = RAN) -> str:
    return (
        f"{window}: {share} used, resets at {local(reset)}, "
        f"reported by the run of {local(at)}"
    )


def no_reset(window: str, share: str, at: datetime = RAN) -> str:
    return (
        f"{window}: the run of {local(at)} reported {share} used, "
        "the reset time is unknown"
    )


def claude_line(*runs: Artifact, now: datetime = NOW) -> str:
    [line] = limit_lines(["claude"], runs, now)
    return line.removeprefix("Subscription of claude: ")


@pytest.mark.parametrize("now", [NOW, FIVE_HOUR - timedelta(seconds=1)])
def test_shares_before_the_resets(now: datetime) -> None:
    assert claude_line(BOTH, now=now) == (
        f"{used('5-hour window', '48%', FIVE_HOUR)} | {used('week', '61%', WEEK)}"
    )


@pytest.mark.parametrize("later", [timedelta(), timedelta(seconds=1)])
def test_share_of_a_reset_window_is_not_shown(later: timedelta) -> None:
    line = claude_line(BOTH, now=FIVE_HOUR + later)
    assert line == (
        f"5-hour window: reset at {local(FIVE_HOUR)}, after the report of the run of "
        f"{local(RAN)}, so the present share is unknown | {used('week', '61%', WEEK)}"
    )
    assert "48%" not in line


@pytest.mark.parametrize("agent", ["claude", None])
def test_record_without_reset_times(agent: str | None) -> None:
    old = run({"five_hour": 0.48}, agent=agent)
    assert claude_line(old) == no_reset("5-hour window", "48%")


def test_one_line_for_each_agent_but_the_shell() -> None:
    agents = ["codex", "shell", "claude", "claude"]
    assert limit_lines(agents, [], NOW) == [
        f"Subscription of claude: {NO_SHARES}",
        CODEX_LINE,
    ]


def test_no_line_and_no_shares_from_another_agent() -> None:
    assert limit_lines(["codex"], [BOTH], NOW) == [CODEX_LINE]


def test_each_agent_has_its_own_reports() -> None:
    codex = run({"five_hour": 0, "seven_day": 0.19}, {"seven_day": WEEK}, agent="codex")
    newer = run({"five_hour": 0.07}, {"five_hour": NOW - HOUR}, at=NOW, agent="codex")
    assert limit_lines(["claude", "codex"], [BOTH, codex, newer], NOW) == [
        f"Subscription of claude: {claude_line(BOTH)}",
        f"Subscription of codex: 5-hour window: reset at {local(NOW - HOUR)}, after "
        f"the report of the run of {local(NOW)}, so the present share is unknown | "
        f"{used('week', '19%', WEEK)}",
    ]


@pytest.mark.parametrize(
    "newer",
    [run({}, at=NOW), Artifact.model_construct(agent="claude", usage=None)],
)
def test_run_without_shares_erases_nothing(newer: Artifact) -> None:
    assert claude_line(BOTH, newer) == claude_line(BOTH)


def test_each_window_has_the_run_that_reported_it() -> None:
    # Saved later, but the clock of the host had gone back.
    at = RAN - timedelta(hours=1)
    newer = run({"five_hour": 0.5}, {"five_hour": FIVE_HOUR}, at=at)
    assert claude_line(BOTH, newer) == (
        f"{used('5-hour window', '50%', FIVE_HOUR, at)} | {used('week', '61%', WEEK)}"
    )


def test_newer_share_does_not_take_an_older_reset() -> None:
    newer = run({"five_hour": 0.5}, at=NOW)
    assert claude_line(BOTH, newer) == (
        f"{no_reset('5-hour window', '50%', NOW)} | {used('week', '61%', WEEK)}"
    )


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("a\nSubscription of codex\x1b[2K\u202e", "a Subscription of codex[2K"),
        ("\n", "unnamed window"),
    ],
)
def test_window_name_cannot_make_a_line(name: str, label: str) -> None:
    assert claude_line(run({name: 0.5})) == no_reset(label, "50%")


@pytest.fixture
def zone(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("zone")
@pytest.mark.parametrize(
    ("zone", "reset"),
    [
        ("AAA+12", datetime.min.replace(tzinfo=UTC)),
        ("AAA-12", datetime.max.replace(tzinfo=UTC)),
    ],
    indirect=["zone"],
)
def test_reset_time_that_has_no_local_time(reset: datetime) -> None:
    line = claude_line(run({"five_hour": 0.5}, {"five_hour": reset}))
    assert line == no_reset("5-hour window", "50%")
