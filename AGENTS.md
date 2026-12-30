# commiteam

A product: an autonomous AI agent platform. Its control configuration says which roles write which repository, with which prompts and permissions. The control configuration lives outside this repository.

`docs/VISION.md` is the source of truth for goals, principles, design decisions and open questions. Read the relevant section before any design work.

## Hard rules

- Never ask the maintainer for passwords, tokens or seed phrases. Never write a secret into code, logs, commits or artifacts.
- The environment restricts agents, not the prompt. If an action is forbidden, make it technically impossible: sandbox mounts, network allowlist, missing credentials.

## Architecture boundaries

- `src/commiteam/` must not know the projects it runs: no project names, domain logic, data or secrets. Project settings, roles and prompts belong to the control configuration. The tests use the small configuration in `tests/fixtures/config/`.
- Generalize at the boundaries in `docs/VISION.md`, section 4.8: each gets a narrow interface. Elsewhere, build only for the cases that exist.
- New code that chooses the next step or builds a text is a function without input and output ([ADR 0026](docs/adr/0026-one-program-with-decisions-apart-from-actions.md)).
- Only `src/commiteam/orchestrator/github.py` calls the GitHub API, only `src/commiteam/orchestrator/gitlab.py` calls the GitLab API, and only `src/commiteam/orchestrator/store.py` opens the queue database.
- A step that repeats a push, a merge or an edit of a PR first reads what already happened on the git host.
- Agents start only through `run(role, task)`. Role permissions live in YAML. A change of sandbox (sbx, OpenShell), agent, auth (subscription, API), secret store or git host touches only its adapter.
- The orchestrator is a deterministic state machine, not an agent. Agents exchange artifacts, not chat messages.
- One model implements, a different model checks. The default checker is a model from another vendor. Your own review is never the final check of your own work.

## Engineering defaults

- Python with uv. Strict type checks for all code.
- Put temporary files in `tmp/`. Never commit them.
- Write all text in the repository in concise, simple English (B2): docs, docstrings, comments, log messages, prompts and reports such as the digest.

## Accepted limits

The maintainer accepts these limits for every task. A problem that needs something else does not block a change. Name it as a known limit, and add no behaviour, code or tests for it. Checks and tests that exist stay.

- The maintainer changes the zones only when no task is unfinished.
- The maintainer changes the git host or its project in `config.yaml` only when no task is unfinished. A saved PR number belongs to one project, so after such a change a task could get the state of an unrelated PR.
- The maintainer keeps settings that change where or how git connects, such as `url.<x>.insteadOf` or a proxy, out of the git configuration of the project's clone.
- The maintainer updates the platform only when no task is unfinished. So no task has to go on after an update in the middle of its steps. The upgrade of the queue still keeps all tasks and runs readable.
- The maintainer gives the next command for a task only when the last one has ended. So a command that hangs while a second command changes the same task may drop a finished result or a comment. A command while the loop works on the task is normal use, and this limit does not cover it.
- The maintainer does not change `config.yaml` or a role while a step runs. A running step may use the configuration that the loop loaded before it, and the change counts from the next step.
- The maintainer writes usual values into `config.yaml` and the role files, for example a model name of one line. A strange value that these files allow needs no question, code or test. This limit does not cover text that other people or agents write, such as the title of an issue.

The two limits about a hanging command and about a change during a step never allow a merge without the check and the approval that the loaded configuration asks for, and no start of the engineer with a plan that waits for approval.

A task that names one of these situations replaces the limit for this task.

## Tests

- Test normal use, also when it is done a second time, and one unusual event at a time. Do not write a test that needs two unusual events together, except if the task names this situation.
- Test a rule with plain values if the code allows it. One test of the whole loop or of a whole run then shows how the result reaches the maintainer or the next step.
- Of several inputs that the code treats by the same rule, test the likely ones and one on each side of a limit.
- Before you change or remove what an existing test expects, read the commit that added it and find out why. Keep this promise, unless the task or the maintainer's feedback replaces it. Name the change and its reason in the summary.
- If a cheaper test replaces a whole run, keep a whole run for each mistake that the caller can make.

## Documentation

- Each fact in the project docs lives in one place. Other documents link to it and do not repeat it.
- `README.md` is for humans: short, only information a person needs.
- `docs/spec/` is history. It says what was planned for one task, not how the code works now. Leave it out of a search: `grep -r --exclude-dir=spec`. Read one folder there only if you need the reason for an old change.
- In `docs/adr/`, read the `Status` line first. A superseded ADR is history too: follow its link to the present one. If a document and the code differ, say so and do not choose silently.
- `CLAUDE.md` and `AGENTS.md` hold only project rules. Add a fact only when it is not obvious and is not written anywhere else. Do not write what the project itself shows. At most, give the command that shows it.

## Commands

Local:

- Install: `uv sync`
- Default checks (lint, format, types, tests): `make check`
- Default tests: `uv run pytest -n 4`, in four processes. They leave out the tests marked `sandbox` and `push`. Without `-n`, all tests run in one process: the sandbox tests need this
- One test file: `uv run pytest tests/test_roles.py`
- Tests in a temporary copy of the repository: run `uv sync --offline` in the copy first. Without it the copy has no pytest
- Lint: `uv run ruff check`. Format: `uv run ruff format`
- Typecheck: `uv run mypy`

On the host, outside the sandbox of an AI agent:

- Sandbox tests, also the escape tests: `COMMITEAM_CONFIG=/path/to/config.yaml uv run pytest -m sandbox`. The file is the `config.yaml` of a real project: the tests need its sandbox images
- Push tests: `uv run pytest -m push`, outside the session of an AI agent. They push to a temporary local repository

Commands for live tasks. `CONFIG` is the `config.yaml` of a project in the control configuration:

- Start one agent: `uv run python -m commiteam.runner --config CONFIG ROLE "TASK"`
- Work on the task queue: `uv run commiteam --config CONFIG run`. The other commands: `uv run commiteam --help`

## Before you finish

For code changes, run `make check`. For documentation changes, check links and commands against the files they describe. Review the diff and report which checks passed, failed or could not run. A different model still performs the final review.

## Git

- Agents in sandboxes have no git credentials. Only the orchestrator on the host holds the token of the git host.
