# Contributing

commiteam is a proof of concept with one maintainer.

## Issues are welcome, pull requests are not open yet

Please open an issue for a bug, a question or an idea. For now, pull requests from outside are not accepted. You may fork the project under its [license](LICENSE).

A good bug report says:

- what you did, with the command;
- what you expected, and what happened;
- the versions of macOS, Docker Sandboxes and the agent (Claude Code or Codex);
- the commit of commiteam.

Before you post a log or a `config.yaml`, remove tokens, private paths and the names of private projects.

## Work on a copy

You need `uv` and Python 3.15.

```
uv sync
make check
```

`make check` runs the linter, the format check, the type check and the tests. It needs no sandbox and no subscription.

The rules for the code, the tests and the texts are in [AGENTS.md](AGENTS.md). They hold for humans and for AI agents. The reasons for the design are in the [vision](docs/VISION.md) and in the [architecture decisions](docs/adr/README.md).
