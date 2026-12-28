"""The text of the command `show`: everything the queue has about one task. No input
and no output.

A terminal shows the end of a long output, so the commands come last. Every line of a
text of the maintainer, of an agent or of a note has a mark, so that no text can look
like a heading or a command.
"""

import re
import unicodedata
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from commiteam.orchestrator.conflicts import conflict_closed
from commiteam.orchestrator.correction import goes_on_at, lost_text, pending
from commiteam.orchestrator.digest import SENT_BACK, WINDOWS
from commiteam.orchestrator.evidence import passed_run
from commiteam.orchestrator.next_commands import next_steps
from commiteam.orchestrator.reason import FullReason, ReasonKind, full_reason
from commiteam.orchestrator.reserve import Hold, hold_text
from commiteam.orchestrator.restart import Facts
from commiteam.orchestrator.store import (
    ACTIVE,
    FINISHED,
    Run,
    SavedTask,
    State,
    Task,
)
from commiteam.orchestrator.text import _number, _quote, paused_until
from commiteam.runner.artifact import Artifact
from commiteam.runner.config import Workflow

WAITS_TURN = "waits for its turn"
# Without it, a saved text would look like the corrected one.
EARLIER_TEXT = "earlier text, waits for its correction"
MAY_CHANGE_PROTECTED = "may change protected files"
# The runner keeps the last 2000 characters of a log and then removes the blank ones at
# the end. So a cut log is often a little shorter than that.
LOG_KEPT = 2000
LOG_CAN_BE_CUT = 1900
# The forms in which the runner saves the end of a log (agents.py, sbx.py).
_LOG_END = re.compile(
    r"(?:exit code -?[0-9]+\n)?(?:the agent gave no result|sbx exec failed)\n(.*)",
    re.DOTALL,
)
_LINE_ENDS = re.compile("\r\n|[\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]")
# These change the order in which a terminal shows the characters.
_BIDI = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def task_text(
    saved: SavedTask,
    workflow: Workflow,
    state_dir: Path,
    now: datetime,
    *,
    full: bool,
    wait: Hold | None = None,
    roles_unusable: bool = False,
) -> str:
    task = saved.task
    sections = [
        _head(task, now, wait),
        f"## Text of the task\n{_marked(task.text)}",
        _plan(task, full, workflow),
        _history(saved.runs),
        _waiting(saved, state_dir),
        _next(saved, workflow, now, wait, roles_unusable),
    ]
    return "\n\n".join(sections)


def clean(text: str) -> str:
    """The text without any control character but line ends and tabs."""
    return "".join(
        char
        for char in _LINE_ENDS.sub("\n", text)
        if char in "\n\t"
        or (unicodedata.category(char) not in ("Cc", "Cs") and char not in _BIDI)
    )


def queue_mark(task: Task) -> str | None:
    """What the task waits for in the queue, if it does."""
    if task.waits_for is not None:
        return f"waits for task {task.waits_for}"
    return WAITS_TURN if task.waits_turn else None


def _value(text: str) -> str:
    """A value on a line of the platform."""
    return clean(text).replace("\n", " ")


def _marked(text: str) -> str:
    # Cleaned first, so that every line end that is left gets its mark.
    return _quote(clean(text))


def _head(task: Task, now: datetime, wait: Hold | None) -> str:
    lines = [f"Task {task.id}: {_value(task.title)}", f"State: {task.state}"]
    if task.issue is not None:
        lines.append(f"Issue: #{task.issue}")
    if task.branch is not None:
        commit = f" at {_value(task.head_sha[:12])}" if task.head_sha else ""
        lines.append(f"Branch: {_value(task.branch)}{commit}")
    if task.pull is not None:
        lines.append(f"PR: #{task.pull}")
    # A finished task can still have its pause and the mark of a send-back saved.
    if task.state not in FINISHED:
        lines += _queue_lines(task, now, wait)
    return "\n".join(lines)


