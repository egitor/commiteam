<!-- fmt: off -->

## Known limits

1. After a design or both texts are dropped, a reopened comment such as "Remove point 3." can hit the wrong point of the next text. This touches "No earlier comment is carried out a second time." Accepted by the maintainer in round 1, point 4: "an agent that works after a drop can apply an open comment like 'Remove point 3.' to the wrong point ... Add no code and no warning for it."
2. A planner can misunderstand a comment, and a model can misread the input. Accepted in the task: "the later agents follow the corrected text" and "A model can still misread the input. The tests check only the input."
3. Corrections that finished before this change stay open until the next ready planning text. Accepted: "For corrections that finished before this change, the input may stay as it is today."
4. A plain `answer ID` at a stop that is not a plan waiting for approval, for example after the architect refused the specification too often, does not count as a comment on a plan. If the task has no other plan comment, that round stays open after the next text. The task names the comments it means: "`answer ID --from design` and `answer ID --from analyze` save the comment as a round of feedback" and "`answer ID` on a plan that waits for approval does the same". Round 1, point 2 says: "A task that has answers to questions, but no comment on a specification or a design, gets the same input as before this task." So these sentences stay true. With `--from` the answer counts, and as soon as one plan comment exists, the next ready text makes all received rounds done.
5. `show` and the PR do not say which rounds are done. The task excludes this: "Not in this task: What the PR and `show` say about the rounds of feedback." They claim nothing false.
6. An older platform version refuses the upgraded queue. This is the usual rule for a new format, and the upgrade saves a copy first, so no task or feedback is lost.

## Approach

Save with each planning text how many rounds the run that wrote it covers. Rounds are only appended, so the covered rounds are always the first N, and one number for each text is enough. Compute "done" from the saved texts each time an input is built. A dropped text then stops counting by itself, and no transition or drop needs new code.

Alternative: a done mark on each round. It would need a change at every place that drops a text. Alternative: derive it from the runs. The runs do not record which rounds they got.

## Files to change

**`store.py`**
- `Task`: add `spec_rounds: int = 0` and `design_rounds: int = 0`. Comment: the number of rounds that the saved text has worked in; it counts only while that text is saved.
- `FORMAT` 13 -> 14.
- `_format`: also subtract both new names in `known`, next to `platform_commits` and `plan_ready`. Otherwise old unversioned queues are not recognized.
- Correct the comment of `OwnerFeedback.corrects`: the planning step to which a comment on a saved plan went. It can be set although the role of that step is missing.

**`schema.py`**
- Add both columns to `SCHEMA` as `INTEGER NOT NULL DEFAULT 0`, and at the end of `ADDED_COLUMNS`. Reconstruct nothing for old corrections.

**`correction.py`** (pure functions)
- `comment_mark(task, step, workflow) -> State | None`: the mark for an answer with an explicit start.
  - It returns `request_mark(task, step)` if, among the planning steps from `step` on, at least one has a saved text and at least one has a configured role. Otherwise it returns None.
  - Steps after `design` give None.
  - Leave `request_mark` and `can_correct` as they are.
  - Why it is needed: today the mark is saved only if `can_correct` is true. With no analyst and a waiting design, `answer ID --from analyze` sends the comment to the architect without a mark. The comment would then stay open against the new design.
- `covered_rounds(task) -> int`: `len(task.owner_history)` if any entry has `corrects`, else 0. `task` is the task as the run got it.
- `done_rounds(task) -> int`: the maximum of `spec_rounds` if `spec` is saved and `design_rounds` if `design` is saved, else 0.

**`__main__.py`, `_restart`**
- `corrects = comment_mark(task, step, workflow) if explicit else None`. `chosen_start` already makes a plain answer to a waiting plan explicit. `correct` keeps its present meaning for keeping texts and for the printed message. No command, output or drop changes.

**`machine.py`**
- `_analyze`, ready branch: add `spec_rounds=covered_rounds(task)` to the same `end.move` that saves `spec`.
- `_design`, ready branch: the same with `design_rounds` next to `design`.
- Nothing in the branches for questions, refusal, failure, pause, stop or a missing role.

**`agent_input.py`**
- If `done_rounds(task) == 0`, every text stays byte for byte as today. Keep `OWNER_RULE`, `REVIEW_RULE` and `CORRECTION` unchanged.
- If it is N > 0:
  - Headings: `## Round 1 of 3, done` and `## Round 3 of 3, open, on PR #7`. Notes, words, order and quotes stay.
  - A small pure function builds the rule in place of `OWNER_RULE`. It names only the texts that are present: "the specification", "the design" or "the specification and the design". It says:
    - The maintainer wrote the rounds after the task, the oldest first. The heading of each round says if it is done or open.
    - The directions of done rounds are already worked into the plan, which is the named text or texts above. Do not carry them out again.
    - Where a done round and the present plan differ, the plan counts.
    - A direction of a done round about something that the plan does not mention still applies, and it counts more than the task.
    - Only if both texts are present: if a done round changed the design and the specification still says otherwise, the design counts.
    - Open rounds count more than the task, the plan and the done rounds. Where two open rounds conflict, the later one counts. Directions of earlier open rounds that do not conflict still apply.
    - For directions of done rounds that the plan does not mention, the later round counts too.
  - Review rule in place of `REVIEW_RULE`, with the same order of priority:
    - Code that follows the present plan is not a finding because of a done round.
    - Where the design differs from the specification because of a done round, code that follows the design is right.
    - Code that ignores a direction of a done round about something that the plan does not mention is a finding.
    - Where an open round conflicts with the plan or a done round, code that follows the open round is right, and code that follows the conflicting plan is a finding.
  - Correction section: the same text, but "Change only what the open rounds require" in place of "what the feedback requires". The request round is always open here, because it came after the saved text.
  - `_author_text` after a send-back: "do what the maintainer asks in the open rounds of the feedback above".
