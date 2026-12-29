<!-- fmt: off -->

## Known limits

- **Forms outside the agreed grammar go to GitHub as today** (`Fixes:#42`, `Fixes GH-42`, two spaces, a full link, hidden characters, the `#43` in `Fixes #42, #43`). Touched sentence: "have no closing form". It stays true, because the maintainer defined the closing form exactly. Accepted in the task ("Other forms ... go to GitHub as today") and in round 1, point 4.
- **Each change adds two characters, so a title with very many closing forms can get too long for GitHub, which then refuses it.** Touched sentence: "The titles that the platform sends to GitHub ... have no closing form". It stays true. Accepted in round 1, point 4: "A title can have so many closing forms that the change makes it too long for GitHub. Nothing new is done for it."
- **A closing form in the engineer's commit text still closes an issue.** Touched sentence: "The title does not close another issue after the merge". It stays true, because it speaks only of the title. Accepted: "The rest of the text of the merged commit comes from the engineer. A closing form there stays."
- **A title given by hand no longer closes an issue.** Accepted: "This holds also for a title that the maintainer gives by hand. To close an issue, the maintainer uses `--closes`."
- **PRs that are already open keep their title.** The commit title of a later automatic merge is safe, because it is built from the queue. Excluded by the task: "A title that somebody changes on GitHub, and PRs that are open already."
- **Nobody has tried on the real GitHub that `Fixes (#42)` closes nothing.** Accepted: "The tests check what the platform sends. Nobody tries it on the real GitHub."

## Approach

Put the reference of each closing form in brackets: `Fixes #42: the total is wrong` becomes `Fixes (#42): the total is wrong`. Every word and number stays, in the same order. The saved title never changes. It is transformed only where it is sent.

Two pure functions in `publish.py`, next to `merged_text`, build the two outgoing titles. That module already owns `TITLE_LENGTH` and decides what reaches the base branch, so no new module is needed. `github.py` stays a plain adapter.

`status` and `timeline` use the function that `show` already uses for its title.

## Files to change

**`src/commiteam/orchestrator/publish.py`**

- A compiled pattern for the closing form. This one was tried against the examples of the specification:
  `(?<!\w)(?ai:(close[sd]?|fix(?:es|ed)?|resolve[sd]?)(:?) )((?:[A-Za-z0-9-]+/[A-Za-z0-9._-]+)?#[0-9]+)`, replaced by `\1\2 (\3)`.
  - The flags `a` and `i` must stay inside the group of the word. A global `re.ASCII` would make `\w` ASCII only, and `жfix #42` would be changed. `re.IGNORECASE` without `a` would also accept `ſ` as `s`.
  - Use `[0-9]`, not `\d`.
- `_without_closing_forms(title: str) -> str`: **repeat the replacement until the text no longer changes.** One pass is not enough. In `Fix #42fixes #43` the second word follows a digit, so it is no form at first. The new `)` before it makes it one: `Fix (#42)fixes #43`. The loop gives `Fix (#42)fixes (#43)`. It ends, because each pass puts at least one more reference in brackets and a reference in brackets never matches again. Give the reason in a short comment.
- `pull_title(title: str) -> str`: cut to `TITLE_LENGTH` first, then remove the closing forms. The order matters: the rule is about the text that GitHub gets, and a cut after the change could remove a bracket.
- `merged_title(title: str, pull: int) -> str`: `f"{pull_title(title)} (#{pull})"`. The suffix cannot create a form, because a bracket stands before its `#`.
- `_open_new_pull` uses `pull_title(task.title)`. `_merge` uses `merged_title(task.title, task.pull)` and passes the result to `github.merge` and to `_merged_text`, as today. So the fallback for an empty engineer message gets the safe title without more code.

**`src/commiteam/orchestrator/__main__.py`**

- Import `_value` from `show.py`. Modules here already share helpers with an underscore. Do not copy the rule and do not use `_one_line` from `text.py`: it treats tabs and other characters in another way.
- `_line`: `_value(task.title)` instead of `task.title`.
- `_timeline`: `_value(store.get(id).title)` in the heading.
- Nothing else in the two outputs changes, also not the notes.

