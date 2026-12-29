<!-- fmt: off -->

## Goal

Let a reader of a squash commit see which agents and models worked on the task, using the run history available when the platform requests the merge.

## Scope

Change the commit message sent by the platform for a squash merge, its tests and the rule in `docs/VISION.md` section 4.3. Apply the rule to every project and to both new and updated PRs that the platform merges.

Keep the merge title, choice of engineer commit, PR description, merge permissions, validation, recovery, task states and maintainer commands unchanged. Do not change the runner, role files, queue format, task branch commits or existing base branch commits. Do not put roles in the co-author lines.

Browser merges, including `merge: manual`, remain under GitHub's control. GitHub's display of co-authors and changes to or refusal of submitted text are outside the guarantee. Add no comparison after the merge.

## Facts

- `docs/VISION.md` section 4.3 and `src/commiteam/orchestrator/publish.py` describe and implement the existing choice of commit text. `Publisher._merge` sends a separate title consisting of the first 200 characters of the task title followed by the PR number in parentheses.
- `src/commiteam/orchestrator/evidence.py` identifies the last engineer run with a commit in the branch. A run that kept a conflict resolution may have no commit there. `src/commiteam/orchestrator/git.py` reads the saved commit message. Platform commits can follow the engineer commit, as described in ADRs 0021 and 0029.
- `src/commiteam/orchestrator/store.py` provides the runs of a task and selected steps in saved order, including discarded runs by default. Start times can go backwards. ADR 0022 describes the saved history.
- `src/commiteam/runner/run.py` records the agent and model used. `src/commiteam/runner/artifact.py` allows earlier records without these fields. `src/commiteam/runner/roles.py` supports `codex`, `claude` and `shell`. `src/commiteam/orchestrator/config.py` requires an LLM for the four agent roles and a shell for the check.
- ADRs 0017 and 0034 distinguish valid evidence for publication from earlier results. ADR 0026 requires text decisions without I/O and a check of the external result before repeating an action.
- `src/commiteam/orchestrator/github.py` sends `commit_title` and `commit_message` separately with the expected head and squash method. `tests/test_flow.py` makes a local squash commit from these fields and reads its message on `main`.
- `tests/test_publish.py`, `tests/test_flow.py` and tests under `tests/orchestrator/` assert existing message contents, including title fallback, revisions, platform commits and base moves. Keep those guarantees when adding attribution. The existing fixtures use Codex for analyst and engineer and Claude for architect and reviewer, so they do not alone demonstrate the requested three pairs.

## Behaviour

When the platform requests a merge, it uses the saved runs of that task in the steps `analyze`, `design`, `implement` and `review`. A run contributes exactly when its artifact status is `ok` and its agent is known. A successful run counts even if its answer asked questions, requested changes, was later replaced or discarded, or produced no commit in the final branch. Ignore checks, other tasks and all other statuses. Attribution never makes a discarded result valid for publication.

When a pair of recorded agent and model occurs more than once, the platform names it once, in the position of its first qualifying run in saved order. Role, effort and the current configuration do not affect this identity. A failed run does not reserve a position. A missing model is distinct from a recorded model.

When the agent is `codex`, the line is `Co-Authored-By: Codex (MODEL) <noreply@openai.com>`. When it is `claude`, the line is `Co-Authored-By: Claude (MODEL) <noreply@anthropic.com>`. Use the recorded model verbatim. When it is absent, omit the space and parentheses containing the model, for example `Co-Authored-By: Codex <noreply@openai.com>`.

When the platform builds the message, it keeps the existing rules for the last engineer commit in the branch. The first nonblank line is its title. Omit it if there is other nonblank text besides co-author lines. Keep the trimmed title if it is the only text or only co-author lines follow it. For an empty or whitespace-only message, keep the existing fallback to the merge title. Preserve the remaining body, including indentation and internal empty lines, under the existing LF and outer blank line rules.

When reading the end of the engineer message after its title, the platform takes the final sequence of lines beginning at column one with `Co-Authored-By:` in any letter case, skipping blank lines between them. The first other nonblank line ends the sequence. For the suffix comparison, ignore trailing whitespace. Remove each line in this sequence ending with exactly `<noreply@anthropic.com>` or `<noreply@openai.com>`, with case-sensitive addresses. Keep the other co-author lines in their original order and spelling. Put them before the generated lines. Separate the resulting block from the preceding text by one empty line. Put no empty lines within the block or after it.

If a merge is attempted again with the same history and engineer message, the platform sends the same text without accumulating lines. If more successful runs occur before a later eligible merge, their pairs count too. If the base moves, the same history rule applies when the existing publication checks next allow a merge. A platform merge or spec-folder commit supplies neither a new agent nor the engineer message. Existing handling of a lost reply, cancellation, changed branch or refused merge stays in force.

