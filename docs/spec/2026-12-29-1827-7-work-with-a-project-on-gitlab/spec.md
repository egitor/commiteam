<!-- fmt: off -->

## Goal
Let a maintainer run commiteam against one project on gitlab.com or a company GitLab server, receive a checked PR and merge it on GitLab.

## Scope
Include configuration, host access, publication, PR tracking, revisions, description corrections, moved bases, recovery, tests and user documentation. Keep the existing GitHub workflow, including automatic merge and issue import.

Exclude automatic merge on GitLab, GitLab issue import, pipeline results, installations under a URL path, multiple projects in one configuration and new restrictions on `.gitlab` or `.gitlab-ci.yml`. Keep the existing queue format and workflow rules. No live GitLab access from agents. The maintainer verifies the real server and runs host-only tests before merging. Changes to protected files, including the runner configuration, require the maintainer to merge this task.

## Facts
- `docs/VISION.md` sections 4.4 and 4.8 currently describe GitHub as the only git host and GitLab as future work. `README.md` and `demo/README.md` also describe GitHub-only setup. This task changes those facts.
- `src/commiteam/runner/config.py` requires `github`, forbids extra keys, hides input values in errors and requires an explicit merge rule. `src/commiteam/orchestrator/__main__.py` selects GitHub for the loop, issue import and commands that consult a PR. `machine.py` checks the destination again before work. ADR 0032 distinguishes invalid configuration from a changed destination.
- `src/commiteam/orchestrator/git_host.py` defines the host contract. `github.py` uses HTTPS, a host command for the token, environment credentials for git, no redirects and up to six reads five seconds apart after a push. `token_command.py` suppresses errors that could expose command output. ADR 0006 keeps credentials on the host. ADR 0026 separates external actions from decisions and text generation.
- `tests/test_git_host.py` covers branch and commit validation, repeatable fast-forward pushes, exact expected heads, recovery of an existing PR, merge and issue access. `tests/orchestrator/test_host_name.py` keeps GitHub-specific messages out of shared orchestration.
- `publish.py`, `open_pull.py`, `base_move.py`, `machine.py` and `revision.py` under `src/commiteam/orchestrator/` already use the git host contract. They check saved evidence, look for a prior PR before pushing, follow its end, verify revisions and carry work onto a moved base. ADRs 0017, 0021 and 0034 govern these checks. ADRs 0009, 0011 and 0012 govern recovery, pauses and queue order.
- `pull_text.py` owns the description, its length limits, warnings, closing line and report verification. `text.py` normalizes line ends and uses a code fence longer than any run of backticks in the quoted text. ADR 0028 specifies full writes, corrections and when a report is omitted.
- `store.py`, `restart.py`, `next_commands.py` and `__main__.py` define task states and command refusals. A plain `retry` can resume a stopped review of a revision with an open PR under `can_review_again`. ADR 0027 covers restarting checks and reviews without a PR.
- The maintainer supplied the GitLab REST and git authentication contract and the pagination limit on 2026-12-29. Round 1 replaces the original common-test requirement and narrows recovery after a failed creation. `tests/fixtures/` has no live GitLab evidence.

## Behaviour
### Configuration and access
When exactly one valid `github` or `gitlab` block is present, the platform uses that host for the loop and all commands that consult the host. When both keys are present or both are absent, it refuses the configuration and explains that exactly one is required. Existing GitHub configurations need no change.

When `gitlab` is selected, the platform requires `url`, `project` and `token_command` and accepts optional `ca_file`. The URL is an HTTPS server address with an optional port and no installation path. The project is the namespace and project path, including every subgroup, such as `group/subgroup/name`. The token command follows the GitHub rules. Invalid settings identify the relevant key without exposing secrets. When `publish.merge` is `auto`, the platform refuses the configuration and explains that GitLab requires `manual`.