def _queue_lines(task: Task, now: datetime, wait: Hold | None) -> list[str]:
    """What `status` tells about the place of an unfinished task in the queue."""
    lines = []
    # Only a step of the loop can wait for another task, its turn or the subscription.
    active = task.state in ACTIVE
    if active and (mark := queue_mark(task)):
        lines.append(f"Queue: {mark}")
    # The update of a waiting PR can pause too.
    paused = active or task.state == "waits_merge"
    if paused and task.not_before and task.not_before > now:
        lines.append(f"Queue: {paused_until(task.not_before)}")
    if active and wait:
        lines.append(f"Queue: {hold_text(wait)}")
    if task.owner_feedback is not None:
        lines.append(f"Queue: {SENT_BACK}")
    if task.allow_protected:
        lines.append(f"Permission: {MAY_CHANGE_PROTECTED}")
    return lines


def _plan(task: Task, full: bool, workflow: Workflow) -> str:
    texts: tuple[tuple[State, str, str | None], ...] = (
        ("analyze", "Specification (analyst)", task.spec),
        ("design", "Design (architect)", task.design),
    )
    marked = [
        (name, text, _text_mark(task, step, workflow)) for step, name, text in texts
    ]
    if full:
        return "\n\n".join(_full_text(name, text, mark) for name, text, mark in marked)
    lines = [_text_line(name, text, mark) for name, text, mark in marked]
    if task.spec or task.design:
        lines.append(f"`show {task.id} --full` prints them.")
    return "\n".join(["## Specification and design", *lines])


def _text_mark(task: Task, step: State, workflow: Workflow) -> str | None:
    """What the maintainer must know about a saved text that is not the final one."""
    if goes_on_at(task) == step and (lost := lost_text(task, step, workflow)):
        return f"will be dropped, no {lost.role} is configured"
    return EARLIER_TEXT if pending(task) == step else None


def _full_text(name: str, text: str | None, mark: str | None) -> str:
    lines = [f"## {name}"]
    if mark:
        lines.append(mark.capitalize())
    lines.append(_marked(text) if text else "none")
    return "\n".join(lines)


def _text_line(name: str, text: str | None, mark: str | None) -> str:
    size = f"{_number(len(text))} characters" if text else "none"
    return f"{name}: {size}, {mark}" if mark else f"{name}: {size}"


def _history(runs: Sequence[Run]) -> str:
    lines = ["## History", *map(_run_line, runs)]
    if not runs:
        lines.append("No runs are saved.")
    if any(run.artifact.usage and run.artifact.usage.cost_usd for run in runs):
        lines.append("The cost is an estimate at API prices.")
    return "\n".join(lines)


def _run_line(run: Run) -> str:
    artifact = run.artifact
    # A shell command has no model, so nothing is unknown about its tokens.
    shell = run.step == "check" or artifact.agent == "shell"
    model = "no model"
    if not shell:
        model = (
            f"model {_value(artifact.model or 'unknown')}, "
            f"effort {_value(artifact.effort or 'unknown')}"
        )
    duration = timedelta(seconds=round(artifact.duration_s))
    parts = [
        _value(run.step),
        _value(artifact.role),
        model,
        artifact.status,
        f"time {duration}",
    ]
    if not shell:
        parts += _used(run)
    return " | ".join(parts)


def _used(run: Run) -> list[str]:
    usage = run.artifact.usage
    tokens_in = usage.input_tokens if usage else None
    tokens_out = usage.output_tokens if usage else None
    parts = [
        f"input tokens {_number(tokens_in)}, output tokens {_number(tokens_out)}",
        f"cost {_cost(usage.cost_usd if usage else None)}",
    ]
    if usage and usage.limits:
        shares = (
            f"{_value(WINDOWS.get(window, window))} {share:.0%}"
            for window, share in sorted(usage.limits.items())
        )
        parts.append(f"limits {', '.join(shares)}")
    return parts


def _cost(usd: float | None) -> str:
    if usd is None:
        return "unknown"
    # Rounded to 0.00, a small cost would look like no cost.
    if 0 < usd < 0.005:
        return "less than 0.01 USD"
    return f"{usd:.2f} USD"


