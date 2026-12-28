# 0035. The owner can approve the plan before the code

Status: accepted.

Source: the task of the maintainer "Wait for the approval of the plan before the code".

## Decision

`workflow.approve_plan` says whether a finished design waits for the maintainer before the engineer starts. The key is required, and `true` needs an architect.

- There is one stop, after the design, for the specification and the design together. The task is `needs_owner`, so the message, the other tasks and the time of the wait follow the rules for each such task ([ADR 0012](0012-one-task-at-a-time.md), [ADR 0022](0022-record-the-timeline-of-each-task.md), [ADR 0030](0030-a-command-of-the-owner-tells-them-that-the-platform-waits.md)).
- The queue saves a mark with the design. Only `approve ID` passes a task with this mark on to the engineer. It takes no text, and the architect does not run again.
- While the plan waits, plain `answer` and `retry` mean `--from design` ([ADR 0027](0027-owner-restarts-the-check-or-the-review.md)). A start from a later step is refused. After a comment or a second try, the new design waits again.
- The value that the loop loaded before the run of the architect decides ([ADR 0032](0032-wait-while-the-configuration-is-wrong.md)). A plan that already waits keeps waiting after a change to `false`.
- Returns from the check or the review go to the engineer without a new approval.

## Options

- Two stops, after the specification and after the design. Each task then has two waits.
- `retry` or `answer` approves the plan. A comment with a forgotten option, or a wish for a second try, would start the engineer with a wrong plan.
- An option for one task when it is added. Not asked for now.
- Know the wait by its note or by the timeline. A failed correction saves a design at the same step, so a sentence or a second source would decide about a permission.
- One stop with a saved mark and an own command (chosen).

## Reasons

- The maintainer can read the plan before code and review are paid for.
- A remark for the engineer goes to the architect with `answer`, so it becomes a part of the design and the reviewer sees it.

## Limits

The maintainer accepts these:

- With a wrong specification, one run of the architect is lost.
- The base can move while the plan waits. The engineer starts from the new base, and nobody checks the plan against it.
- A change of the setting does not stop a task that is past the design, or whose architect runs during the change.
- If the maintainer sets `false` and removes the architect while a plan waits, `answer` and `retry` drop the design as for each missing role ([ADR 0018](0018-spec-and-design-before-code.md)), and the engineer can start. `approve` still keeps the design.
