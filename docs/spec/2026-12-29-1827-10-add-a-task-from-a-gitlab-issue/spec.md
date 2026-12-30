<!-- fmt: off -->

## Goal
Let the maintainer add a task from a non-confidential GitLab issue with `add --issue NUMBER` and have the merge request contain `Closes #NUMBER`.

## Scope
Include the GitLab issue read, the existing issue command and queue rules, refusal messages, comment counts, the link in the merge request, shared host contract tests and current user documentation. Keep GitHub behaviour, manual task entry, `--closes` and manual merging on GitLab.

Exclude importing comments, labels, pictures or files, other task sources, automatic issue discovery and live GitLab tests. Keep references already present in the description as text. No change to the workflow after adding a task, branch handling, base changes or queue upgrades is needed.

## Facts
- `src/commiteam/orchestrator/__main__.py` checks the arguments and issue number, refuses GitLab before getting a token, then uses `GitHost.issue()`, checks the issue, saves the task and prints its ID and any comment note. `src/commiteam/orchestrator/issue.py` contains the shared rules and messages.
- `src/commiteam/orchestrator/git_host.py` defines `Issue` and the read contract. `src/commiteam/orchestrator/github.py` converts a null body to empty text and CRLF to LF. GitHub can return a pull request from its issue endpoint.
- `src/commiteam/orchestrator/gitlab.py` currently refuses issue reads. Its REST requests already use the configured server, encoded project path, private token, optional CA file and redirect protection. The maintainer's GitLab documentation supplies the issue endpoint and fields.
- `src/commiteam/orchestrator/store.py` checks the title, text, issue number, dependency and unfinished tasks for the same issue. The duplicate check, insertion and initial timeline entry share a transaction. Only `merged` and `cancelled` are finished.
- `src/commiteam/orchestrator/pull_text.py` and `open_pull.py` already use the saved issue number for the closing line, including a correction without a report. ADR 0028 defines the description rules.
- The task's accepted limit about nine closing words understates current protection. `docs/VISION.md` section 4.4, `gitlab.py` and `tests/orchestrator/test_gitlab_adapter.py` show additional GitLab forms. The existing rule also covers `Implementing #42`. Preserve it. No promise covers every closing form understood by a GitLab server.
- `docs/VISION.md` sections 4.7 and 4.8, `README.md` and `demo/README.md` describe the current GitHub-only restriction. ADRs 0006, 0024, 0026 and 0037 govern credentials, untrusted text, decisions and host boundaries, and manual GitLab merges.
- Commit `357b8aa` introduced the temporary refusal in `tests/orchestrator/test_gitlab.py` and `tests/orchestrator/test_gitlab_adapter.py`. This task replaces only the issue-read refusal. The no-merge-request safeguard for the merge operation stays. `tests/test_git_host.py` currently runs the repeated issue read only for GitHub. `tests/orchestrator/test_issue.py` covers the existing command rules.

## Behaviour
When the maintainer runs `add --issue 12` with a GitLab project, the platform applies the existing argument and number checks before contacting the host. It reads `GET /projects/PROJECT/issues/12` under the configured GitLab API v4 URL, using the project-local number. It reads neither stdin nor a merge request. The existing `--after` and `--allow-protected` options work as on GitHub.

When GitLab returns an issue, the platform accepts its contents for import only if `confidential` is the JSON boolean `false`. When it is `true`, the platform refuses with a message naming the number and saying the issue is confidential. When the answer does not clearly establish that the issue is non-confidential, the platform refuses and explains that it cannot confirm this. Confidentiality takes precedence over closed and empty-text messages. A refusal exposes no issue title or description and creates no task.

When the issue is non-confidential, the platform takes the title from `title`, the text from `description`, the open or closed status from `state` and the comment count from `user_notes_count`. It preserves the description with CRLF converted to LF. A null description means empty text. The existing title validation applies. GitLab incidents and tasks returned by this request follow the same rules. A merge request number may identify a separate issue or give 404. The platform makes no claim that this number identifies a pull request.

When `state` is `closed`, including a moved issue returned as closed, the refusal is `the issue #12 is closed.` When `state` is `opened` and the text is empty or contains only whitespace, the refusal is `the issue #12 has no text.`