**`docs/VISION.md`**: at the paragraph about the text of the final commit (line 124), add one or two sentences: the platform puts the number of a closing form in the title of a PR and of a merged commit in brackets, so only `Closes #N` in the description closes an issue. Do not repeat the grammar there.

**Unchanged:** `store.py`, `agent_input.py`, `pull_text.py`, `digest.py`, `github.py`, `show.py`. No closed file is needed, and there is no new ADR: no decision of the project changes.

## Data flow

- Queue `task.title` (original) -> `pull_title` -> `GitHost.open_pull(title=...)`
- Queue `task.title` + `task.pull` -> `merged_title` -> `GitHost.merge(title=...)` and the fallback of `merged_text`
- Queue `task.title` -> `_value` -> `status`, `timeline`
- Queue `task.title` -> agents, unchanged
- `task.issue` -> `Closes #N` in the description, unchanged

## Errors and edge cases

- **Crash or lost reply when the PR is opened.** The task and its branch are saved before. The repeated step looks for the PR with `find_pull`, and `open_pull` finds an open one after a 422. If it must open the PR again, the same saved title gives the same result.
- **Crash or lost reply at the merge.** The number of the PR is saved before. The repeated step reads the PR and sees that it is merged. If the merge must be sent again, the title is the same.
- **No double change.** Each attempt starts from the saved original, and the function leaves its own result as it is.
- **Cut at character 200.** If only `fix #` is left, it is no form and stays. If the first digit is character 200, it is a form and is changed.
- **Old records** need no upgrade: both rules work when the title is sent or printed.

## Tests

`tests/test_publish.py`, plain values (AC = acceptance criterion):

- One parametrized test of `pull_title` and `merged_title` with exact results (AC 2-14): the nine words once each; `FIXES: owner/repo#42`; `Fix #42 and ReSoLvEs: owner/repo#43`; `Hot-fix #42`; `(fixes #42)`; `Fix #42nd street`; and `Fix #42fixes #43`, which guards the loop. Call `pull_title` on each result too: it stays the same (AC 21).
- Unchanged titles (AC 15): `Prefix #42`, `Fix the total of #42`, one word after a letter of another alphabet such as `жfix #42`, and an ordinary title longer than 200 characters. Compare with `title[:200]` and `f"{title[:200]} (#50)"`.
- The limit of 200 characters (AC 16): the first digit at character 200 and at character 201, with more text after it that must not appear.
- Fallback (AC 20): `merged_text("", merged_title("Fixes #42", 50), [])` gives the safe title, and a message with `Fixes #42` in its body keeps it.

`tests/orchestrator/test_issue.py`, whole loop with the fake GitHub:

- Issue 9 with the title `Fixes #42: the total is wrong`, `add --issue 9`, run until `merged` (AC 1, 19). Check `pulls[1]["title"] == "Fixes (#42): the total is wrong"`; the title in `merges[0]` is the same with ` (#1)`; the only closing line outside the blocks of the description is `Closes #9` (use `outside_blocks` and `CLOSING` as the tests there do); `world.task().title` is the original; the input of an agent has the original title in its quote.
- A title given by hand with a closing form, with `--closes 9` and without it (AC 17). Without it, no closing line stands outside the blocks of the description. A run until the PR is open is enough if it also checks `merged_title` for the same title.

`tests/orchestrator/test_status.py`:

- A saved title `\x1b[31mred\x1b[0m` with U+202E (AC 18). `status`, `timeline` and `show` all have the exact text `[31mred[0m` with the rest of the title, and neither ESC nor U+202E is in the output. Call `status` and `timeline` twice, and compare the title in the queue with the original.

Existing tests stay as they are, for example `(1, tip, "Add zero (#1)")` in `test_loop.py`. The existing crash tests of the publish step cover the recovery. Run `make check` at the end (AC 22).

## Risks

The documentation quoted in the task does not say how GitHub reads `Fixes (#42)`. To check it later, merge a commit with this title in a private test repository and see if the issue stays open. The task does not ask for this check.