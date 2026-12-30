<!-- fmt: off -->

## Known limits

- **More than 100 merge requests with the same source branch:** the platform can miss its own. Task sentence: "the platform finds the open one of this branch and uses it". Feedback round 1, point 2, accepts it: "with more than 100, the platform can miss its own merge request". No code, no test.
- **A new merge request is not in the list yet after a failed creation:** publication pauses for 30 minutes. Same task sentence. Feedback point 3 accepts it: "this case costs such a pause". The work is kept, and the next attempt searches first.
- **Quick actions inside code blocks are unproven.** The task accepts this: "the maintainer tries it. The protection against a merge is the server".
- **The merged commit has the text of GitLab**, so co-author lines can be missing. The task accepts this: "the merged commit gets the text that GitLab makes".
- **A task title that starts with `Draft:` makes a draft merge request.** GitLab then asks the maintainer to mark it as ready before the merge. Task sentence: "The maintainer reads it, merges it on the page of GitLab". It stays true: one more click on the same page, nothing is lost.
- **`Rebase` on the page of GitLab changes the head.** A later `send-back` is then refused, with the existing advice. Task sentence: "A task on GitLab goes the same way as on GitHub". It stays true: any foreign commit on a GitHub PR gives the same refusal, and the maintainer can still merge or close.
- **A missing or bad `ca_file` is reported at the first access, not when the configuration is loaded.** Task sentence: "the maintainer reads a message that names the file". It stays true: the first fetch of a task fails before any agent runs, and the note and the log name the file. `status` and `show` keep working.
- **`AGENTS.md` is closed, so it still names only `github.py` and the GitHub token.** No behaviour depends on it. The maintainer may add: only `gitlab.py` calls the GitLab API.

## Approach

Add one adapter, `gitlab.py`, behind the existing `GitHost`. The state machine, the queue and the description stay as they are. `config.yaml` chooses the host.

The git part (fetch, the push guards, the lease) must be the same rule for both hosts. It moves from `github.py` into a small module, `git_remote.py`. Rejected: a second copy, because a later fix of a push guard could miss one host. The REST code is not shared: its headers, answers and errors differ.

## Files

### `src/commiteam/runner/config.py`

- `class GitLab(_Strict)`: `url: str`, `project: str`, `token_command` (same type as for GitHub), `ca_file: HostPath | None = None`.
- Validator of `url`: `https://HOST[:PORT]`, port 1 to 65535, one trailing `/` allowed. Refuse user info, path, query and fragment. Return it in lower case without the slash. The message says what is allowed and does not repeat the value.
- Validator of `project`: at least two segments joined by `/`, each matching `[A-Za-z0-9_][A-Za-z0-9_.-]*`. No `.git` at the end, no slash at the start or end.
- `Config`: `github: GitHub | None = None`, `gitlab: GitLab | None = None`. One `model_validator(mode="after")` refuses both or none ("give exactly one of the keys github and gitlab"), and refuses `gitlab` with `merge: auto` ("on GitLab only the maintainer merges, set publish.merge: manual").

### `src/commiteam/orchestrator/git_remote.py` (new)

```python
class GitRemote:
    def __init__(self, url: str, host_name: str, env: Callable[[], dict[str, str]],
                 secrets: tuple[str, ...], unset: tuple[str, ...] = ()) -> None: ...
    def fetch(self, root: Path, base: str, ref: str) -> str: ...
    def push(self, root: Path, commit: str, branch: str, *, expected: str | None = None) -> None: ...
```

- Move the bodies of `fetch`, `push` and `_git` from `github.py` without a change of behaviour. `MissingBranch` uses `host_name`.
- `env` is called before each git process.
- `unset` runs git as `env -u NAME git ...`. GitHub passes nothing, so its command stays the same.
- Replace each secret in the text of a `RunError` and raise it `from None`. `process._hide` hides only whole values of the environment, not the token alone.
- Move the common environment (no global or system config, no askpass, no prompt, no hooks, no credential helper) into a helper here. Each adapter adds its own `http.*` settings.

### `src/commiteam/orchestrator/github.py`

`fetch` and `push` delegate. REST and merge code are unchanged. Add `pull_after_open(number, commit)`, which returns `self.pull(number)`, as today.

### `src/commiteam/orchestrator/git_host.py`

Add to the Protocol:

```python
def pull_after_open(self, number: int, commit: str) -> Pull:
    """Read a pull request right after its creation. It should show commit."""
```

It is needed because `pull_after_push` knows only the old commit, and a new PR has none. Say in the docstrings that an adapter may refuse `merge` and `issue` with a `RunError`, and that `mergeable` can be None.

### `src/commiteam/orchestrator/gitlab.py` (new)

`GitLab(url, project, token, ca_file: Path | None = None, *, remote: str | None = None)`.

