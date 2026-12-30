<!-- fmt: off -->

## Known limits

1. **The number of a merge request gives another issue or status 404, never "this is a pull request".** Touches "by the same rules and with the same messages as for GitHub". Accepted by the maintainer: "the platform cannot say 'this is a pull request'". `add` prints the task ID, and `status` shows the title, so a wrong number is visible and `cancel` works.
2. **An issue that moved to another project is refused as closed.** Accepted: "An issue that moved to another project is closed on GitLab, and is refused as closed." The message is true, and the maintainer can add the text by hand.
3. **Incidents and tasks of GitLab are taken like an issue.** Accepted in the task with these words: "are taken like an issue".
4. **Confidentiality counts at the moment of the read.** An issue that becomes confidential later stays in the task. Touches "A confidential issue is refused". This is still true: the refusal is a rule of `add --issue`, and at that moment the issue was not confidential. The task is a snapshot on GitHub too. The maintainer can `cancel` it.
5. **A title can still close another issue through a form that the adapter does not know, for example a pattern that the server configures.** Accepted: "The harm is small: an issue can be opened again." The adapter already puts the number of `Implementing #42` in brackets, so the platform does more here than the task says. This stays unchanged.
6. **Only a fake GitLab is tested.** Accepted: "The tests use a fake GitLab. The maintainer tries the real one later."

## Approach

`add --issue` already works through `GitHost.issue()`. Remove the refusal for GitLab, and implement `GitLab.issue()` with one GET. The path after it (`issue_refusal`, `store.add`, `comments_note`, `Closes #N`) stays as it is.

The adapter refuses a confidential issue itself: it raises `RunError` and returns no `Issue`. So the title and the text never leave the adapter, and no caller can forget the check. The rule and its messages are a pure function in `issue.py`, which `gitlab.py` already imports. Alternative not taken: a field `confidential` in `Issue`. GitHub has no such thing, and the content would travel further than needed.

## Files to change

**`src/commiteam/orchestrator/issue.py`**
- Delete `GITLAB_REFUSAL` and `host_refusal`.
- Add `confidential_refusal(number: int, confidential: object) -> str | None`:
  - `confidential is False`: return None. Only the JSON boolean counts, so do not use `==` or truthiness (`0 == False`).
  - `confidential is True`: `the issue #12 is confidential. The text of a task goes into the repository and into the description of the PR, and more people can read it there.`
  - anything else, also None for a missing field: `GitLab does not say clearly that the issue #12 is not confidential, so it is refused. The text of a task goes into ...` (same reason; share the sentence).

**`src/commiteam/orchestrator/gitlab.py`**
- `GitLab.issue(number) -> Issue`: `self._api("GET", f"issues/{number}")`. On `ApiError`, raise `RunError(_issue_problem(number, error.status, str(error)))` with `from None`, as the other errors of this adapter do. Then `return _issue(answer, number)`.
- `_issue(answer: Any, number: int) -> Issue`, pure, in this order:
  1. Not a `dict`: `RunError("GitLab GET issues/12: the answer is not an issue")`.
  2. `confidential_refusal(number, answer.get("confidential"))`: raise `RunError(reason)`. It comes before every other check, so it wins over closed, empty and unusable fields.
  3. Match `title: str`, `description: str | None`, `state: "opened" | "closed"`, `user_notes_count: int`. Return `Issue(title, (description or "").replace("\r\n", "\n"), closed=state == "closed", is_pull=False, comments=count)`. `description` must be present; null means no text.
  4. Otherwise the same error as in 1. Never put the answer into a message.
- `_issue_problem(number, status, message) -> str`, pure:
  - 404: `GitLab does not give the issue #12. Status 404 can mean that the issue does not exist or that the token may not read it. {message}`.
  - every other status: `message` unchanged. `_api` already gives `GitLab GET issues/12: status 403: ...` with the secrets hidden. No advice about permissions.
- Remove the import of `GITLAB_REFUSAL`. `merge()` stays refused, `_title` stays unchanged.

**`src/commiteam/orchestrator/__main__.py`**
- In `_add_issue`, delete the call of `host_refusal` and its import. Keep the order: arguments, `check_issue_number`, token, read, `issue_refusal`, `store.add`, print the ID, print the note.

**`src/commiteam/orchestrator/git_host.py`** (comments only)
- `Issue.is_pull`: GitHub counts a pull request as an issue too. On GitLab it is always False, because the numbers are separate.
- `GitHost.issue`: drop "also if the adapter cannot read issues yet". Say that `RunError` also comes for an issue that is confidential, or that may be.

**Documentation** (each fact in one place)
- `docs/VISION.md`, section 4.7, "Tasks": from a GitHub or GitLab issue that the maintainer names. Put the rule here: a confidential GitLab issue, or one that GitLab does not clearly call not confidential, is refused, with the reason. Section 4.8, table row "Task source": GitHub or GitLab issue. Do not change "Next" and "Later".
- `README.md` line 41: delete the sentence "On GitLab, `add --issue` is not possible yet."
- `demo/README.md` line 43: replace it with one short line: `add --issue NUMBER` takes an issue of the project, but no confidential one, with a link to the VISION section.
- No new ADR. ADR 0037 stays true. `docs/spec/` is history: do not edit old folders.

