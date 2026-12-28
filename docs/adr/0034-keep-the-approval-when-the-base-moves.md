# 0034. Keep the approval when the base moves without a conflict

Status: accepted.

Source: the task of the maintainer "Keep the approval when main moves without a conflict".

## Decision

A review approves a commit. The approval also counts for a later commit of the branch, if only clean merges of the base are between them. A clean merge is one of the platform, without a conflict in git. After the check passes on such a commit, no review runs, and the platform publishes it. This also holds after the base moved several times.

- Each new commit needs its own passed run of the current check command.
- A conflict ends the approval, also if the engineer keeps the merge result. So does a commit of an agent, for example after a failed check or after `send-back`.
- The newest review on the way back decides. A refusal or a run without a clear answer is not replaced by an older approval.
- A review that `retry` or `answer` drops counts no more ([ADR 0027](0027-owner-restarts-the-check-or-the-review.md)).
- The limits of the automatic merge stay. A PR that waits for the maintainer keeps waiting.
- The description of the PR names the reviewed commit and the checked one, and says that the review was made before the move. The warning about one vendor follows the kept approval ([ADR 0025](0025-same-vendor-with-a-warning.md)).

The queue saves nothing new. The approval is read from the recorded merges, the commits of the platform and the review runs.

## Options

- Review each merge result again (the rule before this decision).
- Keep the approval of the earlier commit (chosen).
- Save a copy of the approval for the new commit. It needs a new format of the queue, or it records a review that did not happen.

## Reasons

- The second review costs the most. From 2026-12-22 to 2026-12-27, the base moved under approved work 21 times. In 13 cases there was no conflict and the check passed. The review approved all 13, and it took 20 minutes of agent work and $4.31.
- In 3 cases there was no conflict, but the check failed. So the check stays.

## Limits

- Two changes can be right alone and wrong together. If git and the check do not notice this, no review looks at it before the merge. The maintainer accepts this.
- A task can stop in the check and wait for the maintainer. If a command then runs the check again, the earlier approval does not count, and a review runs. The maintainer accepts this: it is rare, costs one short review and loses no work.
  - Without an open PR, a plain `retry`, `retry --from check` and `answer --from check` do this. A plain `answer` is refused, because no role reads it at the check.
  - With an open PR, `retry` and `answer` are refused. `send-back` gives the work to the engineer, and a new commit of an agent needs a review.
- If only the check command changes, and the base did not move after the review, the check and the review run again.
- If an older queue does not show the way back to the reviewed commit, the earlier approval does not count, and a review runs. If the queue also does not show who wrote the branch, for example without the record of a merge, the task stops and waits for the maintainer.
