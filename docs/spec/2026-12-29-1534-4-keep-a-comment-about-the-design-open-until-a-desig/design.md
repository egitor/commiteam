<!-- fmt: off -->

## Known limits

- An answer to a question of the analyst stays open until a design is ready. The task accepts it: "An answer to a question of the analyst stays open until a design is ready, although the specification has it already."
- An answer given while a correction of the specification already waits has no mark, also with `--from analyze`. It can stay open next to a done round 1. The task accepts it: "has no mark of its own in the queue. It may stay open until a design is ready."
- A plain `answer ID` that goes on at the analyst, for example after the last refusal of the architect, also has no mark and stays open. This touches "A comment about the specification is an answer that starts the task again at the analyst while a specification or a design is saved." The sentence stays true: the platform says "starts again" only for an explicit start (`--from`, or a plan that waits for approval) and "goes on" for a plain answer. The words stay in every input as open and count, so nothing is lost.
- Answers and PR feedback without any comment on a plan stay open after a ready design. This touches "A ready design makes all rounds done that its run got, as today." It stays true because "as today" includes the condition "if one of them is a comment on a plan (ADR 0036)", which the task quotes.
- Without an architect, a comment about a design stays open for the engineer and the reviewer. The task accepts it: "Without an architect, the rounds that are not about the specification stay open for the engineer and the reviewer."
- For a specification saved before this change, a comment about the design that it had made done becomes open at once. The task says of such texts "the input may stay as it is today", which allows this and does not forbid it. The words are only kept open longer, which is the aim of the task.
- A model can misread the priorities. The task accepts it: "A model can misread the input. The tests check only the input."

## Approach

The queue already has all facts. `spec_rounds` and `design_rounds` say how many rounds the run of each text got, and `OwnerFeedback.corrects` says which round is a comment about the specification (`"analyze"`). So only the calculation of the done rounds changes, from a number to a set:

- Done through the design: `number <= design_rounds`, while a design is saved.
- Done through the specification: `number <= spec_rounds` and `entry.corrects == "analyze"`, while a specification is saved.
- The done rounds are the union of both.

No change of the queue format, of `machine.py`, of the commands or of the marks. Dropping a text still needs no reset. Alternative: save a list of round numbers with each text. Rejected: it needs a new format and holds nothing new.

Then the rules in the input are reworded, because an open round can now stand before a done one.

## Files to change

**`src/commiteam/orchestrator/correction.py`**
- `done_rounds(task: Task) -> frozenset[int]`: the numbers of the done rounds, from 1, by the rule above. An empty set means that nothing is done, so the existing checks `if done_rounds(task)` keep working.
- `covered_rounds(task) -> int` keeps its code. Change its docstring: it is how many rounds the run of a ready text got, or 0 without a comment on a plan, and `done_rounds` decides which of them a specification makes done.

**`src/commiteam/orchestrator/store.py`**: only the comment at `spec_rounds` / `design_rounds`. The number says how many rounds the run got. For a specification, only the comments about it count as done.

**`src/commiteam/orchestrator/agent_input.py`**
- `_round_state(number: int, done: frozenset[int]) -> str`: `""` if the set is empty, else `", done"` if the number is in it, else `", open"`.
- `DONE_RULE`, new text. Sentences not named here stay:
  1. Keep the start up to "Do not carry them out again."
  2. Then: "Where two rounds conflict, the later round counts, also if the later one is done and the earlier one is open. Directions of earlier rounds that do not conflict still apply."
  3. "On the points that a done round is about, the present plan counts more than this round and more than the task, unless a later open round says something else."
  4. Keep `{design_first}`, "A done round gives the plan no priority on other points." and "A direction of a done round about something that the plan does not mention still applies, and it counts more than the task."
  5. Last: "Open rounds count more than the task, the plan and the done rounds before them, except where a later round says something else."
  6. Remove the three old sentences that sentence 2 replaces: "Where two such directions conflict...", "Where two open rounds conflict..." and "Directions of earlier open rounds...".
- `_correction_text`: when a round is done, `required` is "the open rounds require by the rules of the feedback above". Without this, the second correction of a specification would tell the analyst to carry out an early open round that a later done round has replaced.
- `_author_text`, send-back: when a round is done, "do what the maintainer asks in the open rounds of the feedback above, by the rules there." The reason is the same, for a task without an architect.
- `OWNER_RULE`, `REVIEW_RULE`, `DESIGN_FIRST` and all texts without a done round stay byte for byte. `DONE_REVIEW_RULE` stays too: it points to the common rules, so the engineer and the reviewer cannot get different ones. Check the code comment above `DONE_RULE`.

**`docs/adr/0036-a-corrected-plan-makes-its-feedback-done.md`**
- Decision: replace the first point with the two rules (specification: only the comments about it; design: all rounds of its run, if one is a comment on a plan). Say why the specification may leave the others out: it does not describe files or code.
- One number for each text is still enough, together with the mark of the round.
- Replace the priority points with the new ones: the later round counts whatever its state, and on the points of a done round the plan counts unless a later open round says something else.
- Add the rejected option "both texts follow the same rule" and its reason: a comment about a design got lost when the design was dropped.
- Add the accepted limits of the task. Name this task as a second source.

