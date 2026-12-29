# 0032. The loop waits while the configuration is wrong

Status: accepted.

Source: the task of the owner "Keep the loop running when the configuration is wrong".

## Decision

A mistake in `config.yaml` or in the role files does not end a running loop. The loop waits until the files are correct and then goes on. The start of the loop with wrong files is refused as before.

- **What can be used.** The loop and `status` use one check, [`configuration.py`](../../src/commiteam/orchestrator/configuration.py). The roles of the workflow must also pass the refusals of the runner ([ADR 0005](0005-platform-configuration-and-project-apart.md)), so a lasting mistake is found before a step is dispatched.
- **What waits.** While `config.yaml` is wrong, the loop does nothing: no step, no look at a PR, no digest. While only the roles are wrong, work that needs none goes on: the look at open PRs, the digest and the publication of proven work. Each step with an agent or a check waits, and so does work that must be carried onto a moved base: the loop looks at the base before it starts such a publication. The loop never works with earlier settings.
- **A pause.** While the task whose turn it is has a pause, for a limit or an error, each look at the queue also checks all roles of the workflow. A mistake starts the same wait, with one message and one line in the log. This also holds for a paused publication, which still goes on at its time if it needs no role. The pause keeps its time. After the correction [ADR 0011](0011-pause-at-limits-and-errors.md) decides if the pause ends early.
- **The end of the wait.** The loop reads the files again after 60 seconds at the most. The wait ends when `config.yaml` and all roles of the workflow can be used, also if only one of them was wrong.
- **The message.** One wait sends one message, also if the mistake changes during it ([ADR 0030](0030-a-command-of-the-owner-tells-them-that-the-platform-waits.md)). The log names each new mistake.
- **A step that runs.** It is not stopped, and its result is saved. If `run()` raises an error, the loop reads the files again. If they are wrong now, it waits. If not, the error counts as before.
- **The queue.** The wait is not a pause ([ADR 0011](0011-pause-at-limits-and-errors.md)) and not an attempt. It changes no task, and the queue saves nothing about it.

Another `repo`, `state_dir`, `github` or `gitlab` still ends the loop, also a change from one git host to the other.

## Options

- End the loop, as before.
- Go on with the last correct configuration.
- Wait, and start no step that needs the wrong file (chosen).
- Build a new loop object after an error. This frees the lock of the loop and repeats its start.

## Reasons

- The owner edits the files while the loop works. One wrong value must not stop all work until the owner starts the loop again.
- The owner may have just made the rules for the agents stricter, so the old configuration must not be used.

## Limits

- Approved work is published and merged while only the role files are wrong, because its proof needs no role.
- If a mistake appears after a step was dispatched, or the base moves after a publication has started while the roles are wrong, the timeline keeps this dispatch and later shows `interrupted`.
- If the files are wrong only for a moment while `run()` reads them, the loop can end.
- If the platform cannot save a result at the same moment in which the files are wrong, the loop waits.
- If another correct configuration appears between the check of the loop and the start of `run()`, `run()` uses it.
- While `config.yaml` is wrong, the other commands are refused.
- Nothing is checked while the Mac sleeps or while an agent runs.
- With an empty queue, wrong role files alone start no wait.
