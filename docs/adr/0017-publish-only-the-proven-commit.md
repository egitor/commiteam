# 0017. Publish only the commit backed by run records

Status: accepted, in part superseded by [0021](0021-carry-finished-work-onto-a-moved-base.md) and [0034](0034-keep-the-approval-when-the-base-moves.md).

## Decision

For project PRs, the host finds any open PR for the task branch before pushing the exact commit that passed the current check command. Automatic squash merge requires independent approval of that commit and uses it as the expected head. The host reads the remote base directly. [ADR 0021](0021-carry-finished-work-onto-a-moved-base.md) covers base advances. Unexpected branch changes go to the owner, and without a reviewer the PR waits for the owner. [Vision, section 4.4](../VISION.md#44-repository-rules)

## Options

- Trust the current branch and the base shown on the PR (retrospective).
- Infer who checked the work from the current configuration (retrospective).
- Use recorded check and review results, verify the live refs and merge with the expected head (chosen).

## Reasons

- A branch can move and roles can change after a check. The run records tie the evidence to a commit.
- GitHub's PR base commit can be stale. Reading the branch directly detects moves before the final merge request.
- Finding an existing PR lets a retry continue after a crash without opening a second PR.

## Limits

GitHub checks the expected head during the merge. The base can still move between its last check and the merge request.
