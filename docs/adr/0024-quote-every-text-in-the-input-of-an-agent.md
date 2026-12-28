# 0024. Quote every text in the input of an agent

Status: accepted.

## Decision

In the input that the loop builds for an agent, a line without `> ` is from the platform. Every text from anybody else gets `> ` before each line. The text keeps all its characters, also its line breaks of any kind. This also covers the task and the words of the owner. The line or heading above a quote says whose text it is. The loop quotes when it builds the input, not when it saves the task. A report about a failed attempt also quotes its sources inside, when it is made.

## Options

- Code fences that are longer than any fence in the text.
- Tags with a random id around each text.
- One JSON object.
- A quote mark before every line (chosen).

## Reasons

- Agents trust the words of the owner most. A heading in a specification or in the output of a command must not look like them.
- A quote has no end mark that a text could imitate, and a heading inside it is visibly part of the quote.
- A fence is safe for a parser, but a model must count backticks, and a heading inside still starts a line.
- Random tags make the input differ on each run, and headings inside still look real.
- Long texts are hard to read in JSON.
- Old queues need no new store format, and a repeated step builds the same input.

## Limits

- An agent that copies code from a quoted text must leave the marks out. An unusual line break, such as U+2028 inside a string in code, has a mark after it too.
- A report that was saved before this decision is one quote. The sentences of the platform and the output inside it are not apart.
- The note in an owner round is one text of the platform and the agents. It is marked as not from the owner.
- An old task text with answers in it stays one task text. The loop does not guess owner rounds in it.
- This rule is for the input of an agent. It does not control what a tool shows the agent inside its sandbox.
