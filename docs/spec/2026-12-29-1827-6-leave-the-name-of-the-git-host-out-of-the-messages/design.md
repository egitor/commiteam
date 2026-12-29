<!-- fmt: off -->

## Known limits

- **A note saved before this change still says "on GitHub"**, also when it is quoted inside a newer note (`Before the merge, it waited for a decision: ...`). Task: "The messages that the modules outside of `github.py` build do not name GitHub." The maintainer accepted this limit: "A note that is saved in the queue before this change keeps its old words."
- **A message can still contain "GitHub" if it includes an error of the adapter, a title, feedback or a branch name.** Example: `Cannot read PR #7: GitHub GET ...: ... Restore access to the git host and run ...`. The same sentence of the task stays true: the other modules build only the words around the inserted text. The task also says: "`github.py` keeps the name GitHub in its own errors."
- **The new test finds the exact spelling `GitHub` in one text string.** It does not find `github` (the key) or a name put together from several pieces. The task asks for "finds no "GitHub"", so its sentence stays true. No present message is built from such pieces.
- **Docs, comments, docstrings and code names still say GitHub.** Accepted: "Comments and names in the code may still say GitHub." and "The documents may still say GitHub." Docstrings are excepted in "Done when".

No limit loses work, removes a way to go on or makes a message untrue.

## Approach

Change only string literals, in place. Add no helper, host name, argument or constant. No signature, state, saved format or decision changes. No code compares or parses the affected words: `reason.py` builds only its own sentences again, and none of them names the host.

Rules for the words:

1. If the sentence is clear without the host, delete "on GitHub".
2. If it needs a subject or a place, write "the git host", with a capital only at the start of a sentence.
3. Keep everything else: commands, numbers, order, punctuation. Let `ruff format` and the line length decide where literals are split.

## Files to change in `src/commiteam/orchestrator/`

| File, place | New words |
|---|---|
| `__main__.py`, help of `add` | `... or from an issue` |
| `__main__.py`, `--issue` | `take the title and the text from this issue, not from a title and stdin, ...` |
| `__main__.py`, `--closes` | `close this issue when the PR merges into the default branch` |
| `__main__.py`, `_cancel` | `PR #N stays open.` |
| `__main__.py`, `_retry` | ``Restore access to the git host and run `retry N` again.`` |
| `machine.py`, `send_back` | ``Restore access to the git host and run `send-back N` again.`` |
| `token_command.py`, both errors | `cannot read the git host token: ...` |
| `open_pull.py`, `update_warning` | `the git host did not confirm the description of PR #N` |
| `open_pull.py`, `keep_pull` | `PR #N is already open` |
| `open_pull.py`, `pull_refusal`, base | ``Change the base back to BASE and run `send-back N` again, ...`` |
| `open_pull.py`, `pull_refusal`, head | `Merge or close the PR, or restore its branch to ...` |
| `publish.py`, `nothing_to_publish` | ``Merge or close it, or use `send-back N`.`` |
| `publish.py`, `update_refusal` | ``Merge or close the PR, then see `status`.`` |
| `publish.py`, pause after `base_moved` | `The git host reports that BASE moved, but the fetch shows the checked commit.` |
| `publish.py`, `_shows_update` | `the git host still shows the previous head` |
| `publish.py`, `_describe` | `the git host did not confirm the new text` |
| `base_move.py`, `nothing_left_refusal` | ` Merge or close PR #N.` |
| `base_move.py`, `base_move_where` | `BASE no longer exists on the git host (last checked base OLD)`. Keep the place here: the local branch can still exist. |
| `evidence.py`, `_unknown_author` | ``Merge or close PR #N. After a close, `retry N` ...`` |
| `next_commands.py`, `_finished_remark` | `PR #N may still be open.` |
| `next_commands.py`, `_pull_steps` | `Merge or close PR #N.` |
| `restart.py`, `next_step`, three texts | ``Merge or close PR #N, then see `status`.``; ``Merge or close PR #N, or send it back with ...``; `... or close the PR to start from zero.` |
| `revision.py`, `saved_refusal` | ``Merge or close PR #N, then see `status`.`` |
| `revision.py`, `tip_refusal` | ``or merge or close PR #N. See `status`.`` |
| `spec_folder.py`, `blocked_note` | `pull = f"PR #{task.pull}."` |

Do not change:

- `github.py`.
- The message `repo, state_dir or github changed in the configuration: restart the loop` in `machine.py`. It names the key.
- Comments and docstrings.

## The new test

New file `tests/orchestrator/test_host_name.py` (open through `tests/orchestrator/**`). It needs no `world`.

