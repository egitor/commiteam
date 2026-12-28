"""The contract of an agent. The same rules hold for all three."""

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from commiteam.runner.agents import (
    AGENTS,
    Windows,
    finished_outcome,
    read_codex_session,
    read_result,
)

NAMES = ["claude", "codex", "shell"]
RESET = datetime(2027, 1, 1, tzinfo=UTC)
LIMIT_TEXT = "You've hit your usage limit."
CODEX_MESSAGE = (Path(__file__).parent / "fixtures/codex_limit.txt").read_text().strip()
# For a log in which no time of a reset counts.
ENDED = datetime(2026, 12, 22, 15, 25, tzinfo=UTC)


def command(name: str, task: str, writes_repo: bool = True) -> tuple[list[str], str]:
    return AGENTS[name].command(
        model="some-model",
        effort="high",
        writes_repo=writes_repo,
        prompt="You are a worker.\n",
        task=task,
    )


def lines(*events: dict[str, Any]) -> str:
    return "\n".join(map(json.dumps, events))


def claude_result(text: str, is_error: bool) -> dict[str, Any]:
    return {"type": "result", "is_error": is_error, "result": text}


def codex_message(text: str) -> dict[str, Any]:
    item = {"type": "agent_message", "text": text}
    return {"type": "item.completed", "item": item}


def good_log(name: str, text: str) -> str:
    """A complete last message, without any numbers."""
    if name == "claude":
        return lines(claude_result(text, False))
    if name == "codex":
        return lines(codex_message(text), {"type": "turn.completed"})
    return f"{text}\n"


def limit_log(name: str, reset: datetime | None) -> str:
    """A reached limit. The reset is a number of Claude. Codex names it only in the
    text, and this text has none."""
    info: dict[str, Any] = {"status": "rejected"}
    if reset is not None:
        info["resetsAt"] = reset.timestamp()
    if name == "claude":
        event = {"type": "rate_limit_event", "rate_limit_info": info}
        return lines(event, claude_result(LIMIT_TEXT, True))
    if name == "codex":
        return lines({"type": "turn.failed", "error": {"message": LIMIT_TEXT}})
    return LIMIT_TEXT


@pytest.mark.parametrize("name", NAMES)
def test_task_goes_to_stdin_and_not_into_the_command(name: str) -> None:
    task = "--help me"
    args, stdin = command(name, task)
    assert not any(task in arg for arg in args)
    assert stdin == {"codex": f"You are a worker.\n\n{task}"}.get(name, task)


@pytest.mark.parametrize("name", NAMES)
def test_role_that_only_reads_starts_without_the_rules_of_the_branch(
    name: str,
) -> None:
    option = {"claude": "--safe-mode", "codex": "project_doc_max_bytes=0"}.get(name)
    reader, _ = command(name, "task", writes_repo=False)
    writer, _ = command(name, "task", writes_repo=True)
    if option is None:
        assert reader == writer == ["bash", "-s"]
    else:
        assert option in reader
        assert option not in writer


@pytest.mark.parametrize("name", NAMES)
def test_log_without_one_event(name: str) -> None:
    outcome = AGENTS[name].read_log("error: unknown option\n", ENDED)
    if name == "shell":
        assert (outcome.status, outcome.summary) == ("ok", "error: unknown option")
    else:
        assert outcome.status == "error"


@pytest.mark.parametrize("name", NAMES)
def test_complete_last_message(name: str) -> None:
    outcome = AGENTS[name].read_log(good_log(name, "Done."), ENDED)
    assert (outcome.status, outcome.summary) == ("ok", "Done.")


@pytest.mark.parametrize("reset", [RESET, None], ids=["with time", "without time"])
@pytest.mark.parametrize("name", NAMES)
def test_reached_limit(name: str, reset: datetime | None) -> None:
    outcome = AGENTS[name].read_log(limit_log(name, reset), ENDED)
    assert outcome.status == ("ok" if name == "shell" else "limit")
    assert outcome.resets_at == (reset if name == "claude" else None)


@pytest.mark.parametrize(
    ("log", "code", "status", "summary"),
    [
        (good_log("claude", "Done."), 0, "ok", "Done."),
        (good_log("claude", "Done."), 3, "failed", "exit code 3\nDone."),
        (limit_log("claude", RESET), 3, "limit", f"exit code 3\n{LIMIT_TEXT}"),
    ],
    ids=["good", "bad exit code", "limit stays"],
)
def test_result_of_the_exit_code_and_the_log(
    log: str, code: int, status: str, summary: str
) -> None:
    outcome = read_result(AGENTS["claude"], code, log, ENDED)
    assert (outcome.status, outcome.summary) == (status, summary)


