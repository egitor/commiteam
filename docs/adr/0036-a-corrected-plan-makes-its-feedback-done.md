# 0036. A corrected plan makes its feedback done

Status: accepted.

Source: the task of the maintainer "Do not carry out a finished comment about a plan again".

## Decision

Agents get all rounds of feedback, also those that a plan already has worked in. Such a round is done, and the input says so.

- A ready specification or design makes all rounds done that its run got, if one of them is a comment on a specification or a design. Answers and feedback about a PR alone make nothing done. A comment is on a plan if a text is saved at its start step or later, whichever roles are configured.
- A round is done only while a text that made it done is saved. The queue keeps the number of rounds with each text, and rounds are only added at the end, so one number for each text is enough.
- The directions of done rounds are not carried out again. On the points that a done round is about, the present plan counts more than the round and the task. The design also counts more than the specification where a done round changed it.
- A done round gives the plan no priority on other points. Agents write the plan, and it can be wrong.
- A direction of a done round about something that the plan does not mention still applies and counts more than the task. Of two such directions that conflict, the later one counts.
- Open rounds count more than the task, the plan and the done rounds. Of two open rounds that conflict, the later one counts.
- The engineer and the reviewer get the same rules. There is no single order of the task, the plan and the rounds.

## Options

For a `retry` or `answer` that drops a text which has rounds worked in:

- The rounds of the dropped text are open again (chosen).
- The rounds stay done, and the remaining plan counts. A correction can then get lost with the dropped text.
- The rounds stay done, and the agents get the dropped text as history. A second try would not start from zero.

## Reasons

- A comment names a place in the text that it is about. In the corrected text, the same words can name another place.
- The words of the maintainer must not get lost together with the text that contained them.
- A number with each text needs no change where a text is dropped.

## Limits

The maintainer accepts these:

- After a text is dropped, an open comment on it can be applied to the wrong point of the next text.
- If a planner understands a comment wrongly, the later agents follow the corrected text. Without `approve_plan`, nobody may notice it before the merge.
- A model can misread the input. Which point a round is about is its judgement.
- A done comment can name only a place, for example "Remove point 3.". A later agent does not see the old text. If the task asks for the removed part, the agent can follow the task there.
- A correction that finished before this decision stays open until the next ready text.
