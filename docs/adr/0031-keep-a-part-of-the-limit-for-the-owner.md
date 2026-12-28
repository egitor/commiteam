# 0031. The platform keeps a part of the subscription limit for the owner

Status: accepted.

Source: the task of the owner "Keep a part of the subscription limit for the owner".

## Decision

The optional key `reserve` of the configuration has, for the 5-hour window and for the week, a used share and a time before the reset. A step with an agent waits while the last saved report of a window of this agent has reached the share, and the reset is further away than the time.

- The rule and its texts are in [`reserve.py`](../../src/commiteam/orchestrator/reserve.py). The loop, `status`, the digest and `show` compute the wait again each time. Nothing of it is saved, so changed values count at the next look at the queue.
- A step that would end without an agent does not wait, also not for a question to the owner ([`early_end.py`](../../src/commiteam/orchestrator/early_end.py)). A check and a publishing never wait.
- The waiting task keeps its turn, as after a real limit ([ADR 0012](0012-one-task-at-a-time.md)). The pause after a real limit ([ADR 0011](0011-pause-at-limits-and-errors.md)) has its own rules, also for its end, and this rule applies in addition.
- Each wait is one event of the timeline ([ADR 0022](0022-record-the-timeline-of-each-task.md)): a limit pause without a time for a retry. So the queue needs no new format, and an older version can read it.
- Claude reports the shares in its output, Codex in the session file of the run ([`agents.py`](../../src/commiteam/runner/agents.py)). The same rule holds for both, each by its own reports. A window holds nothing back if no saved report has its share, or if its last saved report has a reset that is unknown or over.

## Options

- Save the start time of the wait in the pause of the task. Changed values would then not end the wait.
- A new cause in the timeline. An older version of the platform could not read it.
- Compute the wait from the saved runs each time.

## Reasons

- The owner can go on at once by a change of one file, without a restart or a command.
- The saved runs already have the shares and the reset times, so there is no new state that could be wrong.

## Limits

- For each agent and window the platform knows only the share of the last saved report. This report can be older than the last run of the agent. One more run can start, and one run can go over the value. The same holds after a run that a crash lost.
- An agent in the sandbox can change the session file of Codex, so a share of Codex can be wrong. A reset of this file counts only up to 8 days after the end of the run, and the owner can remove the values.
- The shares of a Codex run are unknown after the time limit, when the sandbox does not answer, when the session file cannot be read, when the last report line is longer than 1,000,000 bytes, or when Codex changes the form of the file. Then the run adds no report, and an older report of the window stays.
- If the real share fell meanwhile, for example with a new subscription or an early reset, the platform still waits by the old report. The owner can remove the values.
- While one task waits, the whole queue waits, with the week for days. Open PRs are watched, but not updated to a moved base.
- `status`, the digest and `show` do not read the repository. Until the next look of the loop they can show a wait for a step that ends with a question at once.
- During a real pause the loop does not check the repository. It reads the roles of the workflow ([ADR 0011](0011-pause-at-limits-and-errors.md)). With roles that cannot be used, the loop says nothing about the wait and waits for the correction ([ADR 0032](0032-wait-while-the-configuration-is-wrong.md)).
- During a wait the older note of the task stays, for example the one of the last real limit.