**Git**
- Remote: `{url}/{project}.git`. Basic login: `oauth2:TOKEN`.
- Put `extraHeader`, `followRedirects=false` and `sslVerify=true` under `http.<full remote URL>.`. A general or equal setting in the clone of the maintainer then cannot win.
- With `ca_file`, set the variable `GIT_SSL_CAINFO`: it wins over the configuration of git.
- Pass `unset=("GIT_SSL_NO_VERIFY",)`: git switches the check off if this variable exists at all, so an empty value is not enough.

**TLS**
- `_context()` returns `ssl.create_default_context(cafile=...)`. Call it before each API request and in the `env` callable of git.
- Turn `OSError` (it includes `ssl.SSLError`) into `RunError("cannot use gitlab.ca_file PATH: ...")`. The path comes first, because notes are cut at 500 characters.

**API**
- `{url}/api/v4/projects/{quote(project, safe='')}/...`.
- The token is an unredirected header `PRIVATE-TOKEN`. Use an own `_NoRedirect` and a module function `_opener(context)`, which the tests replace.
- `ApiError(status)` for each error status, also 3xx. GitLab can send `message` or `error` as a text, a list or an object: show at most 500 characters, else the reason of the status. Replace the token and the login in every message.

**Methods**
- `_pulls(branch)`: one `GET merge_requests?source_branch=...&per_page=100`, without a state filter, because `state=opened` would leave out `locked`. Keep only entries with this exact `source_branch` and `source_project_id == target_project_id`.
- `find_pull`: `opened` and `locked` first, then the first other one. Return `iid`.
- `open_pull`: POST `source_branch`, `target_branch`, `title`, `description`. On `ApiError`, search once and return the open one. If there is none, or the search raises `RunError`, raise the first error. A lost connection is no status: raise it, and the next attempt searches first.
- `pull`: one read, no wait. `_pull(answer)` is a pure function that maps the states, `sha`, `target_branch` and `description or ""`, with `mergeable=None`. An unknown state, a missing `sha` or an unusable field is a `RunError`. So no reader ever takes a missing commit for a foreign one, and the refresh of the loop never blocks.
- `pull_after_push(number, old)`: at most 6 reads, 5 seconds apart. Go on only while the `sha` is missing, or the PR is open and still shows `old`.
- `pull_after_open(number, commit)`: the same loop, but go on while the PR is open and does not show `commit`. In both, a missing `sha` after the last read is a `RunError`. Any other error of a read is raised at once. Write the loop once, with a small pure predicate for "wait on".
- `edit_pull`: PUT only `description`, and map the answer.
- `merge`: always `RunError("on GitLab only the maintainer merges")`, no request. `issue`: always `RunError` with the "not possible yet" text, no request.
- Title: `docs/VISION.md` 4.3 says that a title never closes an issue. GitLab also knows `closing`, `fixing`, `resolving` and `implement(s|ed|ing)`, and allows `issue` and several spaces before the number. A pure function `_title(title)` in this module puts the reference of these forms in brackets before the POST. `pull_title` stays unchanged, so nothing changes on GitHub.

### `src/commiteam/orchestrator/__main__.py`

- Replace `_github` with `_git_host(config) -> GitHost`. It reads the token command of the chosen block and builds the adapter (`ca_file` with `expanduser()`). Use it in `_start_loop`, `_orchestrator` and `_add_issue`.
- `_add_issue`: after `check_issue_number`, refuse with `UserError` if `config.gitlab` is set, before the token command runs: "`add --issue` is not possible yet with a GitLab project. Give a title and the text on stdin, and `--closes NUMBER`." Put the text into a pure function in `issue.py`.

### `src/commiteam/orchestrator/machine.py`

`_reload` also compares `config.gitlab`. Message: "repo, state_dir, gitlab or github changed in the configuration: restart the loop". In this order the existing test still matches.

### `src/commiteam/orchestrator/open_pull.py` and `publish.py`

- `OpenPull.opened_pull(task)` calls `pull_after_open(task.pull, _head(task))`.
- `_accept_pull` gets the `Pull` as a parameter. `_open_new_pull` passes `opened_pull(task)`, `_put_on_pull` passes `publish_pull(task)`. Nothing else in the step changes.

### `pyproject.toml`

Only the comment at `S310`: a URL starts with a constant https address or with one that the configuration checked.

### Documents

- `docs/VISION.md`: 4.3 (browser merge, title), 4.4 (both hosts, on GitLab only a human merges), 4.7 (issues only from GitHub), the table in 4.8, and the risk row about branch protection. The sentence in 4.8 that plugins come with the second implementation is not true any more: say that the key in `config.yaml` chooses the git host.
- ADR 0006 (GitLab token, REST through the standard library) and ADR 0032 (`gitlab` ends the loop too). New ADR 0037: GitLab as the second host, only the maintainer merges, and why.
- `README.md` and `demo/README.md`: the choice of the host, `merge: manual`, a token with the role Developer and the scope `api`, protected `main`, `ca_file`, no `add --issue` yet. `demo/config.yaml`: the `gitlab` block as a comment with all four values.
- Correct code comments that become false, for example in `git_host.py`, `token_command.py` and `pull_text.py`.

