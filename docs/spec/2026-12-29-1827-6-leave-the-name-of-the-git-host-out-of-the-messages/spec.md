<!-- fmt: off -->

## Goal
Make the messages written by the orchestrator outside the GitHub adapter correct for either git host, while keeping their meaning and the maintainer's commands unchanged.

## Scope
Change the wording of task notes, command output and errors, help, log lines and pause reasons in `src/commiteam/orchestrator/` outside `github.py`. Update the affected test expectations and add the requested check of text strings.

Keep the GitHub adapter and its errors, the `github` configuration key and messages about that key. Leave existing queue records, comments, code names and documentation alone. Adding GitLab, selecting a host name at runtime and changing the workflow are outside this task.

## Facts
- `docs/VISION.md` sections 4.4 and 4.8 and ADR 0026 separate the git host adapter from the rest of the orchestrator. `git_host.py` defines `GitHost`. `github.py` implements it and produces its own GitHub errors.
- Under `src/commiteam/orchestrator/`, `__main__.py` builds issue help, cancellation output and retry errors. `machine.py` builds a `send-back` error and names the `github` key when configuration changes. `token_command.py` builds two token errors. ADR 0006 protects credentials and ADR 0032 covers the configuration change.
- `base_move.py`, `evidence.py`, `next_commands.py`, `open_pull.py`, `publish.py`, `restart.py`, `revision.py` and `spec_folder.py` build the remaining affected messages. They include instructions about open PRs, changed branches, missing bases, publication and unconfirmed descriptions.
- `__main__.py` prints saved notes in `status`. `show.py` gets its next actions from `next_commands.py`. The two commands do not always show the same instructions.
- `src/commiteam/runner/config.py` and `tests/fixtures/config/config.yaml` use the key `github`. Neither needs a change.
- Affected expectations occur in `tests/test_base_move.py`, `tests/test_publish.py`, `tests/test_secret_store.py`, `tests/test_show.py`, `tests/test_text.py` and `tests/orchestrator/test_conflicts.py`, `test_loop.py`, `test_revision.py`, `test_spec_folder.py` and `test_vendors.py`. These files are open.

## Behaviour
- When the platform gives a PR action, it omits the host where the action is clear. For example, it says `Merge or close PR #7.` and `PR #7 stays open.` It keeps distinctions such as `may still be open` and `is already open`.
- When the platform describes an issue in command help, it says `an issue` or `this issue` and keeps the instructions about stdin, closing the issue and the default branch.
- When the host matters to the meaning, the platform says `the git host`, with normal sentence capitalization. For example, it says `the git host did not confirm the description of PR #7`, `Restore access to the git host` and `cannot read the git host token`.
- When a message includes a number, branch, commit, command, argument, alternative action or condition, the platform keeps it. It keeps `PR` and the existing order of actions.
- If a base disappears, a PR changes, a read fails, a previous head is still visible or an edit is unconfirmed, the platform gives the same diagnosis and recovery instructions in the new wording. It makes the same decisions about waiting, retrying and refusing commands.
- When the platform displays an old note, it keeps its saved words. When it builds new instructions alongside that note, it uses the new wording.
- When `github.py` supplies an error, the platform keeps that error, including GitHub where present. When a message refers to the configuration key, it spells it `github`.

## Promises
- New wording outside the adapter does not name GitHub. The requested test covers the text strings of all orchestrator modules except `github.py`, including literal text in formatted strings.
- The meaning, commands, numbers and `PR` stay the same. Updated message comparisons and existing workflow tests check them.
- GitHub-specific errors remain available through `github.py`. Existing adapter and error propagation tests cover this boundary.
- The `github` key remains usable and identifiable through the existing configuration contract and the diagnostic in `machine.py`.
- Old notes remain readable through the existing queue and display paths. No migration is needed.
- The `Makefile` target `make check` runs lint, formatting, strict type checks and the default tests.

## Acceptance criteria
1. Given a newly produced task note that tells the maintainer to merge or close PR #7, when `status` displays it twice, then both displays contain `Merge or close PR #7.` and retain the surrounding instructions.
2. Given a task for which `show` offers the merge or close action, when the maintainer views it, then the action uses the neutral wording and the same additional commands remain available under the same conditions.
3. Given the main help and the help for `add`, when the maintainer reads them, then the issue source, `--issue` and `--closes` have neutral descriptions with their existing meaning.
4. Given a PR that stays open, may still be open or is already open, when the platform reports it in command output, a task description or a log line, then it preserves the PR number and the degree of certainty without naming GitHub.
5. Given an affected refusal or recovery instruction, when the platform produces it, then it preserves the commands, task and PR numbers, branch and commit information, alternatives and stdin instructions that applied before.
6. Given a missing base, a reported base move that conflicts with the fetch, a previous head still visible or an unconfirmed description, when each event occurs separately, then the resulting reason identifies the git host where needed and the same stop, pause or recovery behaviour applies.
7. Given a failed PR read, when `retry` or `send-back` reports the failure, then its own instructions refer to access to the git host and retain the correct command and task number. Any included adapter error keeps its original wording.
8. Given a token command that fails or returns unusable output, when the platform reports either error, then it identifies the git host token and preserves the existing command name and diagnosis without exposing command output or credentials.
9. Given an existing note containing `on GitHub`, when the platform reads and displays it, then the saved wording is unchanged. Newly generated guidance uses neutral wording.
10. Given the current configuration, when the platform loads `github` or reports a change to that key, then it accepts the same key and names it explicitly in the diagnostic. Given an adapter error naming GitHub, when it is displayed, then the name remains.
11. Given all Python modules under `src/commiteam/orchestrator/` except `github.py`, when the new test examines their text strings, then it fails on `GitHub` in ordinary or formatted message text. It excludes docstrings and code names and permits only a short list of specific exceptions with a reason for each. Comments do not count as text strings. The current messages need no exception for the lowercase key `github`.
12. Given the existing message tests, when their expected wording is updated, then they retain their previous checks of meaning and behaviour. The engineer reviews the commits that introduced the affected expectations as required by `AGENTS.md`. `make check` passes.

## Assumptions
- Added: Apply the wording rule to text authored by the platform. Preserve inserted titles, feedback, branch names and external diagnostics even if they contain `GitHub`, to avoid corrupting information or hiding the cause of an error.
- Added: Keep the existing places where instructions appear. `status` shows the example through a newly saved note, while `show` can build it directly. Adding the instruction to every PR in `status` could offer an action in the wrong situation.
- Added: The list of allowed strings may be empty if no exception is needed. This prevents a broad exemption from hiding future messages.
- No task state, step or command changes. Combined unusual events remain outside scope under the shared definition of done.