When `gitlab` settings or the selected host change to another valid destination while the loop runs, the loop ends with a restart instruction before using the changed settings. If the configuration becomes invalid, the running loop follows ADR 0032 and waits without dispatching work or using stale settings. A new start with invalid settings is refused.

When the platform needs GitLab, it uses git over HTTPS and the GitLab REST API through the Python standard library. The API address is `https://SERVER/api/v4/projects/PROJECT/…`, with the complete project path encoded as one URL component, including `%2F` for each slash. Preserve the configured port. Use the project path for git over HTTPS. The API uses `PRIVATE-TOKEN`. Git uses a nonempty username and the token as password. No new dependency, separate GitLab login or `glab` is needed.

When credentials are used, they stay on the host and go only to the configured HTTPS server and port. Neither git nor the API follows redirects. No token or reusable encoded login appears in command arguments, displayed errors, logs or saved artifacts, including when a remote error echoes credentials. If the token command fails, give the existing safe token-command error.

When `ca_file` is present, both git and the API use its trusted certificates. Without it, normal certificate verification applies. Certificate and hostname verification remain enabled in both cases. If the file is absent, unreadable or unusable, name the file in a safe error and do not continue with verification disabled. A failed connection must not be reported as a missing branch without confirmation.

### Tasks and publication
When the maintainer adds a task from a title and stdin, the normal workflow applies. When `--closes NUMBER` is given, the description contains `Closes #NUMBER` under the existing issue-number rules, including a correction without a report. When `add --issue NUMBER` is given for GitLab, refuse it before any server request, explain that GitLab issue import is not possible yet and add no task.

When a GitLab task runs, fetch the configured base, preserve the maintainer's checkout and publish only the exact work allowed by the existing checks and review rules. Only agent branches may be pushed. Repeating the same push succeeds. A revision requires a fast-forward from the expected remote head. Do not overwrite somebody else's work, push tags or change the maintainer's files or configuration.

When looking for the task's PR, request the merge requests of its source branch once with `per_page=100`. Do not request further pages. Only a matching source branch in the same project counts. A fork never counts, even with the same branch name. Prefer an open PR when looking in all states. Use `iid` for the PR number and API address, `sha` for its head and the actual target branch for its base. Treat `opened` and `locked` as open, `merged` as merged and `closed` as closed without merge. Use the term PR in platform messages.

When no prior PR is found and publication is allowed, push the checked commit and create the merge request with the task branch, configured base, usual title and description. When the PR already exists, use its number and verify its current state, target and head before updating it. When a description needs correction, change only the description and confirm the saved result. Preserve the existing notices, report, feedback, warnings, shortening rules and ownership rules of ADR 0028. Do not read or edit comments. No line supplied by an agent or the maintainer may start with `/` outside a code block in a description written by the platform, including a shortened or corrected description.

If creation returns any error status, including 401, search once for an open same-project PR of that branch. When found, use it. If none is found or the search fails, show only the original creation error, with its status and safe GitLab detail. Do not add a wait or another list search. The normal publication pause and retry apply.

If a known PR shows the previous head after a push or an old or missing head immediately after creation, wait briefly for the current head as on GitHub. Stop waiting when the correct head appears or the PR ends with a usable head. If the head is still missing after the wait, report a git host error. Do not claim that somebody changed the branch. If the known previous head persists after an update, keep the existing pending-publication behaviour. A confirmed unexpected head or target remains subject to the existing refusal rules. Never describe an unconfirmed commit as checked on that PR.

If a crash or lost reply interrupts publication, keep finished work and accepted feedback. On resumption, consult the host before repeating a push or edit. Recover a visible PR even if its number was not saved, recognize a completed push or description change and settle a PR that already ended. A transient publication error pauses the step for 30 minutes without consuming an attempt. A failed background PR read leaves its state unchanged for the next refresh.

When the PR is ready, it waits for the maintainer. The platform never sends a GitLab merge request operation, including on a retry or a changed configuration. The maintainer merges on GitLab and GitLab supplies the final commit text. When the platform sees a merge or close, it records the actual result, including a different target or head and omitted later work as applicable. It never treats a close as a merge.

