<!-- fmt: off -->

## Known limits

- The fetch into the maintainer's repository also starts no cleanup any more, because both fetches share `_fetch`. The maintainer accepted it in the task: "The fetch into the repository of the maintainer may also start no cleanup. The maintainer's own git commands still do it."
- Another reason for a failed removal of the temporary folder still ends the loop with an error. Accepted in the task: "Another reason for a failed removal of the temporary folder is handled as today." The sentence "The end of a run does not depend on a cleanup of git" stays true, because this limit is about other reasons.
- git commands inside the sandbox still start their cleanup, in the sandbox's own clone. Accepted in the task: "git commands that an agent runs inside its sandbox are not changed." In the tests, the fake sandbox does the same in its own folder. This is not the temporary clone of the host, and the task excludes "The cleanup of git in the tests' own repositories".

## Approach

Add `--no-auto-maintenance` to the shared options in `_fetch` in `src/commiteam/runner/run.py`. This is the option that `github.py` already uses.

I traced a whole `run()` with `GIT_TRACE2_EVENT`, real git 2.47.3 and the fake sandbox. The host runs these git commands in the temporary clone: clone, rev-parse, fetch, rev-list, diff-tree, cat-file and update-ref. Only the fetch started `git maintenance run --auto --quiet --detach`. With the option, neither fetch started it.

Alternatives, not chosen:
- `maintenance.auto=false` in the config of the clone: this changes the repository that is given to the sandbox.
- The option only for the fetch into the clone: this needs a second path through `_fetch`, and the maintainer accepted the effect on both.

## Files to change

- `src/commiteam/runner/run.py`, `_fetch`: add `"--no-auto-maintenance"` to `options`. Add a short comment with the reason: a cleanup in the background could write into the temporary clone while it is removed. Keep `fetch.fsckObjects=true`, `--quiet`, `--no-tags`, `--no-recurse-submodules` and `*extra` as they are.
- `tests/test_run.py`: one new test next to `test_fetch_leaves_submodules_alone`.

Both files are protected but open in this task, so the maintainer merges the PR. No ADR and no other document changes.

## Interfaces and data flow

No signature, artifact, state or message changes. `_fetch_branch` and `_publish` call `_fetch` as before. There is no new action outside, so nothing new has to be saved before a step.

## Errors and edge cases

- The fetch from the sandbox fails (broken commit, missing branch): `RunError` and `without_branch`, as today.
- The fetch into the maintainer's repository fails (a branch named `agent`): status `error`, and the facts found before stay, as today.
- The host rejects the changes: the same fetch ran before the check, so it also started no cleanup. There is no branch, as today.
- A second run: a new clone and the same options.

## Tests

New default test, for example `test_no_cleanup_of_git_in_the_temporary_clone`, for criteria 1, 2 and 4 and the removal in criterion 3:

1. Set `GIT_TRACE2_EVENT` to a file in `tmp_path`, as `test_fetch_leaves_submodules_alone` does. Call `start(root, GOOD_TASK)` twice. Both runs are `ok`. The branch of the first run still points to its `output_sha` after the second run.
2. Find the temporary clones: the last value of `argv` in each `start` event that has `--no-local`. Only the clone of the host uses this option. Expect two different paths, and both folders are gone.
3. Map each `sid` to its repository with the `def_repo` events (field `worktree`). Do not use the `argv` of the cleanup for this: it names no folder.
4. Prove that the test saw the host fetches: there are four `start` events with `fetch` in `argv`, and their repositories include both clones and `root`.
5. Collect the repositories of all `child_start` events with `maintenance` in `argv`. The parent writes this event before it starts the child, so the speed of the computer does not matter.
6. Prove that automatic cleanup is on and visible: the folders of both fake sandboxes (`fake/boxes/commiteam-<task_id>`) are in this set, because the agent's `git commit` starts it there. A system setting that switches cleanup off then fails the test and does not pass it silently.
7. Neither temporary clone is in this set. Assert nothing about `root`.

I ran a draft of steps 1 to 7 in a temporary copy, without the two checks on the first branch and on the removed folders. It failed with the code of today, because both clones were in the set, and it passed with the option. It took under one second. The engineer repeats this: run the new test once without the change in `_fetch`, see it fail at step 7, and report it in the summary.

Existing tests that cover the rest and stay unchanged:
- Criterion 3: `test_good_run`, `test_fetch_head_of_the_owner_stays`.
- Criterion 5: `test_forbidden_change_gives_no_branch`, `test_fetch_leaves_submodules_alone`.
- Criterion 6: `test_broken_commit_of_the_sandbox_is_refused`, `test_broken_fetch_into_the_repository_is_an_error`.
- Criterion 7: `make check`, with `tests/test_flow.py::test_task_that_changes_a_protected_file`. I ran `tests/test_run.py` and `tests/test_flow.py` with the option, and all existing tests passed. I did not run the full `make check`.

## Risks

- The real `sbx create --clone` adds a remote to the temporary clone on the host. Nobody has checked here which git commands it starts for this. The fake only runs `git remote add`, which starts no cleanup. To check it, the maintainer can set `GIT_TRACE2_EVENT` to a file outside the repository during the sandbox tests before the merge, and look for a `child_start` with `maintenance` whose `sid` belongs to the temporary clone. If `sbx` starts git in a background service, this trace does not show it.