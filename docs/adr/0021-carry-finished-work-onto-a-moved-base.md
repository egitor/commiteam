# 0021. Carry finished work onto a moved base

Status: accepted, in part superseded by [0034](0034-keep-the-approval-when-the-base-moves.md).

## Decision

When the base advances, the host merges it into the saved work on a new local branch. A clean merge goes straight to the check and review. A conflict goes to the engineer with the merged tree, the affected paths, the messages of git and the changes from both sides. The check starts only when the conflict markers are gone. The base move itself uses no failed attempt.

The host updates an open PR by fast-forward after fresh validation, including a PR waiting for a human merge. The same PR stays in place, and the platform owns its description ([ADR 0028](0028-the-platform-owns-the-pr-description.md)). A human merge requirement still applies. [ADR 0017](0017-publish-only-the-proven-commit.md) governs automatic merges.

The engineer resolves a conflict with a normal commit. If the result of the merge is already right, the engineer makes one empty commit and answers with one JSON object ([ADR 0015](0015-agent-answers-as-one-json-object.md)) that gives a reason for every conflicting path. The merge commit of the host then goes to the check and the review, and no attempt is used. An empty commit without this answer is a failed attempt, and so is an answer while a conflict marker is left. The reviewer and the PR get the conflict, the decision and the reasons, and also each later commit with its explanation, because it can change the decision. The next engineer gets the same report, for example after the review rejects a kept result.

## Options

- Start again from the new base.
- Ask the owner to decide each time the base moves.
- Rebase the work on the host.
- Ask the engineer to merge the base inside the sandbox.
- Merge the base on the host and ask the engineer to resolve conflicts when needed (chosen).

## Reasons

- Clean merges save engineer runs. Real conflicts start from the earlier work with upstream changes already applied where they fit.
- A host merge keeps the engineer commits tied to their run records. It also lets the existing PR branch move forward without a rewrite.
- The runner gives the engineer one branch. Applying the upstream changes on the host keeps them separate from the engineer changes that the runner checks against the role's write rules.

## Limits

The host needs Git 2.38 or later for `git merge-tree --write-tree`. It saves the conflict markers in a local commit so the engineer can start from that tree. The owner decides if the base was deleted or rewritten, if the base already has the whole change and a PR remains open, or if the merge would put the work into a file that the task may not change ([ADR 0023](0023-owner-opens-protected-files-per-task.md)). Git writes no markers for some conflicts, for example when one side deletes a file or the file is binary. There only the check and the review can find a wrong resolution. The same is true for a separator line like `=======` that stays alone in the file, if one side of the merge has the same line. Some conflicts are in no file: when the base splits a folder into several ones, git names only the old folder. The engineer then decides about this folder. The platform checks that every path has a reason, but it cannot judge the reason. Two conflicts can be on one path, for example `file location` and `add/add`: the answer needs only one reason for both. If `main` moves again without a conflict and the engineer then changes an earlier decision, the report still shows the old reason, and the new one is missing there and in the timeline. The merge race described in [ADR 0017](0017-publish-only-the-proven-commit.md#limits) still applies.