def _waiting(saved: SavedTask, state_dir: Path) -> str:
    task = saved.task
    reason = full_reason(task, saved.runs)
    lines = ["## What waits for the maintainer"]
    if task.state == "waits_merge":
        lines.append(f"PR #{task.pull} waits for a merge.")
    elif task.state != "needs_owner":
        lines.append("Nothing waits for the maintainer.")
        if reason:
            lines.append("The last saved reason or note:")
    elif not reason:
        lines.append("The task needs a decision, but the queue has no reason.")
    if reason:
        lines += _reason_lines(reason, state_dir)
    if warning := task.merge_warning:
        lines += ["Warning of the platform:", _marked(warning)]
    return "\n".join(lines)


def _reason_lines(reason: FullReason, state_dir: Path) -> list[str]:
    lines = []
    if reason.before:
        lines += ["Platform:", _marked(reason.before)]
    if reason.finding:
        lines += [
            "What the platform says about the result of the engineer:",
            _marked(reason.finding.rstrip()),
        ]
        if reason.finding.rstrip().endswith("…"):
            lines.append("The platform cut this list. The full list was not saved.")
    lines += [_author(reason), _marked(reason.text)]
    if reason.run:
        lines += _log_lines(reason.kind, reason.run.artifact, state_dir)
    if reason.cut:
        lines.append("The platform cut this text. The full text was not saved.")
    return lines


def _log_lines(kind: ReasonKind, run: Artifact, state_dir: Path) -> list[str]:
    """What to say about the log behind the text of a run."""
    log = state_dir / "tasks" / run.task_id / "agent.log"
    full_log = f"The full log: {_value(str(log))}"
    # The text is a sentence of the platform, not output, so no part of it is missing.
    if kind == "check" and run.status == "timeout":
        return [full_log]
    if kind == "check":
        return [
            "This is only the end of the output: the queue keeps at most 2000 "
            "characters of it.",
            full_log,
        ]
    if kind == "summary" and _start_can_be_missing(run):
        return [
            "The start of the log can be missing: the queue keeps at most its last "
            f"{LOG_KEPT} characters.",
            full_log,
        ]
    return []


def _start_can_be_missing(run: Artifact) -> bool:
    """The summary is the end of a log, and its length is that of a cut one."""
    # The summary of a good run is the answer of the agent, whatever its words are.
    if run.status == "ok":
        return False
    log = _LOG_END.fullmatch(run.summary)
    # A longer part is no cut log: it is a message of the agent with the same words.
    return log is not None and LOG_CAN_BE_CUT <= len(log[1]) <= LOG_KEPT


def _author(reason: FullReason) -> str:
    """The heading of the text: who wrote it."""
    headings = {
        "questions": "Questions of the analyst (agent):",
        "problems": "Problems that the architect (agent) found in the specification:",
        "findings": "Findings of the reviewer (agent):",
        "markers": "Files that still have conflict markers (platform):",
        "note": "Reason (platform, can quote an agent):",
    }
    if reason.run is None:
        return headings[reason.kind]
    artifact = reason.run.artifact
    role = f"role {_value(artifact.role)}, status {artifact.status}"
    if reason.kind == "check" and artifact.status == "timeout":
        return f"The time limit ended the check ({role}). Message of the platform:"
    if reason.kind == "check":
        return f"The check failed ({role}). Output of the command:"
    if reason.kind != "summary":
        return headings[reason.kind]
    lead = {"limit": "Subscription limit", "error": "Failure"}.get(
        artifact.status, "No clear result"
    )
    return (
        f"{lead} ({role}). The saved summary, it can have words of the platform and "
        "of the agent:"
    )


def _next(
    saved: SavedTask,
    workflow: Workflow,
    now: datetime,
    wait: Hold | None,
    roles_unusable: bool,
) -> str:
    task = saved.task
    checks = [run for run in saved.runs if run.step == "check"]
    current = [run.artifact for run in checks if run.artifact.task_id in saved.current]
    facts = Facts(
        passed=passed_run(current, task, workflow.check_command) is not None,
        open_conflict=not conflict_closed(task, [run.artifact for run in checks]),
        reviewer=workflow.reviewer is not None,
    )
    remark, steps = next_steps(task, facts, workflow, now, wait, roles_unusable)
    lines = ["## What you can do next", *([remark] if remark else [])]
    lines += [
        f"  {step.command}  # {step.effect}" if step.command else step.effect
        for step in steps
    ]
    return "\n".join(lines)