When the issue passes all checks, the platform saves its title, text and issue number as one task in `analyze`. It prints the new task ID followed by a newline on stdout and exits with code 0. For zero comments it prints no note. For one it prints `Issue #12 has 1 comment. It is not in the task.` on stderr. For two it prints `Issue #12 has 2 comments. They are not in the task.` with the actual count for larger numbers. It imports no comment contents.

When the issue later changes or closes, the task keeps the saved snapshot. The usual agent input treats it as untrusted text. The usual merge request description includes the standalone line `Closes #12`. Only the maintainer merges on GitLab.

If GitLab returns 404, the platform identifies the issue and status and says that the issue may be missing or the token may lack read access. If another HTTP error occurs, it reports the actual status without guessing the cause or giving GitHub permission advice. If the token cannot be obtained, the request fails, a redirect occurs or the answer cannot be read as an issue, the platform reports the actual problem without inventing a status or following a redirect. A failed read or refusal gives no task ID or comment note, leaves the queue unchanged and allows another attempt. Runtime refusals use the existing `Error: ` prefix on stderr and exit code 1. Existing argument parsing errors stay unchanged.

When the command is repeated, the platform reads the issue again. If it is still eligible but an unfinished task already closes it, the existing duplicate refusal names the unfinished task or tasks, including ones added with `--closes`. Finished tasks do not prevent a new import. Other tasks keep their work and order.

If the command stops before the addition commits, no partial task remains. If it stops after commit but before the maintainer sees the ID, the task remains visible in the queue. A retry while it is unfinished cannot add a second task for that issue.

## States
The command creates a task. It does not change the state of an existing task. The rows below concern the requested issue and assume valid arguments unless stated otherwise.

| State before | Command or event | Result | State after |
|---|---|---|---|
| No unfinished task for the issue | `add --issue N` with an eligible issue | Save and print the new ID | `analyze` |
| No unfinished task for the issue | Valid addition with `--after` an unfinished task | Save the dependency and print the ID | `analyze` waiting for that task |
| No unfinished task for the issue | Valid addition after a merged task | Save without a pending dependency | `analyze` |
| Any | Invalid arguments, refused issue, failed read, invalid title, missing or cancelled predecessor | Report the existing applicable error or GitLab refusal | Unchanged |
| `analyze`, including a dependency wait, `design`, `implement`, `check`, `review` or `publish` for the same issue | Repeat an otherwise valid `add --issue N` | Identify the unfinished task and refuse | Unchanged |
| `needs_owner` or `waits_merge` for the same issue | Repeat an otherwise valid `add --issue N` | Identify the unfinished task and refuse | Unchanged, existing owner actions remain available |
| Only `merged` or `cancelled` tasks for the issue | `add --issue N` with an eligible issue | Create a separate task, keep the old records | New task in `analyze` |
| Addition in progress | Interruption before commit | Allow retry | No new task |
| Addition committed | Interruption before output | Keep the saved task and its timeline | `analyze` at creation |

No new state waits for the maintainer. Existing commands for continuing a waiting task are unchanged.

## Promises
- Same issue rules and messages on both hosts are grounded in `issue.py`, `__main__.py`, `store.py` and the existing GitHub command tests. GitLab-specific confidentiality, HTTP errors and separate numbering are the stated exceptions.
- The issue fields and comment count come from the GitLab endpoint documented in the task. Fake responses can verify the mapping and repeated reads through `GitHost`.
- Refusal of confidential or uncertain answers is guaranteed by requiring explicit boolean `false` before import. The guarantee concerns the answer at the time of the read.
- Truthful HTTP diagnostics are guaranteed by the status available in `gitlab.py`. The task establishes both possible meanings of 404.
- A saved issue number produces `Closes #N` through the existing description rules in `pull_text.py` and ADR 0028. The promised result is the line in the platform's description. Actual closure depends on GitLab and the human merge.
- The existing queue transaction and duplicate rule protect repeated and interrupted additions. The existing workflow uses the saved task without another issue read.
- ADR 0006 and the GitLab request safeguards protect credentials. ADR 0037 keeps GitLab merges manual.
- `tests/test_git_host.py`, fake GitLab command and adapter tests, and the `Makefile` target `check` provide the requested verification.