## Promises

- One line per distinct successful agent and model, in first-success order, is supported by the task-scoped saved run order in `store.py` and the recorded artifact fields. The guarantee covers single-line model names.
- Earlier successful results remain attributable because discarded runs remain in the queue. Publication evidence continues to follow ADRs 0017 and 0034.
- Exact names and addresses follow the maintainer's mapping. Missing models use the agent name alone.
- Replacement and retention are bounded by the terminal block, prefix and exact suffix rules in the maintainer's first decision. A differently written or differently placed attribution can remain and name an agent twice. This is an accepted limit requiring no new handling or tests.
- The rest of the text and the title fallback follow `publish.py`, `evidence.py` and the existing message tests.
- The exact outgoing text is observable in the merge request and the local commit made by `tests/test_flow.py`. No promise depends on GitHub accepting, preserving or displaying the text.
- The required documentation and default checks are verifiable in `docs/VISION.md` and the `Makefile` target `check`.

## Acceptance criteria

1. Given successful runs in order for a Codex analyst using `gpt-6.3-astra`, a Claude architect using `claude-opus-5-6`, a Claude engineer using `claude-sonnet-5-6`, a shell check and a Codex reviewer using `gpt-6.3-astra`, when the platform requests a merge, then `commit_message` ends with exactly these three consecutive lines in this order:
```
Co-Authored-By: Codex (gpt-6.3-astra) <noreply@openai.com>
Co-Authored-By: Claude (claude-opus-5-6) <noreply@anthropic.com>
Co-Authored-By: Claude (claude-sonnet-5-6) <noreply@anthropic.com>
```
2. Given repeated successful runs of the same pair across roles or attempts, when the message is built, then the pair appears once at its first successful position, even if recorded start times disagree with saved order.
3. Given a successful run whose result was discarded and a later successful replacement using a different model, when the role configuration changes again before publication, then both recorded models appear in first-success order and the unused configuration adds no line.
4. Given a model with only a failed run, a successful check and successful runs of another task, when the message is built, then none contributes a line. If a previously failed model later succeeds, its position comes from that success.
5. Given successful records for a known agent without a model, when the message is built, then they give one name-only line for that agent, separate from any line with a recorded model.
6. Given a final `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>` line and a person's co-author line, when the message is built, then the old Claude line is removed and the person's line appears unchanged before the generated lines.
7. Given a terminal co-author line with a mixed-case prefix and the exact `<noreply@openai.com>` suffix followed by spaces, when the message is built, then the platform removes that line and generates attribution from the runs.
8. Given other terminal co-author lines such as `CO-AUTHORED-BY: A <a@x>` and `Co-authored-by: B <b@x>` separated by blank lines, when the message is built, then both stay in their original order and spelling, with no blank lines between them or the generated lines.
9. Given an engineer message containing only `T`, when the platform requests the merge, then the message is `T`, one empty line and the generated block. Given only a title and co-author lines, when those lines are processed, then the title likewise remains before the block.
10. Given an engineer title and a substantive body, when the message is built, then the title is omitted, the body retains its existing contents and formatting, and one empty line separates it from the block. Given a blank message, when the message is built, then the merge title precedes the block instead.
11. Given a revision or a moved base with later platform commits, when publication is eligible, then the body still comes from the last engineer commit in the branch and the block includes qualifying earlier and later runs of the task. The merge title and checked head remain unchanged by attribution.
12. Given the same saved history and source message, when publication builds the text again, then it gives identical text with one generated block. Given a successful run without recorded agent identity, when attribution is built, then no identity is invented for that run.
13. Given a complete local flow in `tests/test_flow.py`, when its fake GitHub receives the squash request and creates the commit, then the outgoing fields and the full message read from `main` show the expected separate merge title, engineer text and final co-author block. Existing exact message checks retain their original guarantees with the new lines included.
14. Given the completed change, when the documentation and default checks are reviewed, then `docs/VISION.md` section 4.3 explains the new rule and its limits, `make check` passes and no existing check is weakened.

## Assumptions

- Added: Use saved queue order for first participation. This prevents a host clock adjustment from reordering contributors.
- Added: Skip an older record with no identifiable agent for attribution only. This prevents false credit from a guess based on a role file and leaves existing checks for missing publication evidence intact.
- Added: Use one empty line before the single final block to separate it from prose and preserve the existing title-only layout.

Known limits for the implementation summary are the maintainer's accepted alternative co-author forms and positions, multiline model names, browser merges and GitHub's handling of submitted text. Add no special behaviour or tests for these limits. The project limits in `AGENTS.md` remain in force. Combinations of independent unusual events are outside this task. No closed file needs to change.