@pytest.mark.parametrize("name", NAMES)
def test_what_an_agent_does_not_report_is_none(name: str) -> None:
    outcome = AGENTS[name].read_log(good_log(name, "Done."), ENDED)
    assert outcome.resets_at is None
    if name == "shell":
        assert outcome.usage is None
    else:
        assert outcome.usage is not None
        assert outcome.usage.cost_usd is None
        assert outcome.usage.input_tokens is None
        assert outcome.usage.output_tokens is None


ASSISTANT = {"type": "assistant", "message": {}}
STARTED = {"type": "turn.started"}
COMPLETED = {"type": "turn.completed"}
FAILED = {"type": "turn.failed", "error": {"message": "No."}}
UNFINISHED = {
    "claude: no result": ("claude", [ASSISTANT]),
    "claude: error": ("claude", [claude_result("No.", True)]),
    "claude: no is_error": ("claude", [{"type": "result", "result": "Done."}]),
    "claude: no text": ("claude", [{"type": "result", "is_error": False}]),
    "claude: blank text": ("claude", [claude_result(" \n", False)]),
    "claude: not a string": (
        "claude",
        [{"type": "result", "is_error": False, "result": 1}],
    ),
    "claude: only errors": (
        "claude",
        [{"type": "result", "is_error": False, "result": "", "errors": ["No."]}],
    ),
    "claude: newer work": ("claude", [claude_result("Done.", False), ASSISTANT]),
    "claude: later error": (
        "claude",
        [claude_result("Done.", False), claude_result("No.", True)],
    ),
    "codex: only a message": ("codex", [codex_message("Done.")]),
    "codex: only a completed turn": ("codex", [COMPLETED]),
    "codex: failed turn": ("codex", [codex_message("Done."), FAILED]),
    "codex: empty last message": (
        "codex",
        [codex_message("Done."), codex_message(""), COMPLETED],
    ),
    "codex: unfinished later turn": (
        "codex",
        [codex_message("Done."), COMPLETED, STARTED, codex_message("More.")],
    ),
    "codex: later turn without a message": (
        "codex",
        [codex_message("Done."), COMPLETED, STARTED, COMPLETED],
    ),
}


@pytest.mark.parametrize("name", ["claude", "codex"])
def test_finished_answer_is_found_before_a_long_diagnostic(name: str) -> None:
    text = f"{good_log(name, 'Done.')}\n{'the host is not fully awake ' * 200}"
    outcome = finished_outcome(AGENTS[name], text, ENDED)
    assert outcome is not None
    assert (outcome.status, outcome.summary) == ("ok", "Done.")


@pytest.mark.parametrize(("name", "events"), UNFINISHED.values(), ids=UNFINISHED)
def test_log_without_a_finished_answer(name: str, events: list[dict[str, Any]]) -> None:
    assert finished_outcome(AGENTS[name], lines(*events), ENDED) is None


def test_codex_answer_after_a_temporary_error_is_finished() -> None:
    error = {"type": "error", "message": "Reconnecting..."}
    text = lines(STARTED, error, codex_message("Done."), COMPLETED)
    outcome = finished_outcome(AGENTS["codex"], text, ENDED)
    assert outcome is not None
    assert outcome.summary == "Done."


def test_a_command_has_no_finished_answer() -> None:
    assert finished_outcome(AGENTS["shell"], good_log("claude", "Done."), ENDED) is None


def test_only_codex_keeps_its_shares_outside_its_log() -> None:
    assert [name for name, agent in AGENTS.items() if agent.share_source] == ["codex"]


FIVE_RESET = ENDED + timedelta(hours=3)
WEEK_RESET = ENDED + timedelta(days=6)


FIVE_SECONDS = FIVE_RESET.timestamp()


def window(
    minutes: Any = 300, percent: Any = 0.0, reset: Any = FIVE_SECONDS
) -> dict[str, Any]:
    return {"used_percent": percent, "window_minutes": minutes, "resets_at": reset}


WEEK = window(10080, 19.0, WEEK_RESET.timestamp())


