<!-- fmt: off -->

## Goal
Keep feedback about a design open until a saved design covers it, so the architect receives the maintainer's directions even after the earlier design is dropped.

## Scope
Change which feedback rounds a ready specification covers and how agent inputs explain the priority of mixed open and done rounds. Update ADR 0036 and section 4.2 of `docs/VISION.md`. Preserve the existing commands, workflow, approval rules, feedback history and source quoting. Leave PR text, `show` and the intentional omission of dropped designs unchanged. Tests check agent inputs. They do not judge whether a model follows them.

## Facts
- `src/commiteam/orchestrator/__main__.py` and `correction.py` classify a comment at restart using the texts saved before the command. A further answer during a pending correction can have no mark. `restart.py` treats a plain answer at plan approval as a design restart.
- `src/commiteam/orchestrator/store.py` keeps ordered feedback with its correction marks and the coverage of each saved text. `correction.py` currently treats done rounds as a continuous group starting at round one. This cannot express an open round followed by a done round.
- `src/commiteam/orchestrator/machine.py` currently gives both ready texts the same coverage. A refusal with an analyst drops the design and returns the specification for correction. Without an analyst the task waits for the maintainer and keeps the design.
- `src/commiteam/orchestrator/agent_input.py` builds the common feedback section, correction instructions, engineer instructions and review rule. It currently gives every open round priority over every done round.
- `docs/adr/0036-a-corrected-plan-makes-its-feedback-done.md` records both old rules. ADRs 0018, 0024 and 0035 govern optional planners, quoting and approval. ADR 0026 separates decisions from actions.
- Commit `c62f960` introduced the old expectations to prevent a finished instruction from being applied twice. `tests/orchestrator/test_restart.py` currently expects the analyst to close a design comment after refusal and an unmarked answer during correction. `tests/orchestrator/test_approval.py` also expects a specification to close a design comment after removal of the architect. Those expectations change. Keep the protection against repetition and the other checks in these tests, `tests/orchestrator/test_correction.py` and `tests/test_agent_input.py`.

## Behaviour
When an answer explicitly restarts analysis while a specification or design is saved, the platform treats it as a specification comment, even if only the design exists. When a further answer has no separate correction mark because the specification already awaits correction, it may remain open. Ordinary answers to questions and PR feedback remain distinct from specification comments.

When a ready specification is saved, it covers only the specification comments its run received. Earlier design comments, answers and PR feedback receive no coverage from it. When a ready design is saved, it covers all rounds its run received if at least one was a plan comment, as under ADR 0036. Answers and PR feedback alone retain today's behaviour. Neither text covers later feedback.

When at least one saved text covers a round, the round is done. When the last such text is dropped, the round reopens. A replacement counts according to its own run. Approval adds no coverage. If a planner is skipped, its discarded text gives no coverage. If a run fails, asks questions or stops before saving a ready text, it creates no coverage. If a saved result is read again after restart, its coverage still applies.

When any round is done, the platform shows every round in its original order with its own done or open heading, original words, note and PR attribution where present. It names only the saved plan texts. When none is done, the complete agent input stays as today, including headings without state labels. In that case all rounds are open in meaning.

When rounds conflict on a point, the later round counts regardless of state. Earlier directions on other points still apply. On a point covered by a done round, the present plan takes priority over that round and the task unless a later open round changes that point. A done round gives the plan no priority elsewhere. Where a done round changed the design, the design still takes priority over the specification. A direction omitted from the plan still counts over the task, subject to later conflicting feedback. Agents must not carry out done directions again. Open directions that still count take priority over the task and plan. Correction, implementation and review instructions must agree with these rules. The reviewer treats a violation of the controlling direction as a finding and does not fault code for following the controlling plan over a done round.

## States
The workflow and command permissions do not change. The following states apply separately to each feedback round.

| Current state | Command or event | Result and next state |
|---|---|---|
| New round | Accepted answer or PR feedback | Keep the words in order. Open. |
| Open | Ready specification receives this specification comment | Done through the specification. |
| Open | Ready specification receives any other round | Open. |
| Open | Ready design receives this round and a plan comment is in its input | Done through the design. |
| Open | Ready design receives only answers or PR feedback | Open. |
| Done | Another saved text also covers the round | Done while either covering text remains. |
| Done | `answer`, `retry`, refusal or a skipped step drops a covering text | Done if another saved text covers it, otherwise open. |
| Open or done | A further answer arrives, a run asks questions or fails, or the maintainer approves | Retain the state supported by the remaining saved texts. No new coverage. |
| Open or done | A command is refused | No change to feedback or coverage. |

