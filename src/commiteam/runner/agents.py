"""What the platform knows about each agent. One interface, one class per agent."""

import json
import math
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol

from commiteam.runner.artifact import Status, Usage

# Codex reports a limit only as a text.
CODEX_LIMIT = re.compile(
    r"hit your usage limit|out of credits|hit your spend cap|quota exceeded",
    re.IGNORECASE,
)
# The one form of a message whose time counts: its start, and a time or a date and a
# time at its end. The text between is not checked: a search for unclear words there
# has no end.
CODEX_RESET = re.compile(
    r"You['\u2019]ve hit your usage limit.*try again at "
    r"(?:([A-Z][a-z]{2}) ([1-9][0-9]?)(st|nd|rd|th), ([0-9]{4}) )?"
    r"(1[0-2]|[1-9]):([0-5][0-9]) (AM|PM)"
    r"\.?\s*",
    re.DOTALL,
)
# Not strptime(): its month names depend on the language of the host.
MONTHS = (
    *("Jan", "Feb", "Mar", "Apr", "May", "Jun"),
    *("Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
)
# A wrong time that Codex reports must not stop the queue for long.
CODEX_LONGEST_WAIT = timedelta(days=8)
# The limit windows that Codex names by their length in minutes.
CODEX_WINDOWS: dict[float | None, str] = {300: "five_hour", 10080: "seven_day"}
# Prints the reports of the used shares in the session file. The sandbox is new for each
# run, so each session in it is of this run: the one written last counts. Only these
# lines leave the sandbox, not the text of the session, and at most 1 MB. So other lines
# are dropped before this limit, or they could push the last report out of it. A failed
# read fails the script: a part of the file can end with an old report.
# It also runs on a Mac in the tests, so it has no option that only GNU knows.
CODEX_SESSION = """
folder="${CODEX_HOME:-$HOME/.codex}/sessions"
[ -d "$folder" ] || exit 0
files="$(find "$folder" -type f -name 'rollout-*.jsonl' -exec ls -t {} +)" || exit
[ -n "$files" ] || exit 0
file=${files%%$'\\n'*}
LC_ALL=C grep -a '"token_count"' "$file" |
    LC_ALL=C grep -a '"limit_id"[[:space:]]*:[[:space:]]*"codex"' |
    tail -c 1000000
# 1 of grep means that no line matched, which is not an error.
((PIPESTATUS[0] <= 1 && PIPESTATUS[1] <= 1 && PIPESTATUS[2] == 0))
"""

# The used share and the time of the reset of limit windows.
type Windows = tuple[dict[str, float], dict[str, datetime]]


@dataclass(frozen=True)
class Outcome:
    status: Status
    summary: str
    resets_at: datetime | None = None
    usage: Usage | None = None


@dataclass(frozen=True)
class ShareSource:
    """Where the used shares are, if the log of the agent does not have them."""

    # Runs in the sandbox after the agent.
    command: tuple[str, ...]
    # Its output and the end of the run.
    read: Callable[[str, datetime], Windows]


class Agent(Protocol):
    """One agent: what the runner needs to start it and to read its log."""

    @property
    def efforts(self) -> frozenset[str]:
        """The levels of reasoning effort that the CLI of the vendor accepts."""

    @property
    def variables(self) -> Mapping[str, str]:
        """The variables that this agent needs in a sandbox."""

    @property
    def share_source(self) -> ShareSource | None:
        """For the used shares of the limit windows of the subscription. None if
        read_log() gives them, or if the agent has none."""

    def command(
        self,
        *,
        model: str | None,
        effort: str | None,
        writes_repo: bool,
        prompt: str,
        task: str,
    ) -> tuple[list[str], str]:
        """Return the command of the agent and the text for its stdin."""

    def read_log(self, text: str, ended_at: datetime) -> Outcome:
        """Read the result from the output of a command that ran to its end.
        ended_at is when the command ended, for an agent that names a reset only as
        a local time."""

    def has_finished(self, text: str) -> bool:
        """The output has a complete last message of a successful agent, also if
        nothing tells how the command ended."""


class Claude:
    efforts = frozenset({"low", "medium", "high", "xhigh", "max"})
    share_source = None
    variables: Mapping[str, str] = {
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }

    def command(
        self,
        *,
        model: str | None,
        effort: str | None,
        writes_repo: bool,
        prompt: str,
        task: str,
    ) -> tuple[list[str], str]:
        assert model is not None and effort is not None
        command = ["claude", "-p", "--model", model, "--effort", effort]
        command += ["--append-system-prompt", prompt]
        command += ["--output-format", "stream-json", "--verbose"]
        # The sandbox is the limit, not the permission prompts. No MCP servers.
        command += ["--dangerously-skip-permissions", "--strict-mcp-config"]
        if not writes_repo:
            # This role can check a branch of another agent. Without the option Claude
            # loads CLAUDE.md, skills and hooks from that branch by itself.
            command += ["--safe-mode"]
        return command, task

    def read_log(self, text: str, ended_at: datetime) -> Outcome:
        return read_claude_log(text)

    def has_finished(self, text: str) -> bool:
        return _claude_has_finished(text)


class Codex:
    efforts = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})
    variables: Mapping[str, str] = {}

    @property
    def share_source(self) -> ShareSource:
        command = ("bash", "-c", CODEX_SESSION, "codex-session")
        return ShareSource(command, read_codex_session)

    def command(
        self,
        *,
        model: str | None,
        effort: str | None,
        writes_repo: bool,
        prompt: str,
        task: str,
    ) -> tuple[list[str], str]:
        assert model is not None and effort is not None
        # No --ignore-user-config: the same file holds the login of the sbx proxy.
        # Not --ephemeral: only the session file has the used shares.
        command = ["codex", "exec", "--json"]
        command += ["--dangerously-bypass-approvals-and-sandbox", "--model", model]
        command += ["-c", f'model_reasoning_effort="{effort}"']
        if not writes_repo:
            # This role can check a branch of another agent. Without the option Codex
            # loads AGENTS.md from that branch by itself. A role that writes must follow
            # this file, so it loads it.
            command += ["-c", "project_doc_max_bytes=0"]
        # The search runs at OpenAI, so the network rules of the sandbox do not stop it.
        command += ["-c", 'web_search="disabled"']
        # The kit adds this MCP server to ~/.codex/config.toml.
        command += ["-c", "mcp_servers.mcp-gateway.enabled=false", "-"]
        return command, f"{prompt.strip()}\n\n{task}"

    def read_log(self, text: str, ended_at: datetime) -> Outcome:
        return read_codex_log(text, ended_at)

    def has_finished(self, text: str) -> bool:
        return _codex_has_finished(text)