- `SOURCE_RULE`, `FOLDER_FOR_REVIEWER` and `REVIEWS_RULES` stay true and unchanged.

**Docs**
- New `docs/adr/0036-a-corrected-plan-makes-its-feedback-done.md` in the form of the others: decision, options (the three from the question to the maintainer), reasons, limits.
- One sentence with a link to it in `docs/VISION.md`, section 4.2, after the sentence about `approve_plan`.

## Data flow

`answer` -> `comment_mark` -> `owner_history[].corrects` -> planner run with the task of that moment -> `covered_rounds(task)` saved together with the text -> `done_rounds(task)` when any later input is built.

No action outside the queue is added: no push, merge or PR edit.

## Errors and edge cases

- Crash before the save: neither the text nor its number is saved, and the step runs again with the old state. Crash after it: both are saved. `_update` writes them in one UPDATE inside the transaction of the run.
- Cancel during the run: `_update` refuses the change because the state differs, and the late text and number are not saved.
- Failed run, pause, questions, unusable answer: no number changes. Rounds that a kept text made done stay done.
- Refusal by the architect with an analyst: the existing move drops the design, so only `spec_rounds` counts.
- `retry` on a waiting plan: the design is dropped, its rounds are open again. The mark stays in the history, so the next ready design makes them done.
- Skipped planner or closed PR: the text is None, so its old number has no effect. The next ready text overwrites it.
- No comment can arrive during a run, because `answer` needs `needs_owner`. So the task passed to the run has exactly the rounds that the agent got.
- The new text has the same words as the old one: the rounds are still done.

## Tests

Three helpers build a task with `dict.fromkeys(Task.model_fields)`, which gives None for the new fields: `tests/test_reserve.py`, `tests/test_step_result.py`, `tests/orchestrator/test_task_time.py`. Add both fields with 0 there. Add the two columns to `UPGRADED_SCHEMA` in `tests/test_store.py`. No expectation gets weaker. `test_answer_from_analyze_without_planners` must pass unchanged: without any planner there is no mark.

Plain values, `tests/orchestrator/test_correction.py`:
- `covered_rounds`: no history, only unmarked rounds, a mark among unmarked rounds (criteria 2, 8, 12).
- `done_rounds`: both texts, only the specification with a smaller number, only the design, no text with old numbers left (criteria 10, 13).
- `comment_mark`: analyst present; analyst missing with a saved design and an architect; no planner; no saved text; `implement`; a request that already waits.

Plain values, `tests/test_agent_input.py`:
- Input of all four roles with done and open rounds, a note, a PR number, repeated words and a quoted false heading `## Round 1 of 2, open` (criterion 15).
- Design against specification, and a direction that the plan omits, for engineer and reviewer (criterion 4).
- The sentence about design and specification is absent without a design.
- With no feedback, with answers only and with PR feedback only, the input has exactly the present rules and headings, written out as literals (criterion 12).

Whole loop with captured inputs, `tests/orchestrator/test_approval.py`, `test_restart.py`, `test_plan.py`, `test_revision.py`:
- "Remove point 3.", new design, "Rename a.", new design, approve. First architect run: round 1 open. Second: round 1 done, round 2 open. Engineer and reviewer: both done (1).
- A question and its answer, later a comment on the design: both done, and the note stays apart from the answer (2).
- `answer --from analyze`: the architect gets the new specification, the rounds as done and no old design (3). The same command with no analyst: after the new design, the engineer gets the comment as done.
- After a correction, a later `answer --from implement` is open and the earlier rounds are done (5).
- `send-back` after a corrected plan: open with its PR number for engineer and reviewer, earlier rounds done (6).
- The architect fails during a correction: the next input has the comment as open, and `approve` is refused (7).
- The analyst asks during a correction: comment and answer are open, then both done (8).
- Corrected design, then plain `retry`: the comment is open without the dropped design; after the new design and `approve`, it is done (9).
- Refusal by the architect after a comment: the analyst sees only what the specification covers, and the next architect input has all rounds as done (11).

Store:
- `tests/test_store_contract.py`: text and number are saved together and survive a reopen; after a cancel, a late result changes neither (14).
- `tests/test_store.py`: a queue of format 13 without the two columns opens, keeps tasks, runs and timeline, has 0 in both, and leaves a copy (16). Extend the test of the unversioned queue by dropping the new columns too.
- Extend `test_crash_after_a_step_of_the_plan` in `test_plan.py` with a marked round: after the restart, text and completion agree (14).

Finally `make check` (17).

## Risks

None that need a check outside the repository.