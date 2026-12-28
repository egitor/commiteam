# 0015. Agent answers as one JSON object

Status: accepted.

## Decision

The host asks the analyst, architect and reviewer for one JSON object per answer and checks it against the role's schema. It accepts the same object inside a single JSON code block. An invalid answer counts as a failed attempt and cannot give approval.

The analyst and the architect may also write words before the object. The host uses such a message if everything from the first `{` to the end is exactly one valid answer. With the status `ready`, the list `questions` of the analyst or `problems` of the architect may be missing and counts as empty.

The reviewer stays strict: the object is alone or alone in one JSON code block, and all fields are required. A quoted "approve" must never merge a change. The answer of an engineer who keeps the result of a merge ([ADR 0021](0021-carry-finished-work-onto-a-moved-base.md)) is read in the same strict way.

## Known limits

- An answer of the analyst or the architect with words after the object, or with words before a code block that holds it, is refused and the step runs again.
- If the message of the analyst or the architect ends with an example object that is a valid answer, the host takes it. The review of the code still comes after it.

## Options

- Read free text and look for keywords (retrospective).
- Accept a bare JSON object only (retrospective).
- Validate a single object and accept one JSON code block around it (chosen).
- Accept words before the object of the analyst and the architect, and nothing after it (chosen).
- Tell a marked example from an answer anywhere in the message: there is always one more way to mark an example.

## Reasons

- A schema gives the state machine a clear result to act on. [Vision, principle 3](../VISION.md#3-principles)
- Models often add a code block. The allowed wrapper leaves the content and its validation the same.
- Agents sometimes write a sentence before a complete answer, or leave out an empty list. To drop such an answer costs a whole run.