class Shell:
    """A command without an LLM: no effort, no prompt, no events and no limit."""

    efforts: frozenset[str] = frozenset()
    variables: Mapping[str, str] = {}
    share_source = None

    def command(
        self,
        *,
        model: str | None,
        effort: str | None,
        writes_repo: bool,
        prompt: str,
        task: str,
    ) -> tuple[list[str], str]:
        return ["bash", "-s"], task

    def read_log(self, text: str, ended_at: datetime) -> Outcome:
        return Outcome("ok", text[-2000:].strip())

    def has_finished(self, text: str) -> bool:
        # A command has no last message: only its exit code tells that it ended.
        return False


AGENTS: dict[str, Agent] = {"claude": Claude(), "codex": Codex(), "shell": Shell()}
# Every sandbox gets the variables of all agents.
VARIABLES = {k: v for agent in AGENTS.values() for k, v in agent.variables.items()}


def read_result(agent: Agent, code: int, text: str, ended_at: datetime) -> Outcome:
    """Read the result of a command that ran to its end, from its exit code and its
    log. A good log does not make up for a bad exit code."""
    outcome = agent.read_log(text, ended_at)
    if code == 0:
        return outcome
    status = "failed" if outcome.status == "ok" else outcome.status
    summary = f"exit code {code}\n{outcome.summary}"
    return replace(outcome, status=status, summary=summary)


