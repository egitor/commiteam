# 0004. Host checks agent commits

Status: accepted.

## Decision

The host verifies that the result preserves the base history and that each new commit changes only allowed paths and leaves only plain files at those paths. Append-only files may only gain complete lines at the end, and roles with an output limit must stay within it across the run. A violation rejects the run before it gets a result branch. The platform enforces these generic rules and the project tests its own data formats.

## Options

- Ask the agent to follow its write rules (retrospective).
- Rely on filesystem limits inside the sandbox (retrospective).
- Check the entire new commit history on the host (chosen).

## Reasons

- An agent commits in its own clone, so the host must verify what crosses that boundary. [Vision, principles 2 and 3](../VISION.md#3-principles)
- A file that is removed or reverted in a later commit can still be read from history.
- Generic rules work across projects without putting project formats in the platform.
