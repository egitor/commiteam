# 0009. Deterministic state machine

Status: accepted.

## Decision

Host code moves tasks through fixed steps in a SQLite queue. It starts agents through `run(role, task)` and passes artifacts between steps. It saves the run record and the task transition in one transaction. If the process stops mid-step, the saved state is enough to start that step again.

## Options

- Let a coordinating agent choose the next action (retrospective).
- Use a workflow framework such as LangGraph or Temporal (retrospective).
- Use a small state machine backed by SQLite (chosen).

## Reasons

- Workflow changes follow the same rules even when model output varies. [Vision, principles 3 and 5](../VISION.md#3-principles)
- A restart can use the saved evidence for completed steps.
- The current workflow is simple enough to run without a framework. [Vision, section 4.1](../VISION.md#41-parts)