def report(
    primary: Any = None, secondary: Any = None, limit_id: str = "codex"
) -> dict[str, Any]:
    """A line of a session file, in the form that was seen."""
    limits = {"limit_id": limit_id, "primary": primary, "secondary": secondary}
    return {"payload": {"type": "token_count", "rate_limits": limits}}


NO_REPORT = {"payload": {"type": "token_count", "rate_limits": None}}


def session(*events: dict[str, Any]) -> Windows:
    return read_codex_session(lines(*events), ENDED)


def test_session_with_both_windows() -> None:
    assert session(report(window(), WEEK)) == (
        {"five_hour": 0, "seven_day": 0.19},
        {"five_hour": FIVE_RESET, "seven_day": WEEK_RESET},
    )


@pytest.mark.parametrize(
    "events",
    [
        [report(WEEK, None)],
        [report(window(60, 50), WEEK)],
        # The last report counts, also for a window that it does not have. Other
        # events and lines without a report do not replace it.
        [
            report(window(), window(10080, 90)),
            report(None, WEEK),
            {"payload": {"type": "agent_message"}},
            NO_REPORT,
            report(window(), limit_id="other"),
        ],
    ],
    ids=["week-as-primary", "another-length", "last-report"],
)
def test_session_with_only_the_week(events: list[dict[str, Any]]) -> None:
    assert session(*events) == ({"seven_day": 0.19}, {"seven_day": WEEK_RESET})


@pytest.mark.parametrize(
    "text",
    [
        "",
        "no JSON {",
        "[" * 100_000,
        lines(NO_REPORT),
        lines({"payload": "token_count"}),
        lines(report("primary", [1])),
        # A list cannot be a key of the table of the windows.
        lines(report(window(minutes=[300]))),
    ],
    ids=["empty", "no-json", "deep", "null", "payload", "slots", "minutes"],
)
def test_session_without_shares(text: str) -> None:
    assert read_codex_session(text, ENDED) == ({}, {})


@pytest.mark.parametrize("percent", [0, 12.5, 100])
def test_share_of_a_session(percent: float) -> None:
    shares, _ = session(report(window(percent=percent)))
    assert shares == {"five_hour": percent / 100}


@pytest.mark.parametrize(
    "percent",
    [-1, 100.5, True, "19", None, float("nan")],
    ids=["below", "above", "bool", "text", "null", "nan"],
)
def test_wrong_share_leaves_out_its_window_alone(percent: Any) -> None:
    found = session(report(window(percent=percent), WEEK))
    assert found == ({"seven_day": 0.19}, {"seven_day": WEEK_RESET})


LAST_RESET = ENDED + timedelta(days=8)
OVER = ENDED - timedelta(hours=1)


@pytest.mark.parametrize(
    ("value", "reset"),
    [
        (LAST_RESET.timestamp(), LAST_RESET),
        (LAST_RESET.timestamp() + 1, None),
        (OVER.timestamp(), OVER),
        ("tomorrow", None),
        (None, None),
        (1e30, None),
    ],
    ids=["8-days", "later", "over", "text", "null", "huge"],
)
def test_reset_of_a_session(value: Any, reset: datetime | None) -> None:
    shares, resets = session(report(window(reset=value)))
    assert shares == {"five_hour": 0}
    assert resets == ({} if reset is None else {"five_hour": reset})


