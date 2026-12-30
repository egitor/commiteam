<!-- fmt: off -->

## Goal
Prevent automatic Git maintenance started by the host runner from interfering with removal of the temporary clone, so the loop receives the finished run result.

## Scope
Cover the host runner's Git commands throughout `run()`, including collection of the sandbox branch, and a default regression test with real Git. The runner may also suppress automatic maintenance when fetching into the maintainer's repository.

Keep the maintainer's own Git commands and the agent's commands inside the sandbox unchanged. Exclude retries or suppression of temporary directory removal errors, recovery from saved artifacts after a loop error, and maintenance in the tests' own repositories. Existing sandbox tests remain for the maintainer to run on the host. No queue states, commands or stored data formats change.

## Facts
- `src/commiteam/runner/run.py` creates a clean clone inside `TemporaryDirectory`. `run()` saves the artifact before leaving that context. A removal exception can prevent the caller from receiving the artifact.
- `_fetch_branch` fetches a successful agent's branch into the temporary clone and reads `FETCH_HEAD`. `_publish` creates the checked ref there and fetches it into the maintainer's repository without writing the maintainer's `FETCH_HEAD`. Both use `_fetch`, which checks objects, excludes tags and disables submodule recursion, but leaves automatic maintenance enabled.
- `src/commiteam/runner/changes.py` and `src/commiteam/runner/decisions.py` enforce the host checks and determine whether a result gets a branch. `docs/adr/0001-throwaway-sandbox-per-run.md` and `docs/adr/0004-host-checks-agent-commits.md` require isolation and checks before publication. `docs/VISION.md` sections 3 and 4.1 describe the host boundary and artifact handoff.
- `src/commiteam/orchestrator/github.py` already uses Git's `--no-auto-maintenance` fetch option. The maintainer observed late writes in 20 of 20 ordinary fetches and none in 20 fetches with this option on Git 2.56.1. The maintainer also checked clone and update-ref.
- `tests/test_run.py` runs the normal runner with real Git and `tests/fake_sbx.py`. `test_fetch_leaves_submodules_alone` already observes both fetches through Git's own command events. The fake sandbox also runs Git, so its commands can appear in the same observations.
- `Makefile` and `pyproject.toml` define the default checks and exclude tests marked `sandbox` or `push` from default pytest runs.

## Behaviour
- When the runner creates, reads, updates or fetches into its temporary clone, none of its host Git commands starts automatic Git maintenance there. This applies whether the fetched work is later accepted, rejected or yields no new commit.
- When a run finishes normally, the platform removes the temporary directory and returns the saved artifact to the caller. A successful writer's result branch still points to the exact checked commit. The maintainer's working tree, current branch and `FETCH_HEAD` stay intact.
- When the same task runs again, the same maintenance rule applies to the new clone. Earlier results and branches stay available.
- If a fetch fails or the host rejects the changes, the platform keeps the existing status, diagnostic information and branch rules. Suppressing maintenance must preserve every fetch safeguard and host check.
- If temporary directory removal fails for another reason, the error propagates as today. The platform does not retry removal, ignore the error or recover the result from the saved artifact.

## Promises
- No host runner Git command starts maintenance in the temporary clone. Git provides control over automatic maintenance on fetch, already used in `src/commiteam/orchestrator/github.py`. The maintainer's observations and the required real-Git regression test cover the normal command sequence.
- The finished result reaches the loop without a race with runner-started Git maintenance. Preventing the maintenance launch removes that source of late writes before `TemporaryDirectory` exits.
- Results, checks and publication stay unchanged. `run.py`, `changes.py`, `decisions.py` and the existing run and flow tests establish these contracts.
- The regression test fails on the current runner independently of removal timing. Git's command-start events, already observed in `tests/test_run.py`, expose the maintenance launch even when removal succeeds.
- Existing fetch tests and `make check` pass. The existing assertions and the default check target are the verification gates.

## Acceptance criteria
1. Given the current runner and real Git with ordinary automatic maintenance enabled, when the new default regression test runs a successful writing task through `run()`, then it observes the host fetch into the temporary clone and fails because Git starts maintenance there, even if directory removal succeeds.
2. Given the changed runner, when the same test runs, then it observes the normal host Git work including collection and publication, finds no maintenance launch by any host runner Git command in the temporary clone, and passes independently of machine speed. Maintenance in the simulated sandbox or the maintainer's repository does not cause a false failure. The test needs neither a real sandbox nor a removal race.
3. Given a valid writing task, when the run finishes, then its temporary directory is removed, the returned artifact matches the saved artifact, and `agent/<task_id>` points to the checked output commit with the expected changed paths. The maintainer's checkout and `FETCH_HEAD` stay unchanged.
4. Given a completed run, when the same task runs again, then the new run also starts no maintenance in its temporary clone and returns its own result without changing the earlier result branch.
5. Given work that violates the host's change rules, when the runner fetches and checks it, then the existing rejection applies and no result branch is published. Both fetches retain their existing object checks, tag handling and exclusion of submodule recursion wherever they occur.
6. Given a malformed sandbox commit, when the runner fetches it, then the run still fails with the existing diagnostic and no result branch. Given a publication ref conflict, when publication fails, then the result still reports `error`, keeps the facts collected before failure and has no output branch or output SHA.
7. Given the completed change, when `make check` runs, then lint, formatting, strict type checks and default tests pass, including the new regression test, existing fetch tests and `tests/test_flow.py::test_task_that_changes_a_protected_file`. No existing check is weakened.

## Assumptions
Added: The regression test must establish that it actually observed the relevant host Git commands. This prevents a missing or incorrectly scoped observation from producing a false pass.

Known limits are the maintainer's accepted limits above. Failures requiring two independent unusual events together are outside this task.