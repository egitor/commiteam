# commiteam: vision

> Goals, principles and the design of the product.

## Terms

| Term | Meaning |
|---|---|
| Maintainer | The person who runs the platform: gives it tasks, answers its questions and merges PRs in their projects |
| User | A person the product is made for. Used only where the text is about the audience (sections 1 and 2) |
| Owner | The old name of the maintainer. It stays in the ADRs and in names in the code, such as `needs_owner` |

## 1. Vision

**commiteam is an autonomous platform of AI agents.** You install it on a machine and point it at your projects. A team of roles then takes each task from a request to a checked and merged change. Each role works in its own sandbox with the least access it needs. Roles exchange artifacts, not chat messages. The first agents are Claude Code and Codex.

**Target user:** an individual contributor who pays for vendor subscriptions (Claude, ChatGPT), not for API access.

What the user gets:

- a team of roles that works on its own between the user's decisions;
- a written trail of every feature inside the project: spec, design and decisions (the reviews stay in the platform, section 4.3);
- strict deterministic checks, and after them a review by a different model, by default of another vendor;
- the user decides only what needs a human.

**commiteam is the reference project.** By its structure and rules, this repository is an example of a project that the platform runs (principle 11). The platform does not have to run it.

The product is open source under the [MIT license](../LICENSE).

## 2. Scope

- The platform runs on the user's machine and uses the user's subscriptions. The limits of a subscription are shared with the user's own work in it. The platform pauses at a limit and goes on after the reset. The user can keep a part of each limit window for their own work ([ADR 0031](adr/0031-keep-a-part-of-the-limit-for-the-owner.md)).
- The first operating system is macOS. Every boundary has an interface, so a move to a Linux server, to API keys or to another sandbox is a change of adapters (section 4.8).

## 3. Principles

| # | Principle |
|---|---|
| 1 | **Least privilege.** Each role gets only the access that its step needs. If the host can write a file for a role, the role gets no write right |
| 2 | **The environment enforces, not the prompt.** A forbidden action must be technically impossible: mounts, a network allowlist, missing credentials, host checks |
| 3 | **Trusted and untrusted.** Trusted: host code without an LLM, and the human. Untrusted: everything that a model made (code, documents, reviews) and task text from outside. The host reads agent output only through a schema |
| 4 | **The project does not know who writes it.** Roles, prompts and permissions are the configuration of a platform installation. They live outside every project, commiteam included, and agents cannot see them |
| 5 | **Deterministic control.** A state machine moves the work, not an agent. Agents start only through `run(role, task)` and exchange artifacts, not messages |
| 6 | **Deterministic checks first.** Tests, strict linters and type checks run before any model review of code. No inline suppressions outside tests (section 4.5) |
| 7 | **A different model checks.** No one approves their own work. One model writes, and a different model that is not weaker checks. By default the checker is a model of another vendor. The maintainer may choose one vendor for both, and the platform warns ([ADR 0025](adr/0025-same-vendor-with-a-warning.md)) |
| 8 | **Every change has a history.** Each feature leaves its spec and design in the project, and its reviews in the queue of the platform (section 4.3) |
| 9 | **Documents hold decisions, not facts from the code.** The current-state documents hold only architecture decisions, the options considered and the reasons |
| 10 | **Adapters at every boundary.** A move to Linux or to another sandbox, secret store or git host changes only an adapter (section 4.8) |
| 11 | **The platform follows its own rules.** commiteam meets every rule that it puts on the projects it runs |
| 12 | **The human's attention comes in batches.** Everything that waits for a human comes in a PR, in the digest or in a notification about a blocking event |

**Checks by another model.** Different models make different mistakes, so two of them miss the same error less often. Models of one vendor more often miss the same error, so the maintainer sees a warning when a pair has one vendor. The engineer and the reviewer always need different models. The analyst and the architect may also share one model, in separate runs. "Not weaker" is the maintainer's judgment: there is no common scale for models of different vendors, so the code does not check it. Prefer a stronger model for review. If the models are equally capable, give the reviewer a higher reasoning effort than the author, where the settings allow a fair comparison. A higher effort does not make a weaker model a valid reviewer.

Later, the paths that a project configuration names as critical get two independent checks: a model of the author's vendor with an empty context, and a model of another vendor.

## 4. How the product works

### 4.1 Parts

```mermaid
flowchart LR
  CTL["Control configuration<br/>projects, workflows, roles,<br/>prompts, permissions"]
  SRC["Task sources"]
  subgraph HOST["Host: trusted code without an LLM"]
    ORC["Orchestrator<br/>state machine + queue"]
    RUN["run(role, task)<br/>through adapters"]
  end
  subgraph SBX["Sandboxes, one at a time"]
    AUT["Authors"]
    CHK["Checkers<br/>by default another vendor"]
  end
  CTL --> ORC
  SRC --> ORC
  ORC --> RUN --> SBX
  SBX -- "artifacts" --> ORC
  ORC --> GIT["Git host<br/>branches and PRs"] --> PRJ[("Project repository<br/>code and docs trail")]
  ORC --> HUM["Human:<br/>merges, decisions, digest"]
```