- `ALLOWED: dict[str, str]`: the exact text string mapped to the reason. It is empty now, with a comment that says what an entry needs. Do not invent an entry.
- `host_strings(source: str) -> list[str]`: no input and no output. It parses the source with `ast` and returns each `ast.Constant` of type `str` that contains `GitHub`, except docstrings.
  - A docstring is the first statement of a module, class, function or async function, if it is an `ast.Expr` with a string constant. Exclude that node by identity, not by its text, so an equal message elsewhere is still found.
  - `ast.walk` also reaches the literal parts of f-strings. Names, attributes, imports and comments are not string constants, so they need no exception.
- The main test finds the package folder from `commiteam.orchestrator.__file__`, not from the working directory. It reads all `*.py` files with `rglob` as UTF-8 and leaves out only the `github.py` directly in that folder. It asserts that `machine.py` is among the files, so an empty search cannot pass. It collects `(file, string)` for each string that is not in `ALLOWED` and expects an empty list, so a failure shows where to look.
- A small test of `host_strings` with source samples. Found: a plain string, the literal part of an f-string, an implicit concatenation, and a string after a docstring. Not found: docstrings of a module, class and function, a comment, `class GitHub`, an import of `GitHub`, and the string `github`.

## Data flow, errors and edge cases

The flow stays: a pure function or a step builds the text, the store saves it as a note or the command prints it, and `status` and `show` display it. No action outside is added or moved. The existing saves before a push, merge or edit, and the reads in a repeated step, stay as they are.

- Failed PR read in `retry` or `send-back`: the task stays unchanged as today, the command to repeat is in the text, and the adapter error is inserted unchanged.
- Missing base: still `Stop`. Base reported as moved while the fetch shows the checked commit: still `Pause`. Previous head still visible or text not confirmed: still the pending description pause, then a repeat.
- Failed token command: keep `from None` and do not add the output of the command, so no secret can appear.
- Old note: displayed as saved. Do not replace words at display time.

## Tests

Before you change an expectation, read the commit that added it (`git log -S`), as `AGENTS.md` asks. Change only the host words, keep each exact comparison exact, and name the change in the summary. Do not touch fake names such as `FakeGitHub`, simulated adapter errors (`no response after GitHub saved the body`) or `failure_reason("GitHub says: ...")` in `test_show.py`: they are not messages of these modules.

Expectations to update:

- `tests/test_text.py`, `tests/test_show.py`, `tests/test_publish.py`, `tests/test_base_move.py`, `tests/test_secret_store.py`
- in `tests/orchestrator/`: `test_spec_folder.py`, `test_loop.py`, `test_conflicts.py`, `test_vendors.py`, `test_revision.py`

By acceptance criterion:

1. In the test in `tests/orchestrator/test_spec_folder.py` that checks the note with a PR, or next to it: run `status` twice and find `Merge or close PR #1.` and the reason around it both times.
2. The updated tests of `show` in `test_show.py`, with their present lists of commands and with unusable roles.
3. New: `add --help`, with whitespace normalized, has the three neutral descriptions and no `GitHub`. Put it in `tests/orchestrator/test_commands.py`.
4. `test_show.py` for `stays open.` and `may still be open.`. For `is already open`, assert the log line in an existing test that cancels a task while its PR is opened, or call `keep_pull` in a small test.
5. The updated exact comparisons in `test_revision.py`, `test_publish.py`, `test_text.py` and `test_base_move.py`.
6. Missing base: `test_conflicts.py`. Previous head: `test_revision.py`. Text not confirmed: make the assertion in `test_warning.py` say `the git host did not confirm`. New: let the fake `merge` return `base_moved` while the base has not moved. Expect the pause with the new words, no merge, and a normal merge on the next try.
7. Extend the existing test with `cannot confirm that PR #1 is open` in `test_vendors.py` by the full instruction. For `send-back`, let the PR read raise an error with `GitHub` in it. Expect that error unchanged, the new instruction with the right task number, and an unchanged task.
8. `test_secret_store.py` and `test_loop.py`. The checks that no output is shown stay.
9. New, in `test_show.py`: a task that waits for a merge has a saved note with `on GitHub`. `show` prints the note unchanged and the new step `Merge or close PR #4.`.
10. In the test of `OtherDestination` in `test_configuration.py` or `test_publish.py`, match `github changed in the configuration` too. `tests/test_github.py` stays unchanged and proves the errors of the adapter.
11. The new file above.
12. `make check`. If it cannot run completely in the sandbox, report which part did not run.

## Risks

None that need a fact from outside.