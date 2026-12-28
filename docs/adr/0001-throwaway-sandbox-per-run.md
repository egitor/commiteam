# 0001. Throwaway sandbox per run

Status: accepted.

## Decision

Each `run(role, task)` starts a new sandbox from a clean clone of the base ref. The clone is outside the owner's working folder. The host removes the sandbox and its temporary Git remote even when a run fails, and retries failed cleanup before the next run.

## Options

- Keep a sandbox per role with a single login.
- Give the sandbox the owner's working folder (retrospective).
- Start from a clean clone in a throwaway sandbox (chosen).

## Reasons

- The host login works in fresh sandboxes. [ADR 0006](0006-credentials-stay-on-the-host.md)
- A clean clone keeps the owner's local files out of the sandbox.
- Each run starts without files or settings left by a previous run.