- **Platform**: this repository. Host code without an LLM. It does not know any project. It has:
  - the orchestrator: a state machine and a task queue; it pauses when a subscription limit runs out and goes on after the reset;
  - `run(role, task)`: the only way to start an agent;
  - the adapters at the boundaries (section 4.8);
  - the host checks of agent results, and the escape tests of the sandboxes;
  - the reports: PR texts and the digest with the spending of limits and money.
- **Control configuration**: projects, workflows, roles, prompts and permissions. It is the entry point of a platform installation. Only the human changes it. It lives in its own repository, outside every project (principle 4), and `run` checks this. The platform ships only an example to copy, in [`demo/`](../demo/README.md). Its tests use small test roles.
- **Project**: a repository that the agents write. It holds its code, its checks and its docs trail (section 4.3).
- **State**: the queue, the [timeline of each task](adr/0022-record-the-timeline-of-each-task.md), the run records, the artifacts and the logs, on the host, outside every repository. SQLite, with an import into Postgres if needed. Agents never read the state store. When a step needs data from it, the host puts an extract for this task only into the inputs of the step.
- **Sandbox**: one per run, removed after the run.

LangGraph and CrewAI are not needed now. Come back to LangGraph or Temporal for branches, parallel steps or a replay of past runs.

### 4.2 Workflows

The configuration says which projects the platform works on and with which workflow. A workflow is a list of steps in YAML. A checking step can send the work back to a named earlier step. Conditional branches and parallel steps come later.

The first workflow is the "product team". The platform ships its steps as a preset. The roles and prompts of the steps come from the control configuration.

| Step | Role | Result |
|---|---|---|
| analyze | System analyst | A spec with testable acceptance criteria, or questions to the human |
| design | Solution architect | A design. For a large task, also a plan of subtasks |
| design review (optional) | Design reviewer, from another vendor than the architect | A verdict on the design and the plan |
| implement | Engineer | Code with docstrings and tests |
| check | No LLM | The results of the deterministic checks |
| review | Reviewer | A verdict and findings. The engineer reads the findings and fixes the code |
| publish | Host | A PR, merged under the repository rules (section 4.4) |

Today the steps are fixed in the orchestrator, and the roles fill slots in `workflow` of `config.yaml`. With `workflow.approve_plan: true`, a finished design waits until the maintainer approves it with `approve ID` ([ADR 0035](adr/0035-the-owner-approves-the-plan.md)). A ready specification makes the comments about it done. A ready design makes all feedback done that its run got, if a comment on a plan is among it. No agent carries done feedback out again ([ADR 0036](adr/0036-a-corrected-plan-makes-its-feedback-done.md)).

**Jobs.** A job is a command of the project from `main` that a role without an LLM runs, for example a data download.

### 4.3 The docs trail in a project

Every feature leaves documents in the project that it changes. There are two layers:

- **History.** One folder per feature: `docs/spec/YYYY-MM-DD-HHMM-<name>/`. The time is UTC, so the name does not depend on the machine. It has `spec.md` of the analyst and `design.md` of the architect (split into subtasks when needed), in full and in their last form. The engineer writes no document: the result is code with docstrings, and commit messages. The folder describes the past: feedback that the maintainer gives after the design is only in the PR.
- **Current state.** `docs/adr/NNNN-<title>.md`, one architecture decision per file (ADR: architecture decision record), with the options considered and the reason for the choice. No filler and nothing that the code shows. A replaced decision is not deleted: it gets the status `superseded by NNNN`.

Roles that do not write code get no write right. They return artifacts, and the platform writes the files into the feature folder and commits them (principle 1). The folder is in the same PR as the code ([ADR 0029](adr/0029-the-platform-writes-the-spec-folder.md)).

The reviews are not in the project. They stay in the queue of the platform, and the PR shows the last one.

No `Spec:` line in the commit message is needed: `git blame` on a line of code gives the commit on `main`, and this commit also adds the feature folder (section 4.6). This holds for a squash merge. When the platform merges, the text of the final commit is the message of the last engineer commit in the branch, without its title line. If the message has no other text than the title line and `Co-Authored-By:` lines, the title line stays.

The title of a task is only a name, and with an issue other people write it. So in the title of a PR and of a merged commit, the platform puts the number of a closing form in brackets: `Fixes #42` becomes `Fixes (#42)`. A task closes its own issue with the `Closes #N` line in the description of the PR. GitLab knows more closing forms, for example `Closing issue #42`, so its adapter puts these numbers in brackets too.