## Data flow

`add --issue 12` -> `check_issue_number` -> `_git_host(config)` (token) -> `GitLab.issue(12)` -> `_issue` / `confidential_refusal` -> `Issue` -> `issue_refusal` -> `store.add(..., refuse_same_issue=True)` -> ID on stdout -> `comments_note` on stderr. Later, `pull_text.closing_line(task.issue)` writes `Closes #12`.

## Errors and edge cases

The only new outside action is a GET. It changes nothing, so nothing must be saved before it.

- Token command fails, no network, bad certificate, answer is not JSON: the `RunError` of today, exit code 1, queue unchanged. The same command works later.
- Redirect (project renamed): `NoRedirect` gives status 301 as an error, and the token does not follow.
- Crash before the commit in `store.add`: no task. Crash after it, before the ID is printed: the task is in `status`, and a repeated command is refused with "task 1 is not finished and closes the issue #12 already".
- The same command again: refused while the task is unfinished, a new task after `merged` or `cancelled`.
- The title breaks the rule of the store (for example several lines): the existing `ValueError` message, no task.
- Text of a colleague with lines such as `/merge` or `Closes #5`: it is in a code block in the description, as today for every task text (ADR 0037, `_block`). No change.

## Tests

Numbers in brackets are the acceptance criteria.

**`tests/test_git_host.py`**: `FakeGitLabApi` answers `GET {SERVER}/api/v4/projects/owner%2Fname/issues/9` with `title`, `description`, `state: opened`, `confidential: false`, `user_notes_count: 2`. Remove `@only_github` from `test_issue_is_read_as_often_as_asked`. Correct the module docstring: only `merge()` is just for GitHub. [15]

**`tests/orchestrator/test_gitlab_adapter.py`**
- Split `test_merge_and_issue_send_no_request`: keep the merge part with `api.requests == []`, drop the issue part (promise of commit 357b8aa, replaced by this task; say so in the summary).
- `issue()` sends exactly `GET .../issues/9` for the configured project; CRLF becomes LF; null description becomes `""`; `closed` is mapped. [1, 14]
- Refusal with `confidential`: true, missing, null, `"false"`, `0`. The title and the text are not in the message. One case is confidential and closed. [5, 6]
- Unusable answers: a list, a missing `user_notes_count`, an unknown `state`, with `confidential: false`. The message says that the answer is not an issue.
- Status 404 names GitLab, #9, 404 and both causes. Statuses 301, 401, 403 and 500: the message has the status, and neither "Issues: Read" nor the sentence about 404. A token in the error text is hidden. [7, 8]

**New `tests/orchestrator/test_gitlab_issue.py`**: the command with the real adapter and a fake HTTPS answer. Use `use_gitlab` (from `test_gitlab.py`, or move it to `world.py`), `use_token`, `output`, and a stdin that must not be read.
- An open issue: `(0, "1\n", "")`, saved title, text and number 12, one GET. [1]
- Comments 0, 1 and 3: no note, the singular note, the plural note. [9]
- Closed, closed with an empty text, and open with a null, empty or whitespace text: the exact `Error: ...` lines, no task. [3, 4]
- Confidential, field missing, 404, 500, connection error: exit code 1, empty stdout, one line on stderr, no task. Then an eligible answer: the same command adds the task. [5, 6, 7, 8, 10]
- A second time: refused while the task is unfinished, for a task from `--issue` and from `--closes`; after `cancel`, a new task. [11]
- Crash after the commit: patch `comments_note` or `print` to raise once after `store.add`; the retry is refused, and there is one task with one timeline entry `added`. Crash before the commit: `store.add` raises once; no task, and the retry adds one. [12]
- `--after 1 --allow-protected` with another task in the queue: both values are saved, the other task is unchanged. An unknown `--after` adds nothing. [13]
- `--issue 0`, `--issue 9 --closes 9`, and a title with `--issue`: refused before a token or a request. [13]

**`tests/orchestrator/test_gitlab.py`**: delete `test_add_issue_is_not_possible_yet`. The tests above replace it.

**`tests/test_flow.py`**: `FakeLab` gets a dict of issues and `GET issues/N`. One whole run: `main([... "add", "--issue", "12"])`, then change and close the issue in the fake, then the steps to `waits_merge`. Check the saved title and text in the task and in the input of an agent, the line `\nCloses #12\n` in the description, exactly one `GET issues/12` in `lab.sent`, and `assert_nothing_was_merged`. [2]

The GitHub tests in `tests/orchestrator/test_issue.py` and the title tests stay unchanged. Run `make check`. [16]

## Risks

- The field names come from the documentation of GitLab that the task quotes. If a real server leaves out a field, the command refuses with a clear message and adds nothing. Check: the maintainer runs `add --issue` once on a real open issue with a comment, and once on a confidential one.