def finished_outcome(agent: Agent, text: str, ended_at: datetime) -> Outcome | None:
    """The result if the log proves it without an exit code, else None."""
    if not agent.has_finished(text):
        return None
    outcome = agent.read_log(text, ended_at)
    return outcome if outcome.status == "ok" else None


def read_claude_log(text: str) -> Outcome:
    """Read the stream-json output of Claude Code."""
    result: dict[str, Any] | None = None
    limit: dict[str, Any] = {}
    for event in _events(text):
        match event:
            case {"type": "rate_limit_event", "rate_limit_info": dict(info)}:
                limit = info
            case {"type": "result"}:
                result = event
    shares, resets = _windows(limit.get("unifiedWindows"))
    tokens = _dict(_dict(result).get("usage"))
    usage = Usage(
        cost_usd=_number(_dict(result).get("total_cost_usd")),
        input_tokens=_sum(
            tokens.get("input_tokens"),
            tokens.get("cache_creation_input_tokens"),
            tokens.get("cache_read_input_tokens"),
        ),
        output_tokens=_sum(tokens.get("output_tokens")),
        limits=shares,
        limit_resets=resets,
    )
    if result is None:
        outcome = _no_result(text, usage)
        if limit.get("status") == "rejected":
            # The limit can stop the agent before it writes a result.
            resets_at = _time(limit.get("resetsAt"))
            return replace(outcome, status="limit", resets_at=resets_at)
        return outcome
    errors = result.get("errors")
    summary = _text(result.get("result"))
    if not summary and isinstance(errors, list):
        summary = "\n".join(map(_text, errors))
    is_error = result.get("is_error")
    # An API error still has the subtype "success". Only is_error tells the truth.
    if is_error is False:
        return Outcome("ok", summary, usage=usage)
    hit = re.search(r"You've hit your .{1,20} limit", summary)
    if hit or limit.get("status") == "rejected":
        return Outcome("limit", summary, _time(limit.get("resetsAt")), usage)
    return Outcome("error" if is_error is True else "failed", summary, usage=usage)


def _claude_has_finished(text: str) -> bool:
    finished = False
    for event in _events(text):
        match event:
            case {"type": "assistant"}:
                # Newer work, and it has no result yet.
                finished = False
            case {"type": "result", "is_error": False, "result": str(answer)}:
                finished = bool(answer.strip())
            case {"type": "result"}:
                finished = False
    return finished


def _windows(value: Any) -> Windows:
    """The used share and the time of the reset of each limit window. A window
    without a share is left out, a time that cannot be read too."""
    shares: dict[str, float] = {}
    resets: dict[str, datetime] = {}
    for key, window in _dict(value).items():
        name = _text(key)
        share = _number(_dict(window).get("utilization"))
        if share is None:
            continue
        shares[name] = share
        if reset := _time(_dict(window).get("resetsAt")):
            resets[name] = reset
    return shares, resets


def read_codex_log(text: str, ended_at: datetime) -> Outcome:
    """Read the JSON lines of `codex exec --json`."""
    message = last_error = ""
    failure: str | None = None
    tokens: dict[str, Any] | None = None
    for event in _events(text):
        match event:
            case {"type": "item.completed", "item": {"type": "agent_message"} as item}:
                message = _text(item.get("text"))
            case {"type": "turn.completed"}:
                tokens = _dict(event.get("usage"))
            case {"type": "turn.failed"}:
                failure = _text(_dict(event.get("error")).get("message"))
            case {"type": "error"}:
                # Codex can go on after it, for example after a reconnect.
                last_error = _text(event.get("message"))
    usage = Usage(
        cost_usd=None,
        input_tokens=_sum(_dict(tokens).get("input_tokens")),
        output_tokens=_sum(_dict(tokens).get("output_tokens")),
        limits={},
    )
    if failure is None and tokens is not None:
        return Outcome("ok", message, usage=usage)
    reasons = [failure or "", last_error if tokens is None else ""]
    for reason in reasons:
        if CODEX_LIMIT.search(reason):
            resets_at = _codex_reset(reason, ended_at)
            return Outcome("limit", reason, resets_at, usage)
    if failure is None:
        return _no_result(text, usage)
    return Outcome("error", failure or last_error, usage=usage)