## Actions outside and their repeat

| Action | Saved before | How the repeat sees it |
|---|---|---|
| First push | commit, branch, check run | `find_pull` first. The same push again is no error |
| Creation | the same | `find_pull` at the next start, or the one search after an error status |
| Push of a revision | `pull_head` | `sha` of the PR. If it is still the old one, the same push with the lease is repeatable |
| Edit of the description | PR number | Compare the saved description first |

No action merges.

## Errors and edge cases

- Missing commit after the wait: `RunError`, `publish` pauses for 30 minutes, and the number of the PR is already saved.
- The old commit stays after a revision push: the existing "still shows the previous head" pause.
- Another commit after the creation and the wait: the existing `other_head` stop.
- Only forks in the answer: as if there were no PR.
- Bad TLS or a redirect: fetch and `ls-remote` both fail, so the first error stays and is no `MissingBranch`.
- `config.yaml` becomes wrong during the loop: the wait of ADR 0032, unchanged.

## Tests

Numbers are the acceptance criteria.

- **`tests/test_roles.py`** (2, 4, 5, 6): valid blocks with a port, subgroups and a trailing slash; both keys, none; http, a path, user info, a missing field; `auto`. Errors show no value.
- **`tests/test_git_host.py`** (10): run `host` and `api` for both hosts, with a small fake for each. Tests that call `merge()` or `issue()` use GitHub only. Keep all `push` marks and assertions. The patch point of `call` moves to `git_remote`; the same in `tests/test_github.py` (1).
- **`tests/test_gitlab.py`**:
  - 3: the exact API address, the git remote and the port.
  - 14: forks beside the own PR, forks alone, open first, exactly one request.
  - 15: each state and an unknown one.
  - 17: creation errors 409 and 401 with a found PR, with none, and with a failed search. The first error is shown.
  - 18: empty then right, old then right, always empty, always old, and a PR that ended.
  - 23: a 301 of the API makes no second request; git has `followRedirects=false`; an error that echoes the token or the login is cleaned.
  - 24: the context has the certificate, `CERT_REQUIRED` and `check_hostname`; git gets `GIT_SSL_CAINFO`; `GIT_SSL_NO_VERIFY` and `http.sslVerify=false` in the clone do not count; a missing and an unusable file are named. Use a public test certificate in `tests/fixtures/`, no private key.
  - Titles with the closing words of GitLab.
  - `merge()` and `issue()` send no request.
- **`tests/test_flow.py`** (11, 12, 13, 16, 19): the real adapter on a fake GitLab API and a local remote, with the existing replacement of `push`. One task until the maintainer merges on the fake; one with `send-back`, where the second `send-back` is refused and the first feedback stays; one close; one creation with a lost answer that is found after the pause without a second PR. Assert that no request path ends with `/merge`.
- **`tests/orchestrator/`**:
  - 7: a changed `gitlab` block and a change from `github` to `gitlab` end the loop; a wrong block waits.
  - 8: `add --issue` with GitLab runs no token command, sends no request and adds no task.
  - 9: `--closes` with GitLab. The existing correction tests cover the text without a report.
  - 18: `World` with a missing commit after the creation pauses and does not blame anybody. Add `pull_after_open` to `FakeGitHub`.
  - 20, 21: the existing tests of revisions and moved bases use only `GitHost`, so they count for both hosts.
- **`tests/test_pull_text.py`** (22): texts with `/merge`, inner fences, `\r` and `\r\n` in the task, plan, feedback, summary, review, conflicts and file names. For the full, the shortened and the corrected description, no line outside a block starts with `/`.
- **`tests/test_demo.py`** (25): the commented `gitlab` block, put in place of `github`, loads.
- 26: `make check`. `push` and `sandbox` tests stay for the host; report them as not run.

## Risks

The documentation of GitLab could not be opened from this sandbox (network policy), so these points are from memory or open. The maintainer checks them on a test project:

- **Closing words in code blocks.** GitLab may read `Closes #5` inside a code block of the description, for example in the quoted task, and close that issue at the merge. Check: a merge request with this line in a code block, merged into the default branch. If the issue closes, a new task is needed.
- **The closing words in titles.** Compare the list above with the closing pattern in the documentation of GitLab. A wrong word only adds brackets to a title.
- **The saved description.** If GitLab changes the text when it saves it, for example by taking out a quick action, the platform does not get its confirmation and pauses. Check: one real merge request with a line `/label x` in a code block, and compare the text.