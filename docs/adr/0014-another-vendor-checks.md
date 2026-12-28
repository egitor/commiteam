# 0014. Another vendor checks

Status: superseded by [0025](0025-same-vendor-with-a-warning.md).

## Decision

The author and reviewer use different vendors, as do the analyst and architect when both roles are set. The host checks the configured pairs at startup and compares the checker with the recorded authors before and after a checking run. It verifies the recorded reviewer again before automatic merge. [ADR 0017](0017-publish-only-the-proven-commit.md)

## Options

- Leave vendor independence to the configuration (retrospective).
- Validate vendor pairs at startup only (retrospective).
- Validate the pairs and check the vendors in the run records (chosen).

## Reasons

- Different vendors are more likely to catch different errors. [Vision, principle 7](../VISION.md#3-principles)
- A change of roles between steps can make a pair that was valid at startup invalid for earlier work.
