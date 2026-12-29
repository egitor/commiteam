<!-- fmt: off -->

## Known limits

- A merge in the browser, also with `merge: manual`, can lack the lines. The task accepts it: "For a merge in the browser, also with `merge: manual`, GitHub makes the text, and the lines can be missing."
- A co-author line of Claude or Codex in another form or place stays, so an agent can be named twice. This touches "so that nobody is named twice". Accepted in round 1, answer 1: "a co-author line in another form or in another place [...] stays as it is, and an agent can then be named twice."
- A model name with a line break breaks its line. This touches "one co-author line for each different pair". Accepted in answer 2: "A name with a line break is an accepted limit."
- GitHub can change or refuse the text, for example because of its size. This touches "the commit text ends with". Accepted in answer 3: "if GitHub changes or refuses a text, for example because of its size, the platform does nothing new for it."
- An engineer run that keeps a merge result with an empty commit has the saved status `failed`, although the platform uses its decision. It gives no line. If the model changed just before that run and has no other `ok` run, it is not named. The sentence "An agent took part if a run of the analyst, the architect, the engineer or the reviewer in this task ended with the status `ok`" is still true, because it decides by the status. No work or feedback is lost.
- A run that ended just before a crash of the host, before the queue saved it, gives no line. The step runs again and that run is recorded. The sentence "The names come from the run records" is still true, and the lost result is not part of the merged work.
- An old record without an agent gives no line. The task asks for lines for a "pair of agent and model", and this record names no agent. A guess could be untrue. The existing checks still stop a task with an unknown engineer or reviewer.
- A record without a model gives only the name of the agent. The task accepts it: "A run record without a model gives a line with only the name of the agent."

## Approach

Build the lines from the saved runs at the moment of the merge, and pass them to the existing pure function `merged_text`. Nothing new is saved: the queue already has all runs, also the discarded ones, in saved order.

The rules about co-author lines go into a small new module, because `publish.py` is already long and has another duty. Do not move other code. Do not use `commit_authors()` or `current_only=True` for the lines: they answer what is valid for publication, not who took part.

## Files to change

1. `src/commiteam/orchestrator/co_authors.py` (new, only pure functions)
   - The prefix constant `CO_AUTHOR` moves here from `publish.py`, because only this code uses it after the change.
   - One table from the recorded agent to its name and address: `codex` to `Codex`, `<noreply@openai.com>`; `claude` to `Claude`, `<noreply@anthropic.com>`. The addresses to replace come from the same table.
   - `co_author_lines` and `split_co_authors`, see below.
2. `src/commiteam/orchestrator/publish.py`
   - `merged_text` gets a third, required parameter with the generated lines. Update its docstring.
   - `Publisher._merged_text` also reads the runs and passes the lines. The choice of the engineer commit stays.
3. `docs/VISION.md`, section 4.3, last paragraph: add the new rule. Say who counts (`ok` runs of the four roles, also replaced ones, not the check), where the names come from (run records), the order, one line for each pair, what is replaced and what stays, the single block at the end, and that a title stays if there is no other text. Name the limits in short: browser merge, other forms of a co-author line, an agent without a recorded model. Keep the sentence about the browser. No ADR is needed: no architecture decision changes.
4. Tests, see below.

No closed or protected file is needed. `COMMIT_RULE` in `agent_input.py` stays: the task does not change what the engineer writes.

## Interfaces and data flow

```python
# co_authors.py
def co_author_lines(runs: Iterable[Artifact]) -> list[str]
def split_co_authors(lines: list[str]) -> tuple[list[str], list[str]]
# publish.py
def merged_text(message: str, title: str, co_authors: list[str]) -> str
```

`co_author_lines(runs)`: go through the runs in the given order. Skip a run whose status is not `ok` or whose agent is not in the table (`None`, `shell`). Build the line with ` (MODEL)` only if the model is not `None`. Keep the first of equal lines, for example with `dict.fromkeys`. The caller chooses the steps. Do not sort by `started_at`.

`split_co_authors(lines)`: gets the lines after the title. Go back from the end while a line is blank or starts at column one with the prefix in any letter case. Return the lines before this part, and the co-author lines of this part that stay, in their order and spelling. A line does not stay if its text without trailing whitespace ends with one of the two addresses, in exact letter case.

`merged_text(message, title, co_authors)`:

