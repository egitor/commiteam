# commiteam

commiteam is a platform of AI agents. A team of roles takes a task from a request to a checked change and a pull request on GitHub. It is for a developer who works with Claude or ChatGPT subscriptions, not with API access. The agents are Claude Code and Codex.

Each role works in a throwaway sandbox and gets only the rights it needs. A control configuration outside this repository says which roles write which repository.

**State: a proof of concept**, [built by a human and AI](#how-this-project-was-built).

- It runs on macOS with Docker Sandboxes.
- It needs a configuration outside this repository: projects, roles, prompts and permissions. The folder [`demo/`](demo/README.md) has an example to start from.
- There is no setup guide yet.

More:

- [Vision](docs/VISION.md): goals, principles and design
- [Architecture decisions](docs/adr/README.md) (ADRs), in `docs/adr/`
- [Contributing](CONTRIBUTING.md): issues are welcome, pull requests are not open yet
- [License](LICENSE): MIT

## Configuration

Each `config.yaml` must say who merges the PRs:

```
publish:
  merge: auto
```

With `auto`, the platform merges a PR with a passed check and the approval of a reviewer. You still merge it if it changes a protected file or had your feedback ([full rule](docs/VISION.md#44-repository-rules)). With `manual`, you merge every PR, and the check and the review run as usual. The running loop reads a change again, but a PR that already waits for you keeps waiting.

Each `config.yaml` must also say, with `true` or `false`, if you approve each plan before the code:

```
workflow:
  approve_plan: true
```

With `true`, a task waits when its design is ready. `show ID` says what you can do ([details](docs/adr/0035-the-owner-approves-the-plan.md)).

To learn at once that the platform waits for you, name a command in `config.yaml`, for example a script that sends its stdin to your phone. It runs without a shell, so write full paths, and keep secrets out of its arguments:

```
notify_command: [/Users/me/bin/notify-me]
```

To keep a part of your subscription for your own work, set in `config.yaml`, for each limit window that you want:

```
reserve:
  five_hour: {used_percent: 80, hours_before_reset: 1}
  seven_day: {used_percent: 80, hours_before_reset: 24}
```

An agent does not start while the last saved report of a window has at least this used share and the reset is further away than this time. This holds for Claude and Codex, each by its own reports. A window holds nothing back if no saved run reported its share, or if its last report has a reset that is unknown or over. To go on at once, raise or remove the values: the running loop reads them again ([details](docs/adr/0031-keep-a-part-of-the-limit-for-the-owner.md)).

## Checks

Run the fast checks (needs `uv` and Python 3.15). They use a fake sandbox and the test configuration in `tests/fixtures/config/`:

```
make check
```

The tests with real sandboxes, also the escape tests, run separately on the host. They need the `config.yaml` of a real project with built sandbox images:

```
COMMITEAM_CONFIG=/path/to/config.yaml uv run pytest -m sandbox
```

## How this project was built

commiteam is a proof of concept. The ideas, the design decisions and the direction come from a human, who also tests the platform in use. The code was written by AI coding tools, Claude (Anthropic) and Codex (OpenAI), and AI models also reviewed most of the changes.