## Acceptance criteria
1. Given a configured GitLab project and an open issue 12 with `confidential: false`, a valid title and a non-empty description, when `add --issue 12` runs, then the fake GitLab receives the issue GET for the configured project and IID, stdin is untouched, and one task has the returned title, normalized text and issue number 12, with its ID on stdout and exit code 0.
2. Given that saved task, when the fake issue changes or closes and the normal workflow opens the merge request, then the task and agent input retain the imported content, the description contains the standalone line `Closes #12`, no further issue read occurs and the platform does not merge.
3. Given a non-confidential closed issue, when it is added, then stderr is `Error: the issue #12 is closed.` followed by a newline and no task is added, including when its description is empty.
4. Given an open non-confidential issue whose description is null, empty or whitespace only, when it is added, then stderr is `Error: the issue #12 has no text.` followed by a newline and no task is added.
5. Given `confidential: true`, when the issue is read for addition, then the command refuses with the confidentiality reason and reveals no issue contents, even if the issue is closed.
6. Given an answer that does not clearly declare non-confidentiality, including an absent `confidential` field, null or the string `"false"`, when the command runs, then it refuses with an explanation of the uncertainty and reveals no issue contents.
7. Given HTTP 404, when the command runs, then the error identifies GitLab, issue 12 and status 404 and gives both possible explanations without asserting either one.
8. Given another HTTP failure, when the command runs, then the error reports the received status without an unsupported cause, a GitHub permission recommendation or a secret.
9. Given an eligible issue with zero, one or several user notes, when addition succeeds, then stderr contains respectively no note, the existing singular note or the existing plural note with the right count, and the task contains no imported comments.
10. Given a failed read or refusal, when the command ends, then it returns a nonzero exit code, prints no ID or comment note and leaves the queue unchanged. Given a later successful read of an eligible issue, when the maintainer retries, then addition succeeds.
11. Given a valid issue and an unfinished task already linked to it by `--issue` or `--closes`, when the maintainer repeats the import, then the duplicate message identifies the unfinished task and the queue is unchanged. Given only finished links and an eligible issue, when the command runs again, then it adds a new task.
12. Given an interruption before or after the queue commit, when the maintainer inspects the queue and retries an eligible import while any saved task is unfinished, then there is exactly one complete task and initial timeline entry for this addition.
13. Given another task in progress or waiting, when a different eligible issue is added with `--after` and `--allow-protected`, then the new task keeps the requested dependency and permission and the existing task is unchanged. Given invalid command arguments or an out-of-range issue number, when the command runs, then the existing rejection occurs before an issue request.
14. Given a GitLab incident or task returned as an eligible issue, when it is added, then it follows the issue rules. Given a number also used by a merge request, when it is looked up, then only the issue endpoint determines the result.
15. Given each host's fake API, when `test_issue_is_read_as_often_as_asked` in `tests/test_git_host.py` runs, then both reads on each host return `Issue("Title", "Text", False, False, 2)` and the rule is enabled for both hosts.
16. Given the updated repository, when the user documentation and test changes are reviewed, then current docs describe GitLab issue support and its confidentiality restriction, the temporary refusal expectations are replaced, and existing GitHub, GitLab title protection and manual-merge safeguards remain covered. When `make check` runs, then lint, formatting, strict typing and default tests pass.

## Assumptions
- Added: Treat an unreadable or incomplete issue response as a failed read when the required task facts cannot be established. This prevents a false task, an invented comment count or an incorrect state. A missing confidentiality declaration gets the specific uncertainty reason.
- Added: Give confidentiality priority and omit refused issue contents from diagnostics. This prevents disclosure through the command itself.
- Added: Preserve the stronger existing GitLab title treatment. Removing it would reopen a known risk of closing another issue and weaken existing tests. No expansion of closing syntax is required.
- Added: Apply confidentiality to the snapshot returned by GitLab at addition. The existing snapshot rule prevents later edits from silently replacing the maintainer's original task. A later change of confidentiality cannot retract content already imported.
- Known limits are the separate GitLab number spaces, moved issues returned as closed, issue-like incidents and tasks, incomplete coverage of server-specific closing syntax and verification against a fake server. Combined independent unusual events are outside this task. The accepted project limits in `AGENTS.md` remain in force.