# 0011. Pause at limits and environment errors

Status: accepted.

## Decision

A subscription limit or environment error pauses the step without using a task attempt. The step starts again at the known reset time or after 30 minutes if there is no usable reset time.

Claude gives the reset time as a number. Codex names it only in the text of its limit message, in two forms that are clear: `try again at 8:30 AM`, which means the day on which the run ended, and `try again at Dec 29th, 2026 1:32 PM`. A time counts only if the message starts with `You've hit your usage limit`, with a straight or a curved apostrophe, and ends with `try again at` and one of these two forms. A full stop and blank characters can follow. The text between is not checked. The platform reads the time in the local time of the host. The wait is 30 minutes for every other message, for a time that is already over or that a clock change skips or repeats, and for a time more than 8 days after the end of the run.

A pause for a limit also ends at the next look at the queue when the role of the step has another agent or model than the run that hit the limit ([`limit_pause.py`](../../src/commiteam/orchestrator/limit_pause.py)). No command and no restart is needed. A limit of the new agent or model gives a new pause.

The pause keeps its time in all other cases:

- The change is only to the prompt, effort, time limit, name of the role, or to another role.
- The role was removed or cannot be read.
- The record of the run does not prove a change, because it does not name the agent or the model.
- The pause is for an environment error.

The rules for the pairs of roles and the wait for the part of the limit that is kept for the owner ([ADR 0031](0031-keep-a-part-of-the-limit-for-the-owner.md)) apply to the new agent as to any other.

The wait while the configuration is wrong is not a pause and changes no task ([ADR 0032](0032-wait-while-the-configuration-is-wrong.md)).

`sbx exec` can fail after the agent wrote its complete last message. This is not an environment error if the branch can still be read from the sandbox: the result is then judged as after a normal end, with all its checks. This holds for every role, also for a role that only reads. Without the branch the step pauses.

## Options

- Fail the task and wait for the owner (retrospective).
- Retry immediately (retrospective).
- Pause and resume the same step (chosen).

## Reasons

- A limit or environment error says little about whether the task can succeed.
- Waiting avoids repeated calls while the subscription window is still closed. A fallback wait also covers vendors that give no usable reset time. [Vision, section 2](../VISION.md#2-scope)
- A wrong text of Codex must not stop the queue for long, so its time has an upper bound.
- One fixed form of the message is used, not a search for words that make a time unclear: one more such text can always be invented.
- The limit of one vendor or model says nothing about another one. So the owner can go on with another one when a limit is used up.

## Limits

- The text of Codex has no time zone. If the sandbox has another zone than the host, the pause can be wrong by some hours.
- It has no seconds, so one try can come some seconds too early. Then the step pauses again.
- If Codex changes the start or the end of the message, the wait is 30 minutes.
- A message with this start and this end, but with another meaning between them, can give a wrong pause of at most 8 days.
- Two models of one vendor can share a limit. Then one more short run ends with the same limit.
- If the owner changes the role back after the pause ended, the step runs once and can pause again.

Real limits of Codex were seen, but not the form with a date.
