# 0006. Credentials stay on the host

Status: accepted.

## Decision

The host proxy holds the subscription credentials and gives sandboxed agents a stub. Host SSH agent forwarding stays disabled. The orchestrator gets the token of the project's git host, GitHub or GitLab, from a configured host command and passes it to Git in the process environment. The token goes only to the configured server, and no redirect is followed. Git does not get the variables of the host that would override these rules or write the token into a trace. The clients for both hosts use REST through the Python standard library, without a program such as `gh` or `glab`, which would bring its own settings and login.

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
