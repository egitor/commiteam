"""Which messages of an agent are an answer."""

import json
from typing import Any

import pytest

from commiteam.orchestrator.answers import Analysis, Design, KeptMerge, parse_answer

type Kind = type[Analysis | Design]

KINDS: list[Kind] = [Analysis, Design]
# The names of the text, of the list and of the status that needs the list.
NAMES: dict[Kind, tuple[str, str, str]] = {
    Analysis: ("spec", "questions", "questions"),
    Design: ("design", "problems", "bad_spec"),
}


def ready(kind: Kind) -> dict[str, Any]:
    text, items, _ = NAMES[kind]
    return {"status": "ready", text: "Zero is valid.", items: []}


def refusal(kind: Kind) -> dict[str, Any]:
    """An answer that asks questions or refuses the specification."""
    text, items, status = NAMES[kind]
    return {"status": status, text: "", items: ["Which zero?"]}


def without(answer: dict[str, Any], key: str) -> str:
    return json.dumps({name: value for name, value in answer.items() if name != key})


@pytest.mark.parametrize(
    "words",
    ["Here it is: ", "All checked.\n\n- [a.py] is fine.\n\n", "```json\n"],
    ids=["sentence", "lines", "open-fence"],
)
@pytest.mark.parametrize("answer", [ready, refusal])
@pytest.mark.parametrize("kind", KINDS)
def test_words_before_the_object(kind: Kind, answer: Any, words: str) -> None:
    text = json.dumps(answer(kind))
    alone = parse_answer(kind, text)
    assert alone is not None
    assert parse_answer(kind, f"{words}{text}\n") == alone


@pytest.mark.parametrize(
    "form",
    ["{}", "```json\n{}\n```", "Here it is: {}"],
    ids=["bare", "block", "sentence"],
)
@pytest.mark.parametrize("kind", KINDS)
def test_ready_without_the_empty_list(kind: Kind, form: str) -> None:
    text = without(ready(kind), NAMES[kind][1])
    answer = parse_answer(kind, form.format(text))
    assert answer == kind.model_validate(ready(kind))


@pytest.mark.parametrize("words", ["", "Here it is: "], ids=["bare", "sentence"])
@pytest.mark.parametrize("kind", KINDS)
def test_other_missing_field(kind: Kind, words: str) -> None:
    text, items, _ = NAMES[kind]
    faults = [
        without(refusal(kind), items),
        without(ready(kind), "status"),
        without(ready(kind), text),
        without(refusal(kind), text),
    ]
    for fault in faults:
        assert parse_answer(kind, f"{words}{fault}") is None, fault


@pytest.mark.parametrize(
    "form",
    [
        "{} Done.",
        "{}\n{}",
        "The path is /tasks/{{id}}. {}",
        "Here it is:\n```json\n{}\n```",
        "[{}]",
        "No object.",
    ],
    ids=["words-after", "two", "brace-before", "block-after-words", "list", "none"],
)
@pytest.mark.parametrize("kind", KINDS)
def test_more_than_words_before(kind: Kind, form: str) -> None:
    text = json.dumps(ready(kind))
    assert parse_answer(kind, form.format(text, text)) is None


@pytest.mark.parametrize("kind", KINDS)
def test_brace_in_the_text_of_the_answer(kind: Kind) -> None:
    text = NAMES[kind][0]
    answer = ready(kind) | {text: "Keep {id}."}
    assert parse_answer(kind, f"Done. {json.dumps(answer)}") is not None


def test_kept_merge_has_no_words_before() -> None:
    text = json.dumps({"decision": "keep_merge_result", "reasons": []})
    assert parse_answer(KeptMerge, text) is not None
    assert parse_answer(KeptMerge, f"Here it is: {text}") is None