When `send-back` is accepted, keep the feedback history, saved work and PR identity, run the revision through the usual checks and review, update the same PR and wait for the maintainer again. If the PR, local branch or task changed before acceptance, give the existing truthful refusal or settle its end. Do not claim to have accepted feedback that was refused. A repeated command must not duplicate an accepted revision.

When the base advances, carry saved work forward under ADRs 0021 and 0034. Check each new result, keep an eligible approval only across clean platform merges and send conflicts to the engineer. Correct the warning and update the same PR after validation. If the base is deleted or rewritten, or the update is unsafe, preserve the work for the maintainer's decision. Respect the current task's turn and existing queue and dependency rules.

## States
The existing states and command rules apply. Rows grouped by state have the same outcome in each named state. Read-only commands keep the state.

| State | Command or event | Result and next state |
|---|---|---|
| No task | `add` with title and text, optionally `--closes` | Save task and issue number if supplied, `analyze` |
| No task | GitLab `add --issue` | Refuse before contacting server, no task |
| `analyze`, `design`, `implement`, `check`, `review` | Normal work | Existing workflow and approval rules, then `publish` when eligible |
| `publish` without a saved PR | Start or resume | Find prior PR first, otherwise publish proven work. Save its number and verify it, then `waits_merge` on success |
| `publish` with a PR | Verified update or already completed publication | Confirm the head and description, `waits_merge` |
| `publish` | Host failure or missing head after the wait | Keep work and PR number if known, paused `publish`, then retry automatically |
| `publish`, `waits_merge` | Base advances and work can proceed | Clean move to `check`, conflict to `implement`, same PR if present |
| `waits_merge` | Another task has the turn | Continue watching the PR and show the applicable base warning, `waits_merge` |
| `publish`, `waits_merge` | Unsafe base update or confirmed conflicting PR during validation | Explain the problem, `needs_owner` |
| Active step, including paused `publish` | `send-back`, `retry`, `answer` or `approve` | Refuse, same state |
| `waits_merge`, `needs_owner` with PR | Valid `send-back` | Save feedback and resume from saved work, `implement` |
| `waits_merge`, `needs_owner` with PR | `send-back` cannot verify open PR, branch, target or saved work | Explain recovery, unchanged unless the PR ended or the task changed meanwhile |
| `waits_merge` | `retry`, `answer` or `approve` | Refuse, `waits_merge` |
| `needs_owner` with open PR | Plain `retry` for an eligible stopped revision review | Verify open PR and resume `review` |
| `needs_owner` with open PR | Other `retry`, `answer` or `approve` | Refuse, `needs_owner` |
| `needs_owner` without PR after close | `retry` or `answer` with a valid restart | Resume under existing restart rules, normally `analyze` |
| `needs_owner` without PR after close | `send-back`, `approve` or restart of the closed PR's check or review | Refuse, `needs_owner` |
| Any unfinished state | `cancel` | Stop work, keep tracking an existing PR, `cancelled` |
| Active step, `waits_merge`, `needs_owner` or `cancelled` with PR | Confirmed merge | Record actual merge and relevant warnings, `merged` |
| `waits_merge`, `cancelled` or active manual revision without a later retry | Confirmed close without merge | Record close and clear PR number, `cancelled` |
| `needs_owner` or other active work with PR | Confirmed close without merge | Record close, clear PR number and offer a fresh start, `needs_owner` |
| `merged`, `cancelled` | `retry`, `answer`, `approve`, `send-back` or `cancel` | Refuse as finished, same state |

