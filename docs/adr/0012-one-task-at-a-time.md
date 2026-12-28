# 0012. One task at a time

Status: accepted.

## Decision

A lock allows one sandbox run at a time per state folder. The task in work keeps its turn, even during a pause, until it is merged, cancelled or waits for the owner. Next come the tasks the owner returned with `send-back`, `retry`, `answer` or `approve` ([ADR 0035](0035-the-owner-approves-the-plan.md)), in the order the owner returned them. An analysis restart with no saved base counts as new. New tasks come last.

A task that the owner added with `add --after ID` comes after the task ID. It is not taken until that task is merged into the base branch, and it does not block other tasks meanwhile. Then it takes its turn as a new task, by its number. If the task ID is cancelled, or its PR was merged into another branch, the later task waits for the owner: `retry` or `answer` starts it without the earlier one.

The loop fetches the latest base into its own local branch, leaving the owner's working files and branches alone.

## Options

- Work on several tasks in parallel.
- Finish or hand off the started task before taking a new one (chosen).

## Reasons

- One active sandbox fits the host's memory budget.
- Tasks in the loop do not compete to merge into the same base. [Vision, section 4.1](../VISION.md#41-parts)
