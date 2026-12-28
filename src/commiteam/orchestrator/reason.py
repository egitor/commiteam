"""Why a task stopped: the sentences that the loop saves as the note, and the way back
from a saved note to its full text. No input and no output.

The queue does not say which run a note is from. So the sentences are built again from
each saved run, and only an equal one proves the run.
"""

import re
from collections.abc import Sequence
from itertools import takewhile
from typing import Literal, NamedTuple

from commiteam.orchestrator.answers import (
    Analysis,
    Design,
    Finding,
    Verdict,
    _answer,
    _finding_lines,
)
from commiteam.orchestrator.restart import CLOSED_PULL
from commiteam.orchestrator.store import Run, Task
from commiteam.orchestrator.text import NOTE_LENGTH, _list, _one_line, _short
from commiteam.runner.artifact import Artifact

MERGE_WAITED = "Before the merge, it waited for a decision: "
# The list of broken rules after these words is cut inside a longer note.
BROKEN_RULES = "for its changes: "
MARKERS_FEEDBACK = (
    "These files still have conflict markers of the merge. In a "
    "conflicting path, a new line like `=======` counts as one:\n"
)
_NO_ATTEMPTS = re.compile(r"No attempts left \([0-9]+ of [0-9]+\)\. The last reason: ")
_NO_RESULT = re.compile(r"The author gave no result \(([a-z]+)\): ")
# So much of a summary shows where it starts in a note.
_SUMMARY_START = 80

ReasonKind = Literal[
    "questions", "problems", "findings", "summary", "check", "markers", "note"
]


def limit_reason(summary: str) -> str:
    return f"Subscription limit: {summary}"


def failure_reason(text: str) -> str:
    return f"Failure: {text}"


def no_answer_reason(who: str, artifact: Artifact) -> str:
    return f"No clear answer from {who} ({artifact.status}): {artifact.summary}"


def questions_reason(questions: list[str]) -> str:
    return f"Questions from the analyst:\n{_list(questions)}"


def bad_spec_reason(problems: list[str]) -> str:
    return f"Problems that the architect found in the specification:\n{_list(problems)}"


def plan_waits_note(spec: str | None) -> str:
    texts = "the specification and the design" if spec else "the design"
    return f"The plan waits for approval: {texts}."


def no_result_reason(status: str, finding: str, summary: str) -> str:
    """finding: what the platform itself says about the result."""
    return f"The author gave no result ({status}): {finding}{summary}"


def no_result_feedback(status: str, finding: str) -> str:
    """The start of what the next engineer reads. The quoted summary comes after it."""
    return f"The last attempt gave no result ({status}):\n{finding}"


def markers_reason(files: list[str]) -> str:
    return f"These files still have conflict markers: {', '.join(files)}"


def check_reason(status: str, summary: str) -> str:
    # The last lines of the output say more than the first ones.
    return f"The check failed ({status}): {summary[-NOTE_LENGTH // 2 :]}"


def review_reason(findings: list[Finding]) -> str:
    return f"The reviewer asks for changes: {_finding_lines(findings)}"


def no_attempts_note(attempt: int, most: int, short_reason: str) -> str:
    return f"No attempts left ({attempt} of {most}). The last reason: {short_reason}"


class FullReason(NamedTuple):
    # Facts of the platform that stand before the reason, for example a closed PR.
    before: str
    # The full text, or the saved note if no run has the text.
    text: str
    # The run that the reason is from.
    run: Run | None
    # What the platform says about a run of the engineer.
    finding: str
    kind: ReasonKind
    # The platform cut the text, and the queue has no full one.
    cut: bool


class _Candidate(NamedTuple):
    """The reason that a run gives, and the text of the run behind it."""

    reason: str
    kind: ReasonKind
    text: str


def full_reason(task: Task, runs: Sequence[Run]) -> FullReason | None:
    """The note of the task with its full text. None without a note.

    runs: all runs of the task in the order in which they were saved.
    """
    if not task.note:
        return None
    before, rest = _split_facts(task.state, task.note)
    for run in reversed(runs):
        if found := _from_run(run, rest, task.feedback):
            return found._replace(before=before)
    if files := _marked_files(rest, task.feedback):
        return FullReason(before, _list(files), None, "", "markers", False)
    return FullReason(before, rest, None, "", "note", _is_cut(rest))


def _split_facts(state: str, note: str) -> tuple[str, str]:
    """The facts that the platform put before the reason, and the reason."""
    at = 0
    if state == "merged" and (merge := note.find(MERGE_WAITED)) >= 0:
        at = merge + len(MERGE_WAITED)
    closed = CLOSED_PULL.match(note, at)
    # Without an older reason, the sentence about the PR is the reason itself.
    if closed and note[closed.end() :].startswith(" "):
        at = closed.end() + 1
    if attempts := _NO_ATTEMPTS.match(note, at):
        at = attempts.end()
    return note[:at].rstrip(), note[at:]