## Promises
- Exactly one host and unchanged GitHub use are guaranteed by strict configuration and host selection at every existing entry point.
- GitLab manual merge is guaranteed by configuration refusal and the absence of a GitLab merge operation. The maintainer requires protected `main` and a Developer token as the server-side safeguard for quick actions.
- GitLab transport, nested paths, authentication, PR identity, states and closing syntax follow the maintainer's supplied GitLab contract. No live-server result is claimed by the fake tests.
- Credential isolation, redirect refusal and certificate verification are host-side requirements under ADR 0006, checked separately for git and REST.
- Fork exclusion follows the supplied source and target project identity rule. Only confirmed same-project matches are eligible.
- Recovery after any creation error is guaranteed when the single permitted lookup succeeds and contains the matching open PR. Otherwise the original creation error and ADR 0011 pause preserve the recovery path.
- Delayed heads are handled by bounded reads of the known PR. A missing head is a host failure, independent of the branch-change decision.
- Repeatable publication, feedback retention and moved-base validation follow the recorded work and live-host checks in ADRs 0009, 0017, 0021, 0026, 0028 and 0034.
- Slash-line containment is a property of the text the platform writes, checked against the code fences in `text.py` and every description write in `pull_text.py`. GitLab's interpretation of commands inside fences is explicitly left for the maintainer to verify.
- Host changes require restart under the destination check in `machine.py`. Invalid settings retain the ADR 0032 wait.
- Shared host rules, fake GitLab workflows, configuration, security and documentation are verified by the criteria below and the checks in `Makefile`.

## Acceptance criteria
1. Given an existing GitHub configuration, when the platform starts and uses its commands, then its existing behaviour, including issue import and eligible automatic merges, is unchanged.
2. Given a GitLab configuration for `https://gitlab.com` with a namespace, project, token command and manual merge, when it is loaded, then the platform selects GitLab.
3. Given a company HTTPS address with a port and `group/subgroup/name`, when the platform contacts it, then git and REST use that server and port and the API project component is `group%2Fsubgroup%2Fname`.
4. Given both host keys or neither, when configuration is loaded, then it is refused with a clear exclusive-choice message.
5. Given invalid GitLab settings, including a non-HTTPS address, `https://example.com/gitlab` or a missing required field, when loaded, then configuration is refused with a safe reason naming the problem.
6. Given GitLab and `merge: auto`, when loaded, then configuration is refused with the manual-merge requirement and no publication occurs.
7. Given a running loop, when a valid GitLab setting or host selection changes, then it ends with restart advice before further work with that destination. Given invalid settings instead, when the loop reloads, then it waits and preserves the queue under ADR 0032.
8. Given GitLab, when `add --issue 42` runs, then it explains that this is not possible yet, makes no server request and adds no task.
9. Given a task with `--closes 42`, when its description is written or corrected without a report, then it contains the line `Closes #42` without an issue lookup.
10. Given the common suite in `tests/test_git_host.py`, when collected, then every rule except those calling `merge()` or `issue()` runs for both hosts. Those exceptions still run for GitHub. The `push` marks and all existing guarantees remain.
11. Given a fake GitLab project and a normal task, when the loop completes publication, then the correct checked branch, target, title and usual description reach one PR, the saved number is its `iid`, messages call it a PR and the task waits for manual merge. When the fake server reports a merge, then the task becomes `merged` without a platform merge operation or pipeline check.
12. Given the same workflow with a waiting PR, when the maintainer sends feedback with `send-back`, then the engineer receives it, the revision is validated and the same PR is updated and waits again. Repeating the command while the revision is active refuses it without duplicating or losing the first feedback.
13. Given a waiting PR, when the maintainer closes it without merging, then the platform records the close and cancels the waiting task. Given an ended PR when a command consults it, when the command runs, then it follows the actual end and the existing command rules.
14. Given a branch search, when the server returns same-name fork PRs and a matching same-project PR, then one request with `per_page=100` is made for that search, only the same-project PR counts and an open one takes priority. With forks alone no PR is adopted.
15. Given `opened`, when the PR is read, then it is open. Given `locked`, when read, then it is also open. Given `merged`, when read, then it is merged. Given `closed`, when read, then it is closed without merge. Given an unusable state, when read, then the platform reports a host error without inventing an outcome.
16. Given a crash after PR creation but before the number is saved, when publication resumes, then it finds the visible PR before pushing again, saves its `iid`, checks its state and continues without creating a duplicate.
17. Given any creation error status, including 401, when the single recovery lookup returns the matching open PR, then publication uses it. When the lookup returns none or fails, then only the original safe creation error is reported, the step pauses and the next normal attempt checks the host first.
18. Given a newly created PR with an empty head or a PR temporarily showing an old head after a push, when the expected head appears during the short wait, then the task continues with that head. When the head remains absent, then the result is a host error and no accusation of a foreign change. When the known previous head persists after an update, then publication remains pending.
19. Given a lost reply after a push or description write, when publication resumes, then the platform checks what succeeded, preserves accepted feedback and finished work and completes only the outstanding work on that PR.
20. Given a changed remote head, local revision branch or PR target, when a revision is requested or published, then the platform refuses an unsafe update, preserves existing work and gives relevant recovery advice. It never overwrites a foreign head.
21. Given an advanced base with a waiting GitLab PR, when the task gets its turn, then the existing clean-move or conflict rules apply, the new result is checked, the warning and description are corrected and the same PR still needs the maintainer. A deleted or rewritten base leads to a decision for the maintainer.
22. Given agent and maintainer text containing slash commands, embedded backtick fences and different line endings, when a full, shortened or corrected description is written, then no supplied line beginning with `/` is outside a code block. Existing report verification, warning and ownership tests still pass.
23. Given a redirect from the GitLab API or git server, when access is attempted, then the redirect is not followed and the destination receives no credential. Given an access failure, when arguments, errors, logs and artifacts are inspected, then neither the token nor reusable encoded credentials appear.
24. Given a usable `ca_file`, when git and REST access the company server, then both use the configured trust file with verification enabled. Given no `ca_file`, when they connect, then normal verification stays enabled. Given a missing or unusable file, when access is prepared or attempted, then the maintainer sees its name and no insecure fallback occurs.
25. Given the demo and current project documentation, when the maintainer follows them, then the commented GitLab block shows the available settings and the instructions explain host selection, manual merge, a Developer token with `api` scope, protected `main`, company CA support and the current issue-import restriction.
26. Given the completed change, when `make check` runs, then lint, formatting, strict typing and default tests pass without weaker checks or new dependencies. GitLab tests use fakes. Push and sandbox tests remain for the host, with their execution status reported accurately.

