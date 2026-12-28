# 0018. Spec and design before code

Status: accepted.

## Decision

Analysis and design come before implementation for every task by default. Small tasks get short answers, and the configuration can skip either role explicitly. An unclear task waits for the owner's answers and returns to analysis before coding. Planning and implementation have separate attempt counts. [Vision, section 4.2](../VISION.md#42-workflows)

## Options

- Have the engineer work out the design alone (retrospective).
- Use analysis and design only for large tasks (retrospective).
- Use both steps for all tasks unless the owner skips them in the configuration (chosen).

## Reasons

- The architect can find gaps in the spec before the engineer acts on it. [ADR 0025](0025-same-vendor-with-a-warning.md)
- A short plan keeps small tasks on the same path without a separate judgment about size.
- Fixing the spec should leave the engineer's attempt budget available for coding.