**`docs/VISION.md`**, section 4.2: replace the sentence "Feedback that a ready specification or design has worked in is done...". New content: a ready specification makes the comments about it done, a ready design makes all feedback done that its run got if a comment on a plan is among it, and no agent carries done feedback out again. Keep the link to ADR 0036 and leave the details there.

No closed file is needed.

## Data flow

`answer` saves the round with its mark (`comment_mark`, unchanged). The planner runs and `end.move` saves the text together with `covered_rounds(task)` in one update (unchanged). The next step builds its input: `done_rounds(task)` gives the set, and this chooses the rule, the headings, the correction text and the send-back text.

## Errors and edge cases

- A planner fails, asks questions, hits a limit or crashes before the save: no text and no number are saved, so the repeated run gets the same states.
- A crash after the save: the text and its number are in the same update, so the next input is right.
- Feedback added after the run has a higher number than the saved one, so it is open.
- The architect refuses: the design is dropped and its number counts no more. The new specification covers only `analyze` marks. If there are none, the set is empty and the architect gets the old rule and headings without a state.
- Only a design was saved when `answer --from analyze` came: `comment_mark` already gives `analyze`, so the new specification makes the comment done.
- The analyst is removed: the skipped step drops the specification, so its rounds open again.
- There is no new action outside the platform, so nothing new must be saved before a push, a merge or an edit of a PR.

## Tests

`tests/orchestrator/test_correction.py`, plain values:
- Change `test_done_rounds_follow_the_saved_texts` to sets and give it a history with marks. Cases: both texts saved; the design dropped, where only the `analyze` rounds up to `spec_rounds` stay (criterion 8); only a design; no text.
- New cases for a specification: marks `["design", "analyze"]` give {2}; marks `[None, "analyze", "design", None (PR), "analyze"]` give {2, 5}; an `analyze` round after `spec_rounds` stays open; only a `design` mark gives the empty set (criteria 2, 6, 7).
- The test of `covered_rounds` stays.

`tests/test_agent_input.py`, plain values:
- New: a specification with a design comment "Use b.py." and a later `analyze` comment "Drop b.py.", for all four roles. Headings "Round 1 of 2, open" and "Round 2 of 2, done", the words in order, the sentence that the later round counts also if it is done, and no sentence that gives open rounds priority without the exception (criteria 3, 6, 10).
- New: the same with a later third open round. It is open, and the rule for the plan says "unless a later open round says something else" (criterion 9).
- Update the written-out rule in `test_the_plan_has_priority_only_on_the_points_of_done_rounds` and the sentence checked in `test_done_and_open_rounds_reach_every_role`.
- `test_only_present_texts_are_named`: its case with only a specification needs a history with an `analyze` mark, because `MIXED[:2]` has none.
- Update the two tests of the correction and send-back wording. Their cases without a done round stay as they are.
- `test_without_a_done_round_the_input_is_as_before` stays unchanged (criterion 12).

`tests/orchestrator/test_approval.py`, whole loop with the real commands and `approve_plan`:
- New, the example of the task (criterion 1): comment "Use b.py, not a.py.", new design, `answer --from analyze` with "Accept empty input too.", new specification without b.py. The architect gets round 1 open, round 2 done and no old design. After the new design and `approve`, the engineer and the reviewer get both as done with "Do not carry them out again.". In this test, let the architect fail once before its good answer and reopen the store after the specification is saved: both architect inputs are equal (criterion 11).
- New (criterion 3): the same path with "Use b.py." and "Drop b.py.", up to the input of the architect.
- New (criterion 5): remove the analyst, make a design, configure the analyst again, `answer --from analyze`. The architect gets the comment as done and no old design.
- `test_no_finished_comment_is_carried_out_again` covers criterion 4 and stays.
- `test_a_comment_stays_one_when_its_planner_is_removed`: the end changes to the heading "Round 1 of 1" without a state for the engineer and the reviewer (criterion 10). The task replaces the old promise. Rename the test if its name no longer fits.

`tests/orchestrator/test_restart.py`:
- `test_architect_refuses_during_a_correction`: the architect now gets "Round 1 of 1" with the old rule (criterion 2). Go on to the engineer, who gets it as done, so the protection of commit c62f960 against a repeated instruction stays tested.
- `test_next_answer_goes_on_with_the_correction`: the architect gets round 1 done and round 2 open (accepted limit). Go on to the engineer, who gets both as done.
- Update the wording in the second correction of `test_answer_gives_the_architect_its_design`.

Name each changed expectation and its reason in the summary. At the end run `make check` and check the links in the two documents (criterion 13).

## Risks

None that needs a check outside the repository. How well a model follows the new rules is not tested, and the task accepts this.