The text ends with one block of co-author lines, so the history shows which agents and models worked on the change. It has one line for each different pair of agent and model with a run of the analyst, the architect, the engineer or the reviewer in the task that ended with `ok`, also if its result was replaced later. The check is a command and gets no line. The names come from the run records, not from the role files, which can change during the task. The lines are in the order of the first such run, for example `Co-Authored-By: Claude (claude-opus-5-6) <noreply@anthropic.com>` or `Co-Authored-By: Codex (gpt-6.3-astra) <noreply@openai.com>`. A run without a recorded model gives only the name of the agent. Co-author lines at the end of the engineer message with one of these two addresses are replaced by these lines, and co-author lines with another address stay, before them. A line in another form or in another place, for example with the address in capital letters or above a `Signed-off-by:` line, stays, so it can name an agent twice.

For a merge in the browser, the git host makes the text, and the lines can be missing.

### 4.4 Repository rules

Each project has written rules for its repository and its remote: which PR merges by which mechanism. The first row that fits counts.

| Change | Who merges |
|---|---|
| LLM work in a project that changes a protected or closed file ([ADR 0023](adr/0023-owner-opens-protected-files-per-task.md)) | Only a human. The checks and the review run as usual |
| LLM work in a project with `merge: manual` under `publish` in `config.yaml`, or in a PR that already waited for the maintainer or was sent back by them | Only a human. The checks and the review run as usual |
| LLM work in a project with `merge: auto`, with a reviewer configured | The platform, after the deterministic checks pass on the commit that is merged and a reviewer with a different model approves it. The approval of an earlier commit also counts, if after it the platform only merged the base branch without a conflict ([ADR 0034](adr/0034-keep-the-approval-when-the-base-moves.md)). If the vendor is the same, the PR has a warning and the digest names the task ([ADR 0025](adr/0025-same-vendor-with-a-warning.md)) |
| LLM work in a project, without a reviewer | A human, after the checks pass |
| The output of a job without an LLM in a project | The platform, without a model review, only after the project's deterministic checks pass and the host verifies all allowed paths, append-only rules and size limits |

A missing or failed review never counts as approval. A failed job check blocks the automatic merge. The job row describes the planned behavior.

The git host of a project is GitHub or GitLab. On GitLab only a human merges, also for a change that the rows above give to the platform: `config.yaml` with `merge: auto` is refused ([ADR 0037](adr/0037-only-the-owner-merges-on-gitlab.md)).

### 4.5 Deterministic checks

Every project is checked by strict tools, not only by models. For Python: ruff with strict rules and mypy in strict mode, with no inline suppressions (`# noqa`, `# type: ignore` and the like). Tests may have them.

- ruff `select = ["ALL"]` with a short list of ignored rules, each with a reason. Some rules conflict with the formatter, for example `COM812`. The `D` rules make docstrings required: this is how the engineer documents the code.
- No `Any` in signatures (ruff `ANN401`), and mypy `disallow_any_explicit`.
- ruff cannot forbid every `# noqa`. The host checks the added lines of each commit for suppressions.
- Agents cannot change the check configuration on their own. Its files are protected or closed ([ADR 0023](adr/0023-owner-opens-protected-files-per-task.md)). Otherwise an agent could weaken a check instead of fixing the code.
- The platform requires a deterministic check command from every project (now `check_command`). "Strict Python" is a preset of a project template, not platform code.

### 4.6 Bugs and learning

A bug that is found later is analysed together with the history of its feature. The role that made the error or missed it gets a fix. The order of fixes follows principle 2: first a regression test, then a lint or check rule, and only then a prompt.

Prompts live in the control configuration, outside the project. So the maintainer runs this analysis: it needs access to both the configuration and the project with its history.

- The host builds a bug dossier without an LLM: `git blame` → commit on `main` → the feature folder that this commit adds (section 4.3) → run records.
- Before a prompt change, replay the role on the old inputs from the feature folder and check that it now catches the bug.

### 4.7 Tasks, notifications and the digest

Tasks can come from any source, and notifications go to Slack, Telegram, ntfy and others. Both go through adapters.

