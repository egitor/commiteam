<!-- fmt: off -->

## Known limits

- **The installed package has no `demo/`.** The reader takes the folder from the repository. Accepted in the task: "The package has no copy of `demo/`. The reader takes this folder from the repository." `demo/README.md` says so, so nobody searches for it in the package.
- **`commiteam.runner` gets no command.** Accepted in the task: "The starter of one agent, `commiteam.runner`, gets no command of its own." The sentence "`python -m commiteam.runner` still work[s]" stays true: that module does not change.
- **In an installed package, `PLATFORM` protects `lib/python3.15`, not a clone.** The task puts this under "Not in this task" and says: "The maintainer looks at this before the use on another Mac."
- **No agent run from the installed package is proven here.** The task says of today: "A task with an agent was not tried from it." Its "Done when" asks only for `status` by hand. The sentence "works with the queue there" stays true as far as anyone knows: the command calls the same function with the same modules. The PR must not claim that an agent run was tested.
- **The installation downloads pydantic and pyyaml from PyPI, and Python 3.15 if it is missing.** The task leaves out "Installation without access to PyPI".
- **Every build is called 0.1.0, so the file name does not show which commit it has.** The task leaves out "a new version number". Nothing is lost: installing a rebuilt file with the same name replaces the old code (tried, see Approach).
- **`python -m commiteam.orchestrator --help` also says `commiteam`.** The task wants this: "`--help` calls the program `commiteam`." Both ways take the same arguments, so the text is true for both. In a clone, the bare command is `uv run commiteam`.
- **`AGENTS.md` still shows the module command.** The task: "It is closed for agents, and its commands still work. The maintainer changes it after the merge."

## Approach

Declare one console script that points to the existing `main` in `src/commiteam/orchestrator/__main__.py`, and change the program name of the parser. No new module and no wrapper: `main()` already reads `sys.argv` and returns the exit code, and the generated script calls `sys.exit(main())`.

Tried in a temporary copy of the repository, offline:

- With the script entry, `uv run` rebuilds the project without network. `uv lock --check` passes, so the closed `uv.lock` needs no change.
- The built wheel has `entry_points.txt` with `commiteam = commiteam.orchestrator.__main__:main`.
- With both changes, the existing default tests pass (2994 passed, 1 skipped) and mypy reports nothing.
- The command and the module gave the same exit code, stdout and stderr for `--help`, a missing `--config` (2), a missing file (1), `add` and `status`.
- With a small dummy package, `uv tool install FILE` a second time, after a rebuild with the same version, replaced the old code. No `--reinstall` is needed. If the bin folder is not on PATH, uv warns and names `uv tool update-shell`.

Not tried, because the sandbox has no PyPI: the installation of the real wheel with its dependencies. The maintainer's check by hand covers it.

`uv tool install` is the documented way: it makes a new virtual environment outside the clone and puts `commiteam` on PATH in one step. Alternative: `uv venv` with `uv pip install`; it also works, but the reader must then write the path of the environment each time.

## Files to change

1. `pyproject.toml` (protected, open in this task): after `[project]`, add
   ```
   [project.scripts]
   commiteam = "commiteam.orchestrator.__main__:main"
   ```
   Nothing else: no version, no dependency.
2. `src/commiteam/orchestrator/__main__.py`: in `_parser()`, `prog="commiteam"`. argparse takes this name into the help and errors of all subcommands. In the docstring of the module, name `commiteam --config FILE COMMAND` and say that `python -m commiteam.orchestrator` does the same. Keep the `if __name__ == "__main__"` block.
3. `README.md`: a short section "Installation" before "Configuration":
   - in a clone: `uv build --wheel`. It writes `dist/commiteam-0.1.0-py3-none-any.whl`;
   - copy the file to the other Mac, which needs `uv` and access to PyPI but no clone;
   - there: `uv tool install --python 3.15 ./commiteam-0.1.0-py3-none-any.whl`. This makes an environment of its own. If the shell does not find `commiteam`, run `uv tool update-shell` and open a new shell;
   - then `commiteam --config CONFIG status`. For a newer build, run the same install command again when no task is unfinished;
   - in a clone without installation: `uv run commiteam`.
   Link to `demo/README.md` for the configuration. Keep "There is no setup guide yet": these lines are not a full guide.
4. `demo/README.md`:
   - "Before the first task": link to the installation section of the root README, do not repeat its commands. In step 1, say that the installed package does not have this folder, so the reader copies it from the repository on GitHub or from a clone on any Mac;
   - "Work with tasks": remove "Run these commands in your clone of commiteam". The examples become `commiteam --config $CONFIG add "Add a dark mode" < task.md` and `commiteam --config $CONFIG run`;
   - the "local clone" in the list of needs is the clone of the reader's project. Keep it, and make clear that it is not a clone of commiteam.
5. `tests/orchestrator/test_program.py` (new, inside an open folder).

Do not change `src/commiteam/runner/**`, `Makefile`, `docs/adr/**` or existing tests. ADR 0022 names the module command, which still works.

## Interfaces and data flow

`main(argv: list[str] | None = None) -> int` stays as it is. Console script -> `main()` -> `sys.argv[1:]`; module -> `raise SystemExit(main())` -> the same. stdin, the current folder and the meaning of relative paths are the same. No new action outside, no change of the queue, so nothing new to save or repeat.

## Errors and edge cases

- Missing or wrong argument: usage and error on stderr with the name `commiteam`, exit code 2.
- Configuration missing or not readable: `Error: ...` on stderr, exit code 1.
- The same command again: the rules of the module, `add` saves one more task.
- A failed installation (for example no network): uv reports it, and the queue is not touched because it is in `state_dir`. Run the same command again.

## Tests

In `tests/orchestrator/test_program.py`. The two ways to start: `[str(Path(sys.executable).with_name("commiteam"))]` and `[sys.executable, "-m", "commiteam.orchestrator"]`. A small helper starts one with `subprocess.run` and returns exit code, stdout and stderr. Do not resolve links in `sys.executable`: the script is next to the Python of the environment.

- Criterion 1: `importlib.metadata.entry_points(group="console_scripts", name="commiteam")` has exactly one entry, and `entry.load() is main`, imported from `commiteam.orchestrator.__main__`. The next tests start the real module, so they also cover its `__main__` block.
- Criteria 4, 6, 7, each with both ways: `--help` gives 0 and starts with `usage: commiteam ` (with the space, so the old name fails); `status` without `--config` gives 2 and an empty stdout; `--config none.yaml status` gives 1 and `Error: cannot read the configuration` on stderr. Compare the full results of both ways too.
- Criteria 3 and 5, with the fixture `world`: `status` on the empty queue shows `No unfinished tasks.`; `add` with a title and a text on stdin, once with each way, prints `1` and then `2`; the store has exactly two tasks with this text; `status` twice with the command and once with the module gives the same output and 0.
- Criterion 8: `python -m commiteam.runner --help` gives 0 and starts with `usage: commiteam.runner `. The scripts of the distribution `commiteam` are only `commiteam`.
- Criteria 2 and 3 on a real installation: by hand by the maintainer, as the task says. No automatic test builds or installs a wheel, because the check has no network.
- Criterion 9: the engineer compares each documented command with `--help` and with the file name that `uv build --wheel` prints. No test of the text. Remove `dist/` after a local build: it is not in `.gitignore`, and that file is closed.
- Criterion 10: `make check`.

## Risks

- The installation of the real wheel from PyPI on a Mac was not tried here. Check: the maintainer's step by hand from "Done when", with the commands from `README.md`.