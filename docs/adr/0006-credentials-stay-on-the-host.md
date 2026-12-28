# 0006. Credentials stay on the host

Status: accepted.

## Decision

The host proxy holds the subscription credentials and gives sandboxed agents a stub. Host SSH agent forwarding stays disabled. The orchestrator gets the project GitHub token from a configured host command and passes it to Git in the process environment. Its GitHub client uses REST through the Python standard library.

## Options

- Keep the subscription login in a long-lived sandbox.
- Hold the subscription login in the host proxy (chosen).
- Use the GitHub CLI and its separate login.
- Read the GitHub token from a file (retrospective).
- Retrieve the token with a host command and call GitHub directly (chosen).

## Reasons

- A GitHub token with branch write access can also merge on an unprotected repository. [Vision, section 4.4](../VISION.md#44-repository-rules)
- A host command lets the owner change secret stores without changing the orchestrator.
- The process environment keeps the token out of Git command arguments, which can appear in errors and logs.