- **Tasks.** Now: the orchestrator commands, also from a GitHub or GitLab issue that the maintainer names. A confidential GitLab issue, or one that GitLab does not clearly call not confidential, is refused: the text of a task goes into the repository and into the description of the PR, where more people can read it. Next: GitHub Issues without a command of the maintainer. Jira and Linear later. The text of a task is untrusted input (principle 3).
- **Notifications.** Only blocking events, with a minimal text without project details. Today: the optional command `notify_command` of the maintainer, which the loop runs on the host with the text on stdin ([ADR 0030](adr/0030-a-command-of-the-owner-tells-them-that-the-platform-waits.md)). It gets a message when a task needs a decision of the maintainer, when a PR starts to wait for the merge of the maintainer, when the loop starts to wait because the configuration or a role file is wrong ([ADR 0032](adr/0032-wait-while-the-configuration-is-wrong.md)), and when the loop ends with an error. The text has the kind of the event, the number of the task if there is one, and the command to look at it. The command gets its own secrets. Later: the Apprise library, which supports about 100 services, with the credentials of a channel from the secret store, and a message about a long pause at a limit.
- **Digest.** Built from the state store by code without an LLM, in English. It will come through the notification channel, and its period will be configurable. Today it is weekly and only a file: the loop writes the digest of each finished week to the state folder, and the command `digest` prints the current week so far. It names the step with the most work in the tasks that were merged in the week.
- **Statistics.** The command `stats` compares the models and efforts of each role in one project, over all saved runs or a period that the maintainer chooses. The digest has the same rows for its week. Each row also shows the peak of the memory, the used CPUs and the wait for a CPU of its runs. The command also shows where the time of the tasks went that were merged in that period, from their timelines: the steps, the waits, the work sent back and the repeated runs.

### 4.8 Boundaries and adapters

Each boundary of the platform gets an interface, so that a change of the environment changes only its adapter. The interface is narrow (a Python `Protocol`) and has contract tests. There is no way to load plugins yet: for the git host, the key `github` or `gitlab` in `config.yaml` chooses the adapter.

| Boundary | Now | Later | Contract |
|---|---|---|---|
| Sandbox | `sbx` (Docker Sandboxes) | OpenShell, a Linux server | The escape tests |
| Agent | Claude Code, Codex | Other agent CLIs | The run result: status, usage, limit reset time |
| Auth | Subscriptions | API keys | — |
| Secrets | `token_command` with the macOS Keychain | `secret-tool`, `pass`, a vault | A secret never reaches logs, command arguments or agents |
| Git host | GitHub REST, GitLab REST | Other git hosts | The repository rules (section 4.4) |
| Task source | Orchestrator commands, also from a GitHub or GitLab issue that the maintainer names | GitHub Issues without a command, Jira, Linear | Task text is untrusted |
| Notifications | A command of the maintainer (`notify_command`) | Apprise | Blocking events only |
| State store | SQLite | Postgres | Only the host reads it |

The sandbox and the agent are two separate boundaries. The agents have one interface, the `Protocol` `Agent` in `src/commiteam/runner/agents.py`, with contract tests in `tests/test_agents.py`. The sandbox has one interface, the `Protocol` `Sandbox` in `src/commiteam/runner/sandbox.py`, and `src/commiteam/runner/sbx.py` implements it. Its contract tests are the escape tests in `tests/test_escape.py`, on real sandboxes, and `tests/test_sandbox.py`, with a fake `sbx`.

## 5. Where a human is needed

| Autonomous | Only with the human's approval |
|---|---|
| Project code, and with `merge: auto` the merge of its PRs after the checks (section 4.4) | Changes of the configuration: roles, prompts, permissions, sandboxes |
| The digest | Changes of protected files: the permission for the task and the merge (section 4.4) |
| | New spending, a second vendor, a subscription upgrade |
| | Bug analysis and prompt fixes (section 4.6) |

What the human decides inside a project is written in the documents of that project.

## 6. Risks

| Risk | What we do |
|---|---|
| The subscription limits are shared by the agents and the maintainer's own work | The orchestrator pauses the work and goes on after the window resets. The maintainer can keep a part of each window for themselves ([ADR 0031](adr/0031-keep-a-part-of-the-limit-for-the-owner.md)). The limit usage is in the digest. Upgrade the subscription when needed |
| A private GitHub repository on the free plan has no branch protection | Agents have no git credentials: they stay on the host ([ADR 0006](adr/0006-credentials-stay-on-the-host.md)). The platform merges only under the repository rules (section 4.4). On GitLab it never merges, and `main` is a protected branch that the token with the role Developer cannot change |
| The history of features grows, and agents spend context on it | Two layers of documents (section 4.3). Agents read the current state, and the history only when needed |
| Prompts grow with every fix, contradict each other and fit only old bugs | The order of fixes and the replay check (section 4.6) |
| The terms of vendor subscriptions may limit automated use in a product for other people | Check the terms before the product goes to other users |

## 7. Open questions

1. Should the platform limit what a role can read? Now an agent sees the whole project repository. Decide before the first role that must not see a part of its project. The cases:
   - an author must not see the data or tests that check its work: a hold-out data set, hidden acceptance tests;
   - a role with network access must not read sensitive files, because it could send them out;
   - a role must not read untrusted files that it does not need, because they can carry a prompt injection.

   A real limit must also cover the git history: a sparse checkout is not enough.
2. A queue across several projects: they share one subscription and one sandbox at a time. Which project goes first? One option: a priority of each project in the control configuration.