## Assumptions
- Added: Accept a root trailing slash on the HTTPS server address as the same server. This avoids rejecting a common spelling while keeping installations under a path unsupported.
- Added: Treat ambiguous server addresses, missing project identity or unusable PR data as errors when safe access or identification cannot be established. This prevents credential disclosure, adoption of an unrelated PR and false completion.
- Added: Use the existing GitHub short-wait budget of up to six reads five seconds apart for a known PR. This bounds queue delay and avoids treating temporary data as a foreign change.
- Added: Keep the current shared description size and shortening policy. It fits the supplied GitLab limit and prevents differences in reports and corrections between hosts.
- Added: Keep the current single-project state-folder convention. Changing hosts does not migrate tasks or reinterpret saved PR numbers as a migration feature. This avoids promising transfer of work between unrelated repositories.

## Known limits for the summary
A search can miss the project's PR among more than 100 same-name PRs. The maintainer checks GitLab in that case. Delays in the list can also hide a PR and cost a normal publication pause. Do not add pagination, special list retries or tests for these limits. The maintainer checks real GitLab behaviour, including quick actions in code blocks. Browser merges use GitLab's commit text. The accepted limits in `AGENTS.md` remain, including updates only between finished tasks, ordinary configuration values and sequential maintainer commands. Combinations of unusual events are outside this task unless explicitly named. No repository files were changed and no implementation checks were run for this analysis.