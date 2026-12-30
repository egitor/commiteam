<!-- fmt: off -->

## Goal
Prevent agents from changing `.gitlab-ci.yml` or `.gitlab` anywhere in any project, with the same protection as `.github`.

## Scope
Include host enforcement, configuration validation, the existing list of closed files in agent prompts, the comment in `demo/config.yaml` and regression tests. Keep the existing task states, commands and rejection handling. Exclude the GitLab adapter and reading CI configuration contents. The maintainer remains responsible for keeping included files and custom CI paths outside the zones when their names are not covered by this rule.

## Facts
- `src/commiteam/runner/zones.py` checks each complete path component against `CLOSED` without regard to case. Closed names take precedence over all zones. The same check validates entries in `open`, `protected` and `guards.paths`. Wide patterns are valid even when they match closed paths.
- `src/commiteam/runner/changes.py` checks every new commit, including deleted paths and both sides of renames. A closed path is refused before role permissions or `allow_protected` can authorize it. `src/commiteam/runner/run.py` supplies the zone text to roles with prompts and publishes a result branch only for an accepted result.
- `src/commiteam/orchestrator/base_move.py` and `src/commiteam/runner/changes.py` check new paths and conflicts when carrying work onto a moved base.
- ADRs 0004 and 0023 require host enforcement and prohibit configuration overrides. ADR 0032 defines recovery from invalid configuration. `docs/VISION.md` section 4.4 describes merge permissions. An agent commit that violates the closed-file rule is rejected before publication.
- `tests/test_run.py` exercises committed changes and prompt delivery. `tests/test_zones.py` covers path classification, configuration validation and the generated list. `demo/config.yaml` currently names `.github` in the comment above `zones`.

## Behaviour
- When any complete path component equals `.gitlab-ci.yml` or `.gitlab` ignoring case, the platform treats the path as always closed, regardless of depth, project, git host, role, zone patterns or `--allow-protected`.
- When any new agent commit changes such a path, the host rejects the run, reports the path and the existing reason `always closed, no task may change it`, and creates no result branch. A later revert in the same run does not remove the violation. Repeating the change gives the same refusal.
- When a zone entry explicitly contains either closed component, the platform refuses the configuration with the existing always-closed validation error. This also applies to previously valid configurations. A broad pattern remains valid and cannot override closure. The maintainer can remove the offending entries and use the corrected configuration under the existing configuration recovery rules.
- When a role receives the existing list headed `Always closed, in any folder`, the list includes both canonical names with or without protected-file permission. The demo comment names both alongside the existing examples.
- If a base move puts agent work at a new closed path or creates a conflict there, the platform applies the existing `.github` refusal for carried work. An upstream-only CI change does not itself count as agent work.

## Promises
- Both names are closed at every depth and in every letter case. The guarantee is the component-by-component case-insensitive check in `runner/zones.py`.
- Wide zones, role permissions and `--allow-protected` cannot open these paths. The guarantee is closed-zone precedence and the unconditional refusal in `runner/changes.py`.
- All projects, including GitHub projects, receive the protection. The runner's zone checks have no git-host condition.
- Explicit zone entries are refused. All three zone lists use the same validated entry type in `runner/zones.py`.
- Agents receive both names. `zones_text` renders the closed list and `runner/run.py` includes it in existing role prompts.
- The demo documents both names. The comment above `zones` in `demo/config.yaml` is directly inspectable.
- Refused commits and configuration are demonstrated by automated tests. `Makefile` defines `make check` for lint, formatting, types and default tests. The maintainer runs the existing sandbox tests on the host before merge.

## Acceptance criteria
1. Given a project with a wide open zone covering the repository, when an agent commits a change to `.gitlab-ci.yml`, then the host rejects the run with the path and always-closed reason and creates no result branch.
2. Given the same permission, when an agent commits `.gitlab/ci.yml`, then the host refuses the commit as always closed.
3. Given a nested open folder, when an agent commits `packages/domain/.GiTLaB-CI.YmL` or `packages/domain/.GITLAB/ci.yml`, then each path is refused as always closed.
4. Given a task with `--allow-protected` and a broad protected zone or a role with broad write permission, when the agent commits a change covered by either name, then the host still refuses it. The same rule holds without the flag and in a GitHub-configured project.
5. Given an agent commit touching a closed GitLab path, when a later commit restores the original tree or the agent repeats the attempt in another run, then each offending run is rejected.
6. Given a configuration explicitly listing `.gitlab-ci.yml` or a path containing `.gitlab` in `open`, `protected` or `guards.paths`, when the configuration is validated, then it is refused as always closed, including nested and mixed-case entries.
7. Given a configuration with a valid wide pattern and no explicit closed component, when it is loaded, then it remains valid and otherwise permitted paths such as `src/.gitlab-ci.yml.example` retain their existing permissions.
8. Given a role that receives the zone list, when its prompt is prepared with either value of `allow_protected`, then the always-closed section contains `.gitlab-ci.yml`, `.gitlab` and all previously closed names.
9. Given a moved base that relocates agent work into a new `.gitlab` path, when the platform checks the carried work, then the path is refused under the same rule as `.github` and the unchecked result is not published.
10. Given the updated demo, when the comment above `zones` is read, then it names both new closed names without changing the configured permissions.
11. Given the completed change, when `make check` runs, then all checks pass, including automated tests of the root CI file, a file in `.gitlab`, a nested path and a refused configuration. Existing sandbox checks remain available for the maintainer's host run.

## Assumptions
Added: Use a similarly named but distinct file as a regression example to prevent accidental closure of unrelated files. No additional CI filenames are inferred. The accepted limits in `AGENTS.md` on updates and zone changes during unfinished tasks remain in force. Combined unusual events are outside this task.