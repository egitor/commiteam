# 0022. Record the timeline of each task

Status: accepted.

## Decision

The host appends a row to the timeline in the state store at each task boundary.
Each row marks the end of one interval and the start of the next. It records
the new state and the cause of the change, with a note and retry time when
available. The task update, its run record and the timeline change are saved
in the same transaction. Earlier queues keep their
saved data, and their unrecorded history is shown as unknown.

Use `uv run python -m commiteam.orchestrator --config CONFIG timeline ID` to read
a task's history locally, including finished tasks. Times are in UTC. An
interval ends at the next recorded boundary. The retry deadline of a pause
and its actual end are shown separately.

## Options

- Update each interval row when it ends.
- Append to a separate log file.
- Append boundary rows to the state store (chosen).

## Reasons

- The row order preserves the order of changes that share a time.
- Saving boundaries in the queue keeps the history and the current state in sync.
- Queue time, pauses, and owner waits can be measured separately from work.

## Limits

The work end time is unknown when a visit is cancelled or interrupted before
its result is saved. The run record keeps the time of each saved run. Restoring
the copy made during the upgrade loses changes made after that copy.
