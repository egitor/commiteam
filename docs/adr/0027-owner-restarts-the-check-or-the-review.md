# 0027. The owner can check or review saved code again, with one attempt left

Status: accepted.

## Decision

`retry` and `answer` accept `--from check` and `--from review` for a task that waits for the owner, has a saved commit and has no PR. The engineer does not run. The commit, the specification and the design stay.

Such a start sets the failed attempts to one less than `max_attempts`. So the existing rule for the last attempt brings a failed check or a refusal of the reviewer back to the owner. No new value is saved, and the queue keeps its format.

The command refuses the start in these cases:

- The review without a passed run of the current check command on this commit.
- A merge of the base with a conflict that still waits for the engineer ([ADR 0021](0021-carry-finished-work-onto-a-moved-base.md)).
- A commit that is left from a PR that was closed without a merge.

The merge rules do not change. The words of the owner are no approval.

## Options

- Save a marker that says that the owner asked for this check or review. It needs a new format of the queue.
- Start with zero failed attempts, as other restarts do. A failure then goes to the engineer, although the owner wants to keep the code.
- Leave one attempt (chosen).

## Limits

- The note can say "No attempts left", although the engineer did not run. `status` and the digest count the unused attempts as failed.
- An unclear answer of the reviewer uses the attempt too.
- If the base moves with a conflict before the PR opens, the engineer gets the task with this one attempt.
- If the owner raises `max_attempts` before the failure, the failure goes to the engineer.
- A closed PR is recognized by the note of the task. A note from a version before this sentence is not recognized. The publish step then finds the closed PR, and the task comes back to the owner.
- After a later `retry` or `answer` without `--from`, all rules are as before.
- A task from a queue that does not record where it stopped can have an open conflict. The refusal then names `retry` without `--from`, and that command answers with the steps that work.
