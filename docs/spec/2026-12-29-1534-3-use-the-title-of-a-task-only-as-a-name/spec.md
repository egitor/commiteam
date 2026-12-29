<!-- fmt: off -->

## Goal
Use a task title as a readable name without allowing the specified closing forms in GitHub titles or terminal controls in `status` and `timeline`.

## Scope
Apply the GitHub rule to new PR titles and platform-generated squash commit titles, for both imported and manually entered tasks. Apply the terminal rule to the title in each status row and timeline heading, including saved tasks. Keep the original title in the queue and agent inputs.

Leave existing PR titles, edits on GitHub, mentions, links, engineer-written commit text, other terminal fields, the digest and the workflow unchanged. No closed file needs to change.

## Facts
- `src/commiteam/orchestrator/__main__.py` passes the imported title and issue number, or the manual title and optional `--closes` number, to the store. `store.py` accepts a nonempty single-line title and saves it unchanged. `agent_input.py` includes it in the quoted task under ADR 0024.
- `src/commiteam/orchestrator/publish.py` takes the first 200 characters for a new PR and appends ` (#N)` for the squash commit, where N is the PR number. `github.py` sends `title` and `commit_title` separately from the description and commit message. `merged_text` also uses the commit title as a fallback when the engineer's message has no text.
- `src/commiteam/orchestrator/pull_text.py` builds `Closes #N` from the saved issue number. ADR 0028 governs description writes. `docs/VISION.md` section 4.5 describes the engineer's commit text. ADRs 0017 and 0026 govern publication and repeated actions.
- `src/commiteam/orchestrator/__main__.py` prints raw titles in `_line` and `_timeline`. `show.py` uses `_value`, which normalizes line endings to spaces, preserves tabs and removes other control characters, surrogates and the listed bidirectional controls. `digest.py` already formats titles separately. ADRs 0022 and 0033 cover timeline history and read-only reports.
- `src/commiteam/runner/config.py` gives the repository character sets. `tests/orchestrator/test_issue.py` already exercises issue import through merge with a fake GitHub. `tests/test_show.py` covers terminal cleaning. `Makefile` defines `make check`.

## Behaviour
When the platform opens a PR, it considers the first 200 characters of the saved title. When it sends a squash commit title, it uses the same readable title with the existing ` (#N)` suffix. The complete outgoing titles contain no closing form.

When a closing form occurs, the platform makes it cease to be a closing form while keeping its words, owner and repository if present, and number readable and in order. It does this for every occurrence and preserves surrounding text. For example, `Fixes (#42): the total is wrong` and `Fixes (#42): the total is wrong (#50)` are acceptable results for the example and PR 50. The exact punctuation is free.

A closing form begins at the start of the title or immediately after a character other than a Unicode letter, digit or underscore. Its word is `close`, `closes`, `closed`, `fix`, `fixes`, `fixed`, `resolve`, `resolves` or `resolved`, with any combination of uppercase and lowercase English letters. Next come zero or one colon, exactly one ordinary space U+0020, and either `#[0-9]+` or `[A-Za-z0-9-]+/[A-Za-z0-9._-]+#[0-9]+`. The digits have no right boundary requirement.

When the outgoing title has no such form, the platform sends exactly the title it sends today. When a task has an issue, its PR description keeps the existing `Closes #NUMBER` line. A title alone never supplies a linked issue. When the engineer supplied commit text, its closing forms stay. When the existing empty-message fallback uses the generated title, it uses the safe commit title.

When `status` or `timeline` displays a title, the title has exactly the single-line representation used by `show`, without the GitHub transformation or the 200-character cut. Other fields retain their current formatting. Reading or publishing a task never changes its saved title or the title quoted to agents.

If publication is interrupted or a reply is lost, existing recovery still checks the host first. Any title sent again for the same task and PR has the same result. An existing PR is not retitled. No new state, command, refusal or recovery step is introduced.

## Promises
- Both outgoing titles lack every specified closing form while remaining readable — the maintainer's exact grammar and assertions on both outgoing fields establish this. The task guarantees the text sent, not GitHub's interpretation of other text.
- Titles without a match stay unchanged — exact comparisons against the current 200-character prefix and PR suffix establish this.
- The task's own closing line stays intact — `pull_text.py` uses the independently saved issue number, checked in the loop test.
- Both terminal commands follow `show` — compare their displayed title with `show.py`'s single-line value for the same saved input.
- Queue and agent titles remain original — check the stored value and quoted task input against the source title under ADR 0024.
- Repetition preserves the result — the saved source title and PR number remain available on every attempt. ADR 0026 keeps text decisions independent of external actions.
- Verification uses plain values, one complete loop with a fake host and the existing `make check` target. No live GitHub test is required.