def _is_saved(reason: str, note: str) -> bool:
    return note in (reason, _short(reason))


def _from_run(run: Run, note: str, feedback: str | None) -> FullReason | None:
    status = run.artifact.status
    if run.step == "implement" and status not in ("limit", "error"):
        return _from_engineer(run, note, feedback)
    candidate = _candidate(run.step, run.artifact)
    if candidate is None or not _is_saved(candidate.reason, note):
        return None
    return FullReason("", candidate.text, run, "", candidate.kind, False)


def _candidate(step: str, run: Artifact) -> _Candidate | None:
    """The reason that the loop saves for this run, if it can stop the task."""
    if run.status == "limit":
        return _Candidate(limit_reason(run.summary), "summary", run.summary)
    if run.status == "error":
        return _Candidate(failure_reason(run.summary), "summary", run.summary)
    if step == "analyze":
        return _analysis_candidate(run)
    if step == "design":
        return _design_candidate(run)
    if step == "review":
        return _review_candidate(run)
    if step == "check" and run.status != "ok":
        reason = check_reason(run.status, run.summary)
        return _Candidate(reason, "check", run.summary)
    return None


def _no_answer_candidate(who: str, run: Artifact) -> _Candidate:
    return _Candidate(no_answer_reason(who, run), "summary", run.summary)


def _analysis_candidate(run: Artifact) -> _Candidate | None:
    answer = _answer(Analysis, run)
    if answer is None:
        return _no_answer_candidate("the analyst", run)
    if answer.status == "ready":
        return None
    reason = questions_reason(answer.questions)
    return _Candidate(reason, "questions", _list(answer.questions))


def _design_candidate(run: Artifact) -> _Candidate | None:
    answer = _answer(Design, run)
    if answer is None:
        return _no_answer_candidate("the architect", run)
    if answer.status == "ready":
        return None
    reason = bad_spec_reason(answer.problems)
    return _Candidate(reason, "problems", _list(answer.problems))


def _review_candidate(run: Artifact) -> _Candidate | None:
    verdict = _answer(Verdict, run)
    if verdict is None:
        return _no_answer_candidate("the reviewer", run)
    if verdict.verdict == "approve":
        return None
    reason = review_reason(verdict.findings)
    return _Candidate(reason, "findings", _finding_lines(verdict.findings))


def _from_engineer(run: Run, note: str, feedback: str | None) -> FullReason | None:
    header = _NO_RESULT.match(note)
    # A run that ended well is saved as failed if the platform refused its result.
    if header is None or run.artifact.status not in (header[1], "ok"):
        return None
    status, summary = header[1], run.artifact.summary
    for finding in _findings(status, note[header.end() :], summary, feedback):
        if _is_saved(no_result_reason(status, finding, summary), note):
            return FullReason("", summary, run, finding, "summary", False)
    return None


def _findings(status: str, body: str, summary: str, feedback: str | None) -> list[str]:
    """What the platform can have said about the result, the best source first."""
    findings = []
    heading = no_result_feedback(status, "")
    text = f"\n{feedback or ''}"
    if (at := text.rfind(f"\n{heading}")) >= 0:
        lines = text[at + 1 + len(heading) :].splitlines(keepends=True)
        unquoted = takewhile(lambda line: not line.startswith("> "), lines)
        findings.append("".join(unquoted))
    # A closed PR drops the feedback. The note still has the words before the summary.
    start = _one_line(summary)[:_SUMMARY_START]
    if start and (at := body.find(start)) >= 0:
        findings.append(body[:at])
    return [*findings, ""]


def _marked_files(note: str, feedback: str | None) -> list[str]:
    """The files of a stop before the check. No run has them, the feedback does."""
    if not feedback or not feedback.startswith(MARKERS_FEEDBACK):
        return []
    lines = feedback.removeprefix(MARKERS_FEEDBACK).split("\n")
    files = [line.removeprefix("- ") for line in takewhile(bool, lines)]
    return files if _is_saved(markers_reason(files), note) else []


def _is_cut(note: str) -> bool:
    """Exactly what _short makes: a text of an agent that ends with … is not cut."""
    return any(
        text.splitlines() == [text]
        and text.endswith("…")
        and len(text) in (NOTE_LENGTH, NOTE_LENGTH + 1)
        for text in (note, note.partition(BROKEN_RULES)[2])
    )