## Promises
- Only specification comments become done through a specification. The existing restart classification and the feedback received by the analyst distinguish those rounds.
- A ready design retains today's coverage. The architect's input history and the existing plan-comment condition define its extent.
- A dropped text cannot keep a round done. The saved texts and their individual coverage determine the state on each input.
- Later conflicting feedback wins in either order of states. The shared feedback instructions and matching role instructions express this without requiring the platform to interpret the words.
- Every round remains visible and the engineer and reviewer receive the same priorities. The common feedback section and ADR 0024 quoting preserve order and authorship.
- Inputs without done rounds remain unchanged. Existing exact input checks cover this case.
- The four requested scenarios are observable in the agent inputs captured by the orchestrator tests. No guarantee about model judgement is required.
- ADR 0036 and `docs/VISION.md` describe the new rule. Documentation review and `make check` verify the deliverable.

## Acceptance criteria
1. Given a saved design, when the maintainer comments “Use b.py, not a.py.”, receives a corrected design, then answers `--from analyze` with “Accept empty input too.” and the new specification omits b.py, then the architect receives the new specification without the dropped design, round 1 open and round 2 done. After the new design and any required approval, the engineer and reviewer receive both rounds done and instructions against repeating them.
2. Given a pending design comment and a configured analyst, when the architect refuses the specification and the analyst returns a ready replacement, then the next architect receives the comment as open and no dropped design. With no done rounds the heading has no state label and the original feedback rule applies.
3. Given the earlier design comment “Use b.py.” and the later specification comment “Drop b.py.”, when the new specification follows the later comment, then the architect sees the earlier round open and the later round done, with instructions that the later round and present specification prevail on that point. No instruction gives the earlier open round unconditional priority.
4. Given approval is required, when the maintainer corrects a design twice and approves the second correction, then the second correction input shows the first round done and the second open, and the engineer and reviewer receive both done with the same priorities.
5. Given only a design is saved, when `answer ID --from analyze` starts analysis and a ready specification is saved, then the architect receives that comment as done, without the dropped design.
6. Given specification comments interleaved with design comments, answers to questions and PR feedback, when the analyst saves a ready specification, then only the specification comments it received are done through that text. The agent input retains each round's words, order, note and PR attribution. An unmarked follow-up to a pending correction may remain open.
7. Given mixed feedback including a plan comment, when the architect saves a ready design, then every round it received is done and feedback added afterwards is open. Given only answers or PR feedback, when a design is saved, then the existing input without done rounds is preserved.
8. Given a specification and design that both cover a specification comment and only the design covers another round, when a retry drops the design, then the specification comment stays done and the other round reopens. When neither covering text remains, the original input rules apply.
9. Given an earlier done round and a later conflicting open round, when agent inputs are built, then the later open direction prevails. The rules preserve unrelated directions, the priority of the design where a done round changed it, and directions missing from the plan. The reviewer and engineer receive the same rule.
10. Given no architect is configured, when a ready specification is followed by implementation and review, then both agents receive non-specification rounds as open, including a design comment left after removal of the architect.
11. Given mixed round states, when a planner fails before saving a replacement and runs again with the same task facts, then the feedback states and instructions are unchanged. Given a saved replacement, when the platform restarts, then the next input retains its coverage and all feedback.
12. Given no done rounds, when any agent input is built, then it matches today's input, including the absence of state labels and the existing role-specific instructions. Older saved texts may retain their former coverage and existing tasks and runs remain readable.
13. Given the completed change, when the documentation and checks are reviewed, then ADR 0036 describes coverage and priority for both orders of rounds, `docs/VISION.md` reflects the distinction and links to the decision, and `make check` passes without weakened checks.

## Assumptions
- Added: Interpret “as today” for designs as retaining ADR 0036's requirement for at least one plan comment. This prevents an unrelated answer or PR direction from being declared finished solely because a design was saved. The existing tests explicitly protect this case.
- Added: Use the existing distinction between an explicit analysis restart and a plain answer to an analyst's question. This prevents ordinary answers from being mistaken for specification corrections.
- Accepted limits include unmarked follow-up answers, absent architects, older saved texts, model mistakes and judgement about overlapping points. No extra handling or tests are required for combined unusual events or the general limits in `AGENTS.md`.