"""The answers of the agents and their parsing."""

import json
import re
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from commiteam.orchestrator.text import _list, _one_line
from commiteam.runner.artifact import Artifact

# The runner starts the summary with this line if a run has only empty commits.
EMPTY_COMMIT = "The commits change nothing.\n"
# Unicode counts these fillers as letters, but nobody can see them.
BLANK_LETTERS = "\u115f\u1160\u3164\uffa0"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Finding(_Strict):
    file: str
    problem: str


class Verdict(_Strict):
    verdict: Literal["approve", "request_changes"]
    findings: list[Finding]
    summary: str

    @model_validator(mode="after")
    def _check_findings(self) -> Self:
        if (self.verdict == "approve") == bool(self.findings):
            raise ValueError("the verdict contradicts the findings")
        return self


def _finding_lines(findings: list[Finding]) -> str:
    return "\n".join(f"- {f.file}: {f.problem}" for f in findings)


class Analysis(_Strict):
    """The answer of the analyst."""

    status: Literal["ready", "questions"]
    spec: str
    # May be missing: only a "ready" answer is valid with an empty list.
    questions: list[str] = []

    @model_validator(mode="after")
    def _check_parts(self) -> Self:
        _check_answer(self.status == "ready", self.spec, self.questions)
        return self


class Design(_Strict):
    """The answer of the architect."""

    status: Literal["ready", "bad_spec"]
    design: str
    # May be missing: only a "ready" answer is valid with an empty list.
    problems: list[str] = []

    @model_validator(mode="after")
    def _check_parts(self) -> Self:
        _check_answer(self.status == "ready", self.design, self.problems)
        return self


class KeptConflict(_Strict):
    conflict: int
    reason: str

    @model_validator(mode="after")
    def _check_reason(self) -> Self:
        if not any(
            char.isalnum() and char not in BLANK_LETTERS for char in self.reason
        ):
            raise ValueError("the reason has no words")
        return self


class KeptMerge(_Strict):
    """The answer of the engineer who keeps the result of a merge as it is."""

    decision: Literal["keep_merge_result"]
    reasons: list[KeptConflict]


def _check_answer(ready: bool, text: str, items: list[str]) -> None:
    good = _one_line(text) and not items if ready else _list(items) and not text
    if not good:
        raise ValueError("the status contradicts the rest of the answer")


def parse_answer[T: _Strict](kind: type[T], text: str) -> T | None:
    """Return None for a text that is not exactly one clear answer.

    The analyst and the architect may write words before the object. The other roles
    may not, so that a quoted "approve" can never merge a change.
    """
    try:
        answer = json.loads(_answer_text(kind, text), object_pairs_hook=_no_duplicates)
        # JSON can have half of a surrogate pair. Such a text cannot be saved as UTF-8.
        json.dumps(answer, ensure_ascii=False).encode()
        return kind.model_validate(answer)
    except ValueError, RecursionError:
        return None


def _answer_text(kind: type[_Strict], text: str) -> str:
    """The part of a message that must be the object. Raise ValueError without one."""
    if fence := re.fullmatch(r"\s*```json\s*\n(.*)\n\s*```\s*", text, re.DOTALL):
        return fence[1]
    # Every other kind is strict.
    if kind in (Analysis, Design):
        # Only the first "{": a search for a later one could take a quoted example.
        return text[text.index("{") :]
    return text


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # Normally the last key wins, so two opposite verdicts would look like one.
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a key comes twice")
    return dict(pairs)


def _answer[T: _Strict](kind: type[T], artifact: Artifact) -> T | None:
    return parse_answer(kind, artifact.summary) if artifact.status == "ok" else None


def _kept_reasons(artifact: Artifact, count: int) -> tuple[str, ...] | None:
    """The reasons in the order of the conflicts. None if one of them is missing."""
    answer = parse_answer(KeptMerge, artifact.summary.removeprefix(EMPTY_COMMIT))
    if answer is None:
        return None
    kept = sorted(answer.reasons, key=lambda entry: entry.conflict)
    if [entry.conflict for entry in kept] != list(range(1, count + 1)):
        return None
    return tuple(entry.reason for entry in kept)
