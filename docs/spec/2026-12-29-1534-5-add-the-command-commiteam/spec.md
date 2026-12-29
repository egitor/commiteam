<!-- fmt: off -->

## Goal

Let the maintainer install a wheel and use `commiteam` to work with the queue on a Mac without a clone of the platform.

## Scope

Include the installed command, the orchestrator's program name, compatibility with both Python module commands, installation instructions, demo instructions and automated checks.

Keep the existing commands, queue behaviour, configuration, permissions and dependencies. Leave `AGENTS.md` and `PLATFORM` in `src/commiteam/runner/run.py` unchanged. Do not package `demo/`, add a runner command, require installation for development, or change the version, release process, package distribution or sandbox images. Offline installation is outside this task.

## Facts

- `pyproject.toml` defines the package `commiteam`, requires Python 3.15 or later, uses `uv_build` and declares no command. The maintainer verified wheel creation and orchestrator module help outside the clone at `1e2b81c`, but did not try an agent run.
- `src/commiteam/orchestrator/__main__.py` runs `main()` through `SystemExit`. `main` accepts the process arguments by default. The parser fixes the program name to `commiteam.orchestrator`. Successful commands return 0, handled errors return 1 and argument errors use argparse's exit code 2.
- The same file reads task text, answers and feedback from stdin. It takes the queue location from `state_dir` in the supplied configuration. `status` lists unfinished tasks or prints `No unfinished tasks.`
- `src/commiteam/runner/__main__.py` has a separate `main()` for starting one agent. `src/commiteam/runner/run.py` derives `PLATFORM` from the installed file location. `src/commiteam/orchestrator/configuration.py` uses that protection when checking roles.
- `docs/VISION.md` sections 4.1 and 4.8 and ADRs 0005, 0010, 0026 and 0032 keep project configuration and state external, with one program and shared configuration checks.
- `README.md` has no installation instructions. `demo/README.md` tells users to run `add` and `run` in a platform clone. `Makefile` runs lint, formatting, strict type checks and default tests through `make check`.

## Behaviour

When the maintainer installs the wheel in a compatible environment, the platform makes `commiteam` available in that environment. When the maintainer runs `commiteam --config CONFIG COMMAND`, the platform starts the same orchestrator function as `python -m commiteam.orchestrator` with the same arguments, stdin, command results, side effects and exit code. The invoking directory and supplied configuration retain their existing meaning.

When either orchestrator invocation shows help, the platform calls the program `commiteam`. When the maintainer uses either existing Python module command, the platform continues to provide its existing functionality.

If arguments are invalid or the configuration cannot be read, the platform reports the existing error on stderr and preserves the exit code. When the maintainer repeats a command, the same command rules apply as through the module. No task state, transition, recovery rule or refusal changes.

## Promises

- Installation supplies `commiteam` without a platform clone. Package command metadata and the maintainer's clean installation check establish this.
- Both orchestrator invocations have the same behaviour and exit codes. The automated test establishes that they start the same function, whose existing command handling supplies these results.
- Help uses `commiteam`. The orchestrator's parser controls the displayed name.
- Both module commands remain usable. Their existing module entry points and compatibility checks establish this.
- Build, installation and demo instructions cover the installed workflow. Review the documented commands against the package and CLI.
- Default checks pass. `make check` verifies this.

## Acceptance criteria

1. Given the package metadata, when the default automated tests run, then a test verifies that the package declares `commiteam` and that its target is the same callable started by `python -m commiteam.orchestrator`.
2. Given a clone, when the maintainer follows `README.md` to build a wheel with `uv build --wheel` and install the file into a fresh compatible virtual environment outside the clone, then the installed environment provides `commiteam` without requiring the platform source tree.
3. Given that environment and a valid external configuration, when the maintainer runs `commiteam --config CONFIG status` outside the clone twice, then both calls show the configured queue as the module would, including the empty-queue message when applicable, and exit 0. This is the maintainer's manual check.
4. Given either orchestrator invocation, when the maintainer requests `--help` without a configuration, then help names the program `commiteam`, lists the existing commands and exits 0.
5. Given equivalent starting conditions, when the maintainer uses either invocation to add a task with a title and text from stdin, then the platform saves the supplied task once per invocation, prints its ID and exits 0.
6. Given either invocation, when the maintainer omits the required configuration argument for `status`, then the platform reports the usage error on stderr and exits 2.
7. Given either invocation, when the maintainer requests `status` with a missing configuration file, then the platform reports the configuration error on stderr and exits 1.
8. Given the package or the existing development environment, when the maintainer invokes `python -m commiteam.orchestrator` or `python -m commiteam.runner` with `--help`, then each shows its own help and exits 0. The package adds no separate runner command.
9. Given the updated documentation, when a reader follows `README.md` and `demo/README.md`, then the root README gives brief build and file installation commands, the demo explains where to obtain the separate example folder, and its task examples use `commiteam` without requiring a platform clone on the target Mac.
10. Given the completed change, when `make check` runs, then all checks pass without weakening existing checks or tests.

## Assumptions

- Added: Use `commiteam` consistently in orchestrator subcommand help and usage errors as well as top-level help, so readers do not see conflicting command names.
- Added: The installation instructions make clear how to invoke the command in the installed environment, to prevent accidentally using a different installation.

Known limits are the separate demo folder, the existing installation-dependent `PLATFORM` protection and the need for dependency downloads. A live agent run on the other Mac is not part of the manual acceptance check. Combined unusual events remain outside scope.