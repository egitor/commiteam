# 0030. A command of the owner tells them that the platform waits

Status: accepted.

Source: the task of the owner "Run a command of the owner when the platform needs them".

## Decision

The first notification channel is an optional command that the configuration names. The loop runs it on the host and gives it the text on stdin. Which events send a message and what the text can contain is in [Vision, section 4.7](../VISION.md#47-tasks-notifications-and-the-digest).

- The channel is a narrow interface, [`notify.py`](../../src/commiteam/orchestrator/notify.py). The command is its one adapter.
- The loop also sends one message when it starts to wait because of the configuration ([ADR 0032](0032-wait-while-the-configuration-is-wrong.md)). It goes to the command of the last configuration that could be read.
- The message about a task goes out after the new state is saved. A command that fails or takes more than 30 seconds changes nothing: the loop writes a warning and goes on.
- The timeline says if a PR waits again only because the base branch moved. The queue saves nothing about messages.

## Options

- Apprise now. It supports many services, but it is a new dependency, and the platform must then hold the credentials of each channel.
- A command of the owner.
- Save in the queue which messages were sent, and send a lost one later. This changes the format of the queue.

## Reasons

- A command is enough for the start. The owner chooses the channel, for example `curl` to a phone, and the platform needs no new dependency.
- `status` shows the truth, so a lost message only costs time.

## Limits

- A message can get lost: the loop crashes between the save and the command, the process is killed, or the channel does not work. There is no second try.
- After a new start, no message tells about tasks that waited already.
- A file that an editor saves half finished can cause a message about the configuration, although the next save is correct.
- If the loop cannot read its configuration at the start, no message goes out.
- A stop that the owner caused sends no message: a cancelled task, a closed PR, a PR merged into another branch, Ctrl-C.
- The loop stands still while the command runs.
- A command that is stopped after 30 seconds may have sent the text already. Processes that it started can go on.