## Acceptance criteria
1. Given issue 9 titled `Fixes #42: the total is wrong`, when `add --issue 9` runs through the loop to merge with a fake GitHub, then the new PR title and squash commit title preserve the readable words and number without the closing form, the latter ends with the actual PR number in ` (#N)`, and the PR description has the operative line `Closes #9` without an added closing instruction for 42.
2. Given the plain title `close #42`, when prepared for GitHub, then the closing form is removed and the word and number remain readable.
3. Given `closes #42`, when prepared for GitHub, then the same holds for `closes` and 42.
4. Given `closed #42`, when prepared for GitHub, then the same holds for `closed` and 42.
5. Given `fix #42`, when prepared for GitHub, then the same holds for `fix` and 42.
6. Given `fixes #42`, when prepared for GitHub, then the same holds for `fixes` and 42.
7. Given `fixed #42`, when prepared for GitHub, then the same holds for `fixed` and 42.
8. Given `resolve #42`, when prepared for GitHub, then the same holds for `resolve` and 42.
9. Given `resolves #42`, when prepared for GitHub, then the same holds for `resolves` and 42.
10. Given `resolved #42`, when prepared for GitHub, then the same holds for `resolved` and 42.
11. Given `FIXES: owner/repo#42`, when prepared for GitHub, then the qualified closing form is gone and `FIXES`, `owner/repo` and 42 remain readable.
12. Given `Fix #42 and ReSoLvEs: owner/repo#43`, when prepared for GitHub, then both forms are removed, both references remain readable and the intervening text stays.
13. Given the plain values `Hot-fix #42` and `(fixes #42)`, when prepared for GitHub, then the forms after the hyphen and opening bracket are changed and the surrounding text stays.
14. Given the plain value `Fix #42nd street`, when prepared for GitHub, then the form is changed and `nd street` stays after the readable number.
15. Given any title without a specified form, including `Prefix #42` and `Fix the total of #42`, when prepared for GitHub, then the outgoing titles equal the current prefix and that prefix with the existing PR suffix respectively.
16. Given a long title, when the first digit of a closing form is character 200, then that form is changed. Given the first digit at character 201, when prepared for GitHub, then the incomplete form in the prefix stays unchanged. Neither result includes source text beyond character 200.
17. Given a manual title containing a closing form, when published with `--closes 9` or without `--closes`, then both outgoing titles follow the same rule as imported titles and only the linked task gets `Closes #9` from the platform.
18. Given a saved title containing `\x1b[31mred\x1b[0m` and U+202E, when `status` and `timeline` print it, then both show the same title as `show`, with `[31mred[0m` visible and neither ESC nor U+202E present. Repeated reads give the same title, including for previously saved records.
19. Given a title with a closing form and terminal controls, when the task is displayed, passed to an agent and published, then the queue and quoted agent input retain the original title, the terminal keeps the readable closing words and reference, and GitHub receives only the specified closing-form changes.
20. Given an engineer's commit body containing a closing form, when the platform merges, then that text stays unchanged. Given an empty engineer message, when the title supplies the fallback text, then it is the same safe title sent for the merge.
21. Given the same saved task and PR number, when a title is prepared again after an interrupted attempt, then it equals the first result and no change is applied twice.
22. Given the completed change, when `make check` runs, then lint, formatting, strict type checks and the default tests pass without weakening existing checks or using live GitHub.

## Assumptions
- Added: Keep text outside matched spans intact to prevent unrelated parts of the name from being lost. The example punctuation is illustrative.
- Added: Cover the existing empty-message fallback to prevent the original title from reintroducing a closing instruction in platform-generated commit text. This does not change engineer-written text.

## Summary of accepted limits
Forms outside the agreed grammar pass through as today. In `Fixes #42, #43` only `Fixes #42` is a closing form. Expansion may exceed GitHub's title limit and gets no new handling. The task makes no guarantee about edits on GitHub, existing PR titles or closing instructions in engineer-written text. Combined unusual events and upgrades during unfinished work remain outside scope under the project rules.