- Split only at `\n`, as now.
- No nonblank line: the text is `title`, and no line stays.
- Else the first nonblank line is the title line, and `split_co_authors` gets the lines after it. Drop the blank lines at the start of the rest. If something is left, this is the text, with its indentation and inner blank lines. If nothing is left, the text is the stripped title line.
- The block is the kept lines and then `co_authors`, joined with `\n`. The result is the text, one empty line and the block. With an empty block it is only the text.

I tried this rule on the existing cases of `test_merged_text` with no generated lines. All give the same text as now, except the case with the real Claude line, which the task changes.

Flow: `_merge` calls `_merged_text(task, title)`. It reads `store.task_runs(task.id, "analyze", "design", "implement", "review")` with the default `current_only=False`, calls `co_author_lines` on the artifacts, reads the engineer message as now, and calls `merged_text`. The result goes to `github.merge` as `text`, which sends it as `commit_message`.

## Errors and edge cases

- Repeated merge: nothing new is saved before it. The text depends only on the saved runs and the saved commit, and it is never written back, so lines cannot pile up. As now, the publish step first reads the PR and sees a merge whose reply was lost, so it does not merge again.
- The base moves at the merge: the task goes through the existing path, and the next merge builds the text again from all runs up to then.
- The message of the engineer cannot be read: the step pauses before the merge, as now.
- `retry` or `send-back` discards runs: they still count for the lines, and never as proof for publishing.
- The maintainer changes a role file: no effect on the lines, because only the records are read.
- A cancel during a run: the store saves the run in any case, so it counts if the task goes on later.
- A body directly followed by a co-author line without an empty line now gets one empty line before the block.
- Lines with `\r` at the end: the comparison ignores trailing whitespace. A line that stays is not changed.

## Tests

`tests/test_publish.py`, plain values:

- `test_merged_text`: pass `[]` as the generated lines and keep all expected texts, except `real-commit-c7f47aa`. There the Claude line is now replaced. Give this case the generated line and expect the title, an empty line and that line. Name this change and its reason in the summary: the task replaces the old promise. (criteria 9, 10)
- `merged_text` with two generated lines: title only; blank message with the merge title; body with inner blank lines and indentation; a Claude line and a line of a person; a mixed-case prefix with the OpenAI address and spaces at the end; two persons with a blank line between them. Compare the whole text each time. (6 to 10)

New `tests/orchestrator/test_co_authors.py`, plain values for `co_author_lines`:

- The three pairs of the task with a shell check between them give exactly the three lines. (1)
- The same pair several times and in several roles gives one line at its first place, also if the start times go backwards. (2)
- A failed run gives no line. If this model succeeds later, its place is that of the success. (4)
- Known agent without a model: a line with only the name, apart from the line with a model. No agent: no line. (5, 12)

Whole loop with `World`, in the same new file, comparing the whole `merge_texts[-1]`:

- A review asks for changes, `change_role` gives the engineer another model, the work is merged: both models are named in order, and the text is from the last engineer commit. Change a role once more before the publish step: the unused model is not named. (3, 11)
- A discarded successful run, for example after `retry 1 --from implement`, still gives its line. This catches a wrong `current_only=True`. (3)
- A failed run of another model and a run of a second task give no line. This catches a wrong caller. (4)
- `merge` fails once with `github.fail = "merge"`, then succeeds after the pause: the text has one block. (12)

Existing tests with exact `merge_texts` (`test_loop.py`, `test_base_move.py`, `test_spec_folder.py`, `test_agent_input.py`): keep the exact comparison and add the block. With the normal roles of `World` it is `Codex (codex-model)` and then `Claude (claude-model)`. Check each test for its own roles. Do not weaken them to `startswith`. The base move test also shows that a platform commit gives no text. (11)

`tests/test_flow.py`:

- `test_only_the_last_message_reaches_main`: the line of the person stays, and after it come the lines for `gpt-6.2-sol` and `claude-opus-5-5`. Compare the whole message on `main`. (13)
- New test with the three pairs of the task: write the models into the copied role files (analyst and reviewer Codex `gpt-6.3-astra`, architect `claude-opus-5-6`, engineer Claude `claude-sonnet-5-6`). `FAKE_CLAUDE` has no engineer yet, so add a case that writes `zero.py` and commits with `FAKE_COMMIT`, like the one in `FAKE_CODEX`. The message has a body, its own `Claude Sonnet 5.6` line and a line of a person. Compare the whole message on `main`, with the separate merge title. (1, 6, 13)

Run `make check`. (14)

## Risks

- Nobody has checked that GitHub keeps a text with several co-author lines. The maintainer accepted this. To check it, read the first commit that the platform merges after this change with `git log -1 --format=%B`.