def _codex_has_finished(text: str) -> bool:
    # read_codex_log() keeps a message of an earlier turn. Here only the last message
    # of a turn that completed counts.
    message = answer = ""
    for event in _events(text):
        match event:
            case {"type": "turn.started"}:
                message = answer = ""
            case {"type": "item.completed", "item": {"type": "agent_message"} as item}:
                message, answer = _text(item.get("text")), ""
            case {"type": "turn.completed"}:
                message, answer = "", message
            case {"type": "turn.failed"}:
                return False
    return bool(answer.strip())


def read_codex_session(text: str, ended_at: datetime) -> Windows:
    """Read the used shares and the reset times from lines of a session file of
    Codex. The last report counts, also for a window that it does not have."""
    report: dict[str, Any] = {}
    for line in _objects(text):
        match line.get("payload"):
            case {
                "type": "token_count",
                "rate_limits": {"limit_id": "codex"} as limits,
            }:
                report = limits
    shares: dict[str, float] = {}
    resets: dict[str, datetime] = {}
    for slot in ("primary", "secondary"):
        window = _dict(report.get(slot))
        name = CODEX_WINDOWS.get(_number(window.get("window_minutes")))
        percent = _number(window.get("used_percent"))
        if name is None or percent is None or not 0 <= percent <= 100:
            continue
        shares[name] = percent / 100
        reset = _time(window.get("resets_at"))
        if reset and reset - ended_at <= CODEX_LONGEST_WAIT:
            resets[name] = reset
    return shares, resets


def _codex_reset(reason: str, ended_at: datetime) -> datetime | None:
    """The time of the reset that a limit message of Codex names, in UTC. The text
    has a local time without a zone. None if it names no clear time in the future."""
    found = CODEX_RESET.fullmatch(reason)
    if found is None:
        return None
    month, day, ending, year, hour, minute, half = found.groups()
    if day and ending != _ordinal_ending(int(day)):
        return None
    clock = time(int(hour) % 12 + (12 if half == "PM" else 0), int(minute))
    try:
        if month:
            of_reset = date(int(year), MONTHS.index(month) + 1, int(day))
        else:
            # A time that is over is not moved to the next day.
            of_reset = ended_at.astimezone().date()
        reset = _only_instant(datetime.combine(of_reset, clock))
    except ValueError, OverflowError, OSError:
        return None
    if reset is None or not timedelta() < reset - ended_at <= CODEX_LONGEST_WAIT:
        return None
    return reset


def _ordinal_ending(day: int) -> str:
    if day % 100 in (11, 12, 13):
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


def _only_instant(local: datetime) -> datetime | None:
    """The UTC time of a local time of the host. None if a change of the clock skips
    or repeats this local time."""
    first, second = (local.replace(fold=fold).astimezone(UTC) for fold in (0, 1))
    return first if first == second else None


def _no_result(text: str, usage: Usage) -> Outcome:
    # Without one event the agent never started: no login, a bad option, no binary.
    status: Status = "failed" if any(_events(text)) else "error"
    summary = f"the agent gave no result\n{text[-2000:]}".strip()
    return Outcome(status, summary, usage=usage)


# The log comes from a sandbox. A field can be missing or have any type.


def _events(text: str) -> Iterator[dict[str, Any]]:
    return (event for event in _objects(text) if "type" in event)


def _objects(text: str) -> Iterator[dict[str, Any]]:
    """The lines that are a JSON object."""
    # Not splitlines(): JSON can have U+2028 inside a string.
    for line in text.split("\n"):
        try:
            value = json.loads(line)
        except ValueError, RecursionError:
            continue
        if isinstance(value, dict):
            yield value


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    # JSON can have half of a surrogate pair. Such a text cannot be saved as UTF-8.
    return value.encode(errors="replace").decode()


def _number(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _sum(*counts: Any) -> int | None:
    if all(type(count) is int and count >= 0 for count in counts):
        total: int = sum(counts)
        return total
    return None


def _time(value: Any) -> datetime | None:
    """Convert seconds since 1970."""
    seconds = _number(value)
    if seconds is None:
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except OverflowError, ValueError, OSError:
        return None
