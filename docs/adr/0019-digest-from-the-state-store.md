# 0019. Digest from the state store

Status: accepted.

## Decision

Host code builds the digest from the task and run records in the state store. The digest uses the stored results and usage figures. [Vision, section 4.7](../VISION.md#47-tasks-notifications-and-the-digest)

## Options

- Ask a model to summarise the runs (retrospective).
- Generate the digest with host code (chosen).

## Reasons

- The owner gets counts and usage figures drawn from the actual records. [Vision, principle 3](../VISION.md#3-principles)
- Reporting stays available when the subscription limit is exhausted.
