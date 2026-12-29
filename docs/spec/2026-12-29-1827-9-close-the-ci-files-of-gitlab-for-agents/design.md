<!-- fmt: off -->

## Known limits

- Files that `.gitlab-ci.yml` includes, or a CI file with another name, stay open if a zone opens them. This touches the use case "An agent changes `.gitlab-ci.yml`. The platform refuses the commit", which stays true for the two names. The maintainer accepted the rest in the task: "The platform does not know these files. The maintainer keeps them out of the zones."
- A `config.yaml` that lists one of the two names in `open`, `protected` or `guards.paths` was valid and is refused after the update. The task asks for this: "a refused configuration that opens one of them". Nothing is lost: the error names the place in the file, and the maintainer removes the entry and goes on (ADR 0032).
- A wide pattern (`**`, `.gitlab*`) stays valid, but the files with the two names stay closed. This is the use case of the task: a project "with wide zones", where the commit is refused, not the configuration. `.github` works the same way.
- All of `.gitlab` is closed, also harmless files such as issue templates, and in GitHub projects too. The maintainer changes them by hand. The task asks for this: "closed by the same rules as `.github`" and "for each project, also on GitHub". Agents read the names in their list and are told to say so in the answer.
- A task that is unfinished during the update and already changed such a file is not handled. `AGENTS.md`, "Accepted limits", covers it: "The maintainer updates the platform only when no task is unfinished."

## Approach

Add the two names to the tuple `CLOSED` in `src/commiteam/runner/zones.py`. Everything else derives from it:

- `_CLOSED_NAMES` -> `_is_closed` compares each path component without regard to case. So `.gitlab-ci.yml.example` keeps its zone.
- `Zones.zone` returns `closed` before it looks at any list. `_path_problem` in `runner/changes.py` then refuses before it looks at the role or `allow_protected`. `check_changes` (each commit) and `check_carried` (a moved base) both use it.
- `_check_entry` refuses an entry in all three zone lists.
- `zones_text` prints `CLOSED` for the agents.

No condition on the git host, no new function, no new setting.

## Files to change

- `src/commiteam/runner/zones.py`: add `".gitlab"` and `".gitlab-ci.yml"` to `CLOSED`, next to `.github`. Keep the ruff format. The comment above already says "the CI", so it stays true.
- `demo/config.yaml`: only the comment above `zones`. Name `.gitlab-ci.yml` and `.gitlab` beside `.github`. Do not change values.
- `tests/test_zones.py`, `tests/test_run.py`, `tests/test_roles.py`, `tests/orchestrator/test_base_move.py`: see below.
- No ADR change: ADR 0023 already says that the CI is always closed, and the list lives in code.

## Interfaces and data flow

No signature, saved format or state changes. `CLOSED` stays a `tuple[str, ...]`. There is no new action outside, so nothing new to save or to repeat.

## Errors and edge cases

- Refused commit: status `rejected`, `PATH: always closed, no task may change it`, no result branch. A later revert in the same run does not help, because each commit is checked. A second run gets the same answer, because the check keeps no state.
- Refused configuration: the existing text `is always closed, no zone can have it`, without the value.
- The base moves a file into `.gitlab`: the task goes to `needs_owner`, as for the other closed names. The saved work stays, and nothing is pushed.

## Tests

Extend the existing parameter lists. Do not remove or weaken a case.

- Criteria 2, 3, 4, 5: `test_always_closed_file_is_rejected` in `tests/test_run.py`. Add `.gitlab-ci.yml`, `.gitlab/ci.yml`, `packages/domain/.GiTLaB-CI.YmL` and `packages/domain/.GITLAB/ci.yml` to `paths`. The test already runs every kind of role with and without the permission, and it reverts the commit. Its configuration is a GitHub project.
- Criteria 1, 4, 5: one new whole run in `tests/test_run.py` with the role `CLAUDE`. Rewrite the zones of the temporary `config.yaml` to `open: ["**"]`, `protected: []`, `guards: null`. Commit `.gitlab-ci.yml` through `start(..., allow_protected=True)`. Expect `rejected`, the path with `always closed` in the summary, and `assert_no_result`. Start the same task a second time and expect the same. This is the use case of the task.
- Criterion 4, broad protected zone: one plain-value test in `tests/test_zones.py`: `Zones(open=[], protected=["**"], guards=None).zone(".gitlab-ci.yml") == "closed"`.
- Criterion 6: `test_zone_with_an_always_closed_file_is_refused` in `tests/test_roles.py`. Add `.gitlab-ci.yml`, `.gitlab/**` and `a/.GitLab-CI.yml`. It already covers all three lists through `load_config`.
- Criterion 7: `test_zone_of_a_path` in `tests/test_zones.py`. Add `src/.gitlab-ci.yml.example` -> `open`, and `src/.gitlab-ci.yml` and `docs/.GITLAB/a` -> `closed`. The run with `open: ["**"]` shows that a wide pattern still loads.
- Criterion 8: `test_text_names_every_zone` compares with `CLOSED`, so it would also pass without the new names. Add a small test with literal names: for both values of `allow_protected`, the lines after `Always closed, in any folder:` are exactly the nine old names and the two new ones. `tests/test_run.py` already shows that the text reaches the prompt.
- Criterion 9: `test_moved_file_does_not_carry_work_to_a_closed_path` in `tests/orchestrator/test_base_move.py`. Add the row `(".gitlab/rules.md", "always closed")`.
- Criterion 10: `tests/test_demo.py` already loads the file. The reviewer reads the comment, and a test for its text is not needed.
- Criterion 11: `make check`. The maintainer runs the sandbox tests on the host before the merge. Do not change them.

## Risks

None.