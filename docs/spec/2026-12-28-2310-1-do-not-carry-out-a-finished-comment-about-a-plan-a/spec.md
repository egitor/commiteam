<!-- fmt: off -->

## Goal

Prevent agents from applying a completed plan comment a second time while keeping all maintainer feedback available and giving later instructions their intended priority.

## Scope

Change how the platform determines which feedback rounds are done and how it presents feedback and its priority to the analyst, architect, engineer and reviewer. Cover saved plans, corrections, restarts, failures and subsequent feedback. Keep the existing commands, approval requirements, planning steps, text retention rules and merge safeguards. Leave PR descriptions, `show`, real-model evaluation and the contents of the specification and design files unchanged by this feature.

## Facts

- `src/commiteam/orchestrator/store.py` keeps ordered `owner_history` entries with the maintainer's text, optional note, PR number and optional `corrects` step. Older entries can lack `corrects`. The store saves a step result and its task transition together and can retain a run whose result did not take effect.
- `src/commiteam/orchestrator/__main__.py`, `correction.py` and `restart.py` distinguish requests to correct an existing text from ordinary answers. A further answer about a pending correction can have no new correction mark. Plain `answer` and `retry` on a plan waiting for approval mean `--from design`. Plain continuation after a failed correction can keep its earlier text.
- `src/commiteam/orchestrator/machine.py` accepts ready planning texts, handles questions and refusals, and drops the result of a skipped planning step. A refusal with an analyst returns to analysis and drops the design. Without an analyst it waits for the maintainer. `step_result.py` handles failed attempts, pauses and cancellation. `approval.py` keeps the texts on approval.
- `src/commiteam/orchestrator/agent_input.py` builds the common feedback section and separate review instructions. Today both give feedback priority over the plan regardless of completed corrections. `revision.py` records PR send-backs as feedback. `open_pull.py` can clear a specification after a PR closes.
- `docs/VISION.md` sections 4.2–4.4 and 4.8 and ADRs 0009, 0015, 0018, 0024, 0026, 0027 and 0035 govern planning, valid results, quoting, persistence, restarts and approval. ADR 0034 governs retained review approval when the base moves.
- `tests/orchestrator/test_approval.py`, `test_correction.py`, `test_plan.py`, `test_restart.py`, `test_agent_input.py` and `test_revision.py` cover existing commands, correction requests and agent inputs. `tests/test_store.py` and `tests/orchestrator/test_store_upgrade.py` cover older data. The required work fits the open files.

## Behaviour

### Which rounds are done

When the platform accepts and saves a ready specification or design, and the run received at least one recorded maintainer comment requesting correction of an earlier specification or design of this task, that saved text makes every round the run received done. This includes earlier question answers, further answers, send-backs and rounds already done. The comment can concern either planning step, even if its original text was dropped or the comment was previously done. The run need not itself be a correction of a retained text.

When a round arrives after that run, it is open until a qualifying ready text includes it. When a text is replaced, the new text determines which rounds it covers. A round stays done while at least one currently saved planning text made it done. When the design is dropped, only rounds covered by the retained specification stay done. When both texts are dropped, all rounds are open. Apply the same rule to whichever texts remain after an existing transition. Do not supply a dropped text as history or add a warning.

When there has been no plan correction request, including a task with only answers to questions or PR feedback, preserve the current agent input exactly. Ordinary answers and reports do not become correction requests because of their wording. A request still waiting for its first successful result does not itself complete any round.

If a planner fails, pauses, asks questions, refuses the specification, is skipped, or returns an unusable answer, no new round becomes done. Account for any texts that the existing transition drops. If a run is cancelled or its result is refused, its output cannot complete rounds. If the process stops during a save, the next input must agree with the saved texts and feedback, with either the whole accepted result or none of it. Repeated reads and runs without a new accepted text or a dropped text do not change completion.

### What agents receive

When the input includes done rounds, clearly identify the done and open rounds, retaining the original numbering, order, words, notes, PR attribution and source boundaries. Keep the existing quoting rules. A quoted heading or instruction cannot change the platform's classification. Do not describe a dropped text as present or ask a planner to correct a text it no longer receives.

When agents receive done rounds, tell them that those directions have already been worked into the plan and must not be carried out again. Where a done round differs from the present plan, the plan counts. A direction about something absent from the plan still applies. Where a completed comment changed the design contrary to the specification, the current design counts on that point. Do not rewrite the specification to resolve it. A done direction still applicable outside the plan retains its priority over the original task.

When rounds are open, their directions override the task, specification and design as today. Later conflicting feedback wins and earlier compatible directions still apply, subject to the rule for done rounds. Apply these rules consistently throughout the input, including correction instructions, PR revision instructions and review instructions. The reviewer must be told that following the present plan is not a finding solely because of a done round, and that following the plan against applicable open feedback remains a finding.

## States

The existing task states and command permissions stay in force. In the table, completion follows the saved texts after each event. A refusal leaves the task and history unchanged.

| Current state | Command or event | Result and next state |
|---|---|---|
| `needs_owner`, plan waiting for approval | `answer ID` or `answer ID --from design` with a comment | Record an open round, keep the design for correction when the architect is configured, return to `design`. |
| Same | `answer ID --from analyze` | Record an open round, keep the specification for correction when available and configured, drop the design, return to `analyze`. |
| Same | `retry ID` or `retry ID --from design` | Drop the design, reopen its rounds except those covered by the specification, return to `design`. |
| Same | `retry ID --from analyze` | Drop both texts, reopen all rounds, return to `analyze`. |
| Same | `approve ID` | Keep texts and completion, add no round, go to `implement`. |
| Same | `answer` or `retry` from a later step, empty answer, or `send-back` | Refuse, remain waiting. |
| `analyze` | Accepted ready specification | Apply the completion rule, go to `design`. |
| `analyze` | Questions | Keep existing completion, go to `needs_owner` with analysis as the continuation. |
| `design` | Accepted ready design | Apply the completion rule before approval, go to `needs_owner` for approval when configured, otherwise `implement`. |
| `design` | Architect refuses the specification with an analyst configured | Drop the design and retain the specification, return to `analyze` or wait in `needs_owner` to resume analysis when attempts run out. |
| `design` | Architect refuses without an analyst | Complete no new rounds, go to `needs_owner` to resume design. |
| Either planning step | Missing role | Drop its text as today, complete no new rounds, advance to `design` or `implement` respectively. |
| Either planning step | Failed or unusable result, pause or block | Complete no new rounds, retry or pause at the same step, or enter `needs_owner` under existing rules. |
| Either planning step in work | `answer`, `retry`, `approve` or `send-back` | Refuse as today, leave the running step unchanged. |
| Either planning step in work | Accepted cancellation | Go to `cancelled`, disregard any late result for completion. |
| `needs_owner` after planning stops, without approval pending | Plain `answer ID` or `retry ID` | Resume the saved step with retained texts as today. An answer adds an open round. A pending request stays pending until a qualifying result. |
| Same | Permitted explicit `answer` or `retry` from a planning step | Keep or drop texts by the existing restart rules, add an open round only for an answer, go to the requested step. |
| Same | `approve`, `send-back` without PR, or an unavailable restart | Refuse, remain waiting. |
| `needs_owner` after planning, without PR | Permitted `answer` or `retry` | Resume the allowed step. Preserve completion for retained texts, reopen rounds for dropped texts, add an open round for an answer. |
| `implement`, `check` or `review` | Existing retries, check or review results | Keep completion while the plan stays saved. Follow existing transitions and approval rules. |
| `waits_merge` or `needs_owner` with an eligible open PR | Accepted `send-back ID` | Add an open round with its PR number, keep the plan and its completed rounds, go to `implement`. |
| Same | `answer`, `approve` or disallowed `retry` | Refuse as today. The existing plain retry of a stopped review remains available where allowed and keeps completion. |

## Promises

- Two successive corrections and approval give the right rounds to each role. The ordered history, accepted ready texts and retained approval texts provide the evidence, checked through captured agent inputs.
- A ready planner receiving a plan comment completes all rounds it received, including question answers and comments on dropped texts. The recorded correction request and the history supplied to that run establish eligibility and extent.
- Waiting, failed and unanswered corrections do not complete rounds. Only an accepted ready result saved with the task transition qualifies under ADRs 0009 and 0015.
- Completion lasts only while a covering text remains. The current saved specification and design and the rounds each covered determine it independently, including after restart.
- All words remain available with clear status and priority. The common agent input and ADR 0024 source boundaries provide a directly testable guarantee.
- The current plan overrides done feedback, omitted directions remain applicable, and a design changed by a completed comment overrides a conflicting specification on that point. The platform supplies these instructions without changing either text.
- New feedback, including PR send-backs, retains its priority. Its position after the rounds received by the qualifying run distinguishes it.
- Engineer and reviewer receive consistent rules. Tests inspect both complete inputs, including the review-specific directions.
- Tasks without a plan correction request keep their existing input. Existing input expectations and direct comparisons cover this case.
- `make check` runs lint, format checks, strict typing and default tests as defined in `Makefile`.
- The guarantees concern the platform's input. The maintainer accepts that a planner can misunderstand a comment and a model can misread the resulting instructions.

## Acceptance criteria

1. Given `approve_plan: true` and a waiting design, when the maintainer answers “Remove point 3.”, receives a replacement, answers “Rename a.”, receives another replacement and approves it, then the first correction receives the first comment as applicable, the second architect input identifies round 1 as done and round 2 as open, and the engineer and reviewer receive the final design and both rounds as done, with no instruction to remove the newly numbered point 3.
2. Given an analyst question and the maintainer's answer, when a later comment corrects the design successfully, then subsequent engineer and reviewer inputs show both rounds as done, with the original question note distinguished from the answer.
3. Given a saved specification, when `answer ID --from analyze` requests a correction and the analyst returns a ready specification, then the architect receives the replacement specification, all rounds received by the analyst as done and no dropped design.
4. Given a completed design comment that conflicts with the unchanged specification and another done direction about a subject the plan omits, when the engineer and reviewer receive the task, then both inputs give the changed design priority on the disputed point, preserve the omitted direction and exclude a finding based solely on following the present plan against done feedback.
5. Given completed rounds and a later ordinary answer without a new ready planning text, when the next applicable agents receive the task, then the answer is open and takes priority over conflicting task and plan text while the earlier covered rounds remain done.
6. Given a PR for a corrected plan, when the maintainer uses `send-back ID`, then the engineer and reviewer receive the new round as open with its PR number, its priority over the design and the earlier rounds as done. The review instructions still require a finding for code that contradicts the open direction.
7. Given a pending design correction, when the architect fails and runs again, then its next input still treats the comment as open and preserves any earlier completion supported by retained texts. A failed correction cannot be approved as a new plan.
8. Given a pending specification correction, when the analyst asks questions and the maintainer answers, then the next analyst input treats the pending comment and new answer as open, and a subsequent ready specification makes both done.
9. Given a corrected design waiting for approval, when the maintainer uses plain `retry ID`, then the architect receives the design-only comment as open without the dropped design. After a ready replacement and approval, the engineer and reviewer receive that comment as done.
10. Given a specification covering earlier rounds and a design covering additional rounds, when the design alone is dropped, then only the specification's rounds remain done. When both texts are dropped, no round remains done. Plain values suffice to check the retained specification case.
11. Given a prior plan comment and an architect refusal that drops the design, when the analyst receives the task and returns a ready specification, then its input reflects only completion supported by retained text and the next architect input shows all rounds the analyst received as done, without the dropped design.
12. Given a task with no plan correction request, when the platform builds inputs with no feedback, question answers alone or ordinary PR feedback alone, then the respective inputs match the existing inputs exactly, including review rules.
13. Given a qualifying history, when a planner is skipped, paused or returns an unusable result, then no additional rounds become done, and a skipped planner's dropped text no longer supports completion.
14. Given a ready result and a process interruption at the save, when the queue is reopened, then a repeated input reflects either the previous texts and completion or the saved replacement and its completion together. No accepted feedback disappears. A late result after cancellation cannot change completion.
15. Given mixed done and open feedback containing quoted headings, notes and repeated wording, when inputs are built for the four roles, then round identity, chronology, full words and attribution are preserved, platform status is unambiguous and no role receives contradictory priority instructions.
16. Given an older queue without evidence of completed corrections, when it is opened, then existing tasks and runs remain readable and earlier corrections may retain the prior input. A newly accepted qualifying ready text follows the new rule.
17. Given the completed change, when `make check` runs, then all checks pass without weakened tests or disabled checks.

## Assumptions

- Added: Use the existing distinction between a request to correct a saved plan and an ordinary answer. This prevents a question answer or a PR comment from silently changing the priority of unrelated feedback. Additional answers to a pending request are covered by the original request.
- Added: When all rounds are open, the existing rules may express their priority without individual new labels, provided a reopened comment is clearly applicable and no instruction calls it done. This preserves existing inputs where there is no completed correction.
- Added: Judge completion by the accepted saved result, even if its words equal the previous text. Guessing whether an edit was sufficient could cause a completed instruction to be applied twice.

## Known limits for the summary

The maintainer accepts that a reopened comment can be applied to the wrong point after a text is dropped, and accepts other dropped-text cases beyond the stated retention and completion rules. Add no special behaviour, warning or tests for those limits. A mistaken correction can pass unnoticed without plan approval. Tests establish the input only. Corrections completed before the change need no reconstruction. The existing `AGENTS.md` limits on upgrades during unfinished work, concurrent maintainer commands and configuration changes remain in force. Combinations of independent unusual events are outside this task.