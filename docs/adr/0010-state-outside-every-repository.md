# 0010. State outside every repository

Status: accepted.

## Decision

Keep the queue, artifacts, logs and digests in a host state folder outside every repository. The runner rejects mounts that overlap it. If a step needs earlier results, the host passes only the relevant task data.

## Options

- Keep state in the project repository (retrospective).
- Keep state in the platform repository (retrospective).
- Keep state outside all repositories on the host (chosen).

## Reasons

- State survives sandbox removal and stays out of project clones and commits.
- The host controls access to the run records that it relies on. [Vision, section 4.1](../VISION.md#41-parts)
