# 0002. Network closed by default

Status: accepted.

## Decision

The host sets a default deny policy and grants each role's extra network access to its own sandbox. The sandbox configuration blocks any vendor kit hosts that the role does not need. Shell roles can use a separate sandbox configuration. Codex web search is disabled because it runs outside the sandbox network.

## Options

- Use one global allowlist for all sandboxes.
- Deny by default and allow only the hosts each sandbox needs (chosen).

## Reasons

- A host needed for one role stays closed to other roles. [Vision, principle 1](../VISION.md#3-principles)
- A kit update can change its own network access, so the policy needs checks against the actual sandbox. [ADR 0008](0008-escape-tests-prove-isolation.md)
