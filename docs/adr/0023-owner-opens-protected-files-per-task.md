# 0023. The owner opens protected files for one task and merges the result

Status: accepted.

## Decision

The control configuration divides the paths of a project into open and protected ones. The author can change protected files only in a task for which the owner gave the permission. The host checks every commit against the zones. The host merges a PR only if every changed file is open. The files of the specification and the design that the platform itself writes do not count, if they have exactly its texts ([ADR 0029](0029-the-platform-writes-the-spec-folder.md)). In every other case the PR waits for the owner, even after a passed check and an approval. A short list of files is always closed in host code, and the configuration cannot open them.

## Options

- Keep protected files closed for every role. The owner makes such changes without the platform.
- Use a second author role with a wider write zone.
- Let the reviewer or the permission of the task decide who merges.
- Give the permission per task and decide the merge from the changed files (chosen).

## Reasons

- Closed files block whole tasks of the plan.
- A second role repeats the list of paths. It also opens the files for every task that uses the role.
- A role or a text can be wrong or misled. The list of changed files comes from git on the host. [Vision, principles 2 and 3](../VISION.md#3-principles)
- A task can have the permission and not use it. Then nothing protected changed, and the usual rules are enough.
- The always closed files are the rules that agents work by, the CI, and the dependencies that need a new sandbox image. A mistake in the configuration must not open them. [ADR 0003](0003-strict-role-files.md) sets host ceilings in code for the same reason.

## Limits

- The zones protect paths, not behavior. If a protected file moves to a path in the open zone, the owner must add the new path to the configuration.
- The warning describes the target branch at the moment of publishing. The branch can change while the PR waits for the owner. The loop then puts a new commit in the PR, with a new check and a new warning ([ADR 0021](0021-carry-finished-work-onto-a-moved-base.md)). It does this only when no other task is in work, so the warning can be old for some time. The sandbox and escape tests count only for the commit on which they ran.
- A change of a protected file can weaken the check that then passes. So the check and the review of such a PR are only help for the owner.
- The sandbox and escape tests on the host run the new code outside a sandbox. The owner reads the change first.