def session_script(home: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    """Run the command that reads the session file, as in a sandbox with this home
    folder of Codex. Return its exit code and its output."""
    source = AGENTS["codex"].share_source
    assert source is not None
    done = subprocess.run(
        source.command,
        env=os.environ | {"CODEX_HOME": str(home)} | (env or {}),
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout


def save_session(home: Path, *events: dict[str, Any]) -> None:
    folder = home / "sessions/2026/12/27"
    folder.mkdir(parents=True)
    # Without spaces, as Codex writes it.
    text = "".join(json.dumps(e, separators=(",", ":")) + "\n" for e in events)
    (folder / "rollout-1.jsonl").write_text(text)


# The most that the command gives back.
OUTPUT_LIMIT = 1_000_000


@pytest.mark.parametrize(
    "events",
    [
        # Later lines without a report do not push the last one out of the output.
        [report(window(), WEEK), *[NO_REPORT] * 20_000],
        # More reports than the output can have: the last one is still in it.
        [*[report(window(percent=99), WEEK)] * 6_000, report(window(), WEEK)],
    ],
    ids=["other-lines", "reports"],
)
def test_long_session_keeps_its_last_report(
    tmp_path: Path, events: list[dict[str, Any]]
) -> None:
    save_session(tmp_path, *events)
    code, output = session_script(tmp_path)
    assert code == 0
    assert len(output) <= OUTPUT_LIMIT < len(lines(*events))
    shares, _ = read_codex_session(output, ENDED)
    assert shares == {"five_hour": 0, "seven_day": 0.19}


@pytest.mark.parametrize(
    "events",
    [None, [], [NO_REPORT]],
    ids=["no-folder", "no-line", "no-report"],
)
def test_session_without_a_report_is_no_error(
    tmp_path: Path, events: list[dict[str, Any]] | None
) -> None:
    if events is not None:
        save_session(tmp_path, *events)
    assert session_script(tmp_path) == (0, "")


# Each does a part of its work and then fails, as after a read error.
BROKEN_TOOLS = {
    "find": '#!/bin/sh\n"{tool}" "$@"\nexit 1\n',
    # Only the grep that reads the file.
    "grep": '#!/bin/sh\n[ -f "$3" ] || exec "{tool}" "$@"\n"{tool}" "$@"\nexit 2\n',
}


@pytest.mark.parametrize("name", BROKEN_TOOLS)
def test_failed_read_of_the_session_is_an_error(tmp_path: Path, name: str) -> None:
    save_session(tmp_path, report(window(), WEEK))
    broken = tmp_path / "bin" / name
    broken.parent.mkdir()
    broken.write_text(BROKEN_TOOLS[name].format(tool=shutil.which(name)))
    broken.chmod(0o755)
    path = f"{broken.parent}{os.pathsep}{os.environ['PATH']}"
    code, _ = session_script(tmp_path, {"PATH": path})
    assert code != 0


def berlin(text: str) -> datetime:
    """A time of the fixture berlin_zone."""
    return datetime.fromisoformat(text).astimezone()


def codex_failure(text: str) -> dict[str, Any]:
    return {"type": "turn.failed", "error": {"message": text}}


def codex_reset(when: str, ended: str) -> datetime | None:
    """The reset of the real message of a limit, with this time in it."""
    log = lines(codex_failure(CODEX_MESSAGE.format(when=when)))
    outcome = AGENTS["codex"].read_log(log, berlin(ended))
    assert outcome.status == "limit"
    return outcome.resets_at


@pytest.mark.usefixtures("berlin_zone")
@pytest.mark.parametrize(
    ("when", "ended", "reset"),
    [
        ("6:33 PM", "2026-12-22 16:25", "2026-12-22 18:33"),
        ("8:30 AM", "2026-12-22 08:29", "2026-12-22 08:30"),
        ("12:00 PM", "2026-12-22 08:00", "2026-12-22 12:00"),
        ("Dec 23rd, 2026 12:00 AM", "2026-12-22 08:00", "2026-12-23 00:00"),
        ("Dec 25th, 2026 12:10 AM", "2026-12-24 23:50", "2026-12-25 00:10"),
        ("Dec 29th, 2026 1:32 PM", "2026-12-24 13:32", "2026-12-29 13:32"),
        ("Dec 1st, 2026 1:00 PM", "2026-11-30 12:00", "2026-12-01 13:00"),
        ("Dec 2nd, 2026 1:00 PM", "2026-11-30 12:00", "2026-12-02 13:00"),
        ("Dec 3rd, 2026 1:00 PM", "2026-11-30 12:00", "2026-12-03 13:00"),
        ("Dec 4th, 2026 1:00 PM", "2026-11-30 12:00", "2026-12-04 13:00"),
        ("Dec 11th, 2026 1:00 PM", "2026-12-06 12:00", "2026-12-11 13:00"),
        ("Dec 12th, 2026 1:00 PM", "2026-12-06 12:00", "2026-12-12 13:00"),
        ("Dec 13th, 2026 1:00 PM", "2026-12-06 12:00", "2026-12-13 13:00"),
        # Exactly 8 days ahead, also over a change of the clock.
        ("Jan 1st, 2027 12:00 PM", "2026-12-24 12:00", "2027-01-01 12:00"),
        ("Nov 1st, 2026 11:00 AM", "2026-10-24 12:00", "2026-11-01 11:00"),
    ],
)
def test_clear_time_of_a_codex_limit(when: str, ended: str, reset: str) -> None:
    assert codex_reset(when, ended) == berlin(reset)


@pytest.mark.usefixtures("berlin_zone")
@pytest.mark.parametrize(
    ("when", "ended"),
    [
        # A time that is over.
        ("8:30 AM", "2026-12-22 08:30"),
        ("8:30 AM", "2026-12-22 16:25"),
        ("Dec 24th, 2026 11:59 AM", "2026-12-24 12:00"),
        # More than 8 days ahead.
        ("Jan 1st, 2027 12:01 PM", "2026-12-24 12:00"),
        ("Nov 1st, 2026 11:01 AM", "2026-10-24 12:00"),
        ("Dec 31st, 9999 11:59 PM", "2026-12-24 12:00"),
        # No such date or time.
        ("Feb 30th, 2027 1:00 PM", "2027-02-25 12:00"),
        ("Foo 23rd, 2026 1:00 PM", "2026-12-22 12:00"),
        ("Dec 23th, 2026 1:00 PM", "2026-12-22 12:00"),
        ("13:00 PM", "2026-12-22 10:00"),
        ("8:60 AM", "2026-12-22 06:00"),
        # Another form.
        ("Dec 29th 1:32 PM", "2026-12-24 12:00"),
        ("Dec 29th, 2026", "2026-12-24 12:00"),
        ("6:33:00 PM", "2026-12-22 16:25"),
        ("6:33 PM UTC", "2026-12-22 16:25"),
        ("06:33 PM", "2026-12-22 16:25"),
        ("6:33 pm", "2026-12-22 16:25"),
        # Text after the time.
        ("6:33 PM. All times are UTC", "2026-12-22 16:25"),
        # The change of the clock repeats or skips this local time.
        ("2:30 AM", "2026-10-25 00:00"),
        ("Oct 25th, 2026 2:30 AM", "2026-10-24 12:00"),
        ("Mar 28th, 2027 2:30 AM", "2027-03-27 12:00"),
    ],
)
def test_codex_limit_without_a_clear_time(when: str, ended: str) -> None:
    assert codex_reset(when, ended) is None


@pytest.mark.usefixtures("berlin_zone")
def test_codex_limit_with_a_time_needs_only_the_start_and_the_end() -> None:
    text = "You've hit your usage limit.\nWait or try again at 6:33 PM\n"
    outcome = AGENTS["codex"].read_log(lines(codex_failure(text)), ENDED)
    assert outcome.resets_at == berlin("2026-12-22 18:33")


@pytest.mark.usefixtures("berlin_zone")
@pytest.mark.parametrize(
    "text",
    [
        "Quota exceeded. You've hit your usage limit, try again at 6:33 PM.",
        "You\u2019ve hit your usage limit. Try again later.",
    ],
    ids=["another start", "no time"],
)
def test_codex_limit_message_of_another_form(text: str) -> None:
    outcome = AGENTS["codex"].read_log(lines(codex_failure(text)), ENDED)
    assert (outcome.status, outcome.resets_at) == ("limit", None)


@pytest.mark.usefixtures("berlin_zone")
@pytest.mark.parametrize("kind", ["turn.failed", "error"])
def test_codex_limit_keeps_its_time_after_a_bad_exit_code(kind: str) -> None:
    message = CODEX_MESSAGE.format(when="6:33 PM")
    event = (
        codex_failure(message)
        if kind == "turn.failed"
        else {"type": "error", "message": message}
    )
    outcome = read_result(AGENTS["codex"], 1, lines(event), ENDED)
    assert (outcome.status, outcome.resets_at) == (
        "limit",
        berlin("2026-12-22 18:33"),
    )
    assert outcome.summary == f"exit code 1\n{message}"


@pytest.mark.usefixtures("berlin_zone")
def test_codex_time_counts_only_in_the_reason_of_the_limit() -> None:
    message = CODEX_MESSAGE.format(when="6:33 PM")
    error = {"type": "error", "message": message}
    done = {"type": "turn.completed"}
    for events, status in [
        ((error, done), "ok"),
        ((codex_message(message), done), "ok"),
        ((error, codex_failure(LIMIT_TEXT)), "limit"),
    ]:
        outcome = AGENTS["codex"].read_log(lines(*events), ENDED)
        assert (outcome.status, outcome.resets_at) == (status, None)
