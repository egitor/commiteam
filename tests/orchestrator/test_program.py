"""The two ways to start the program: the command of the installed package and the
module."""

import subprocess
import sys
from importlib.metadata import distribution, entry_points
from pathlib import Path

import pytest

from commiteam.orchestrator.__main__ import main

from .world import World

# Not resolved: the script is next to the Python of the environment, not of its link.
COMMAND = (str(Path(sys.executable).with_name("commiteam")),)
MODULE = (sys.executable, "-m", "commiteam.orchestrator")


def start(
    program: tuple[str, ...], *args: str, stdin: str = ""
) -> tuple[int, str, str]:
    done = subprocess.run(
        [*program, *args], input=stdin, capture_output=True, text=True, check=False
    )
    return done.returncode, done.stdout, done.stderr


def test_the_package_names_the_command() -> None:
    (command,) = entry_points(group="console_scripts", name="commiteam")

    assert command.load() is main


def test_the_runner_gets_no_command() -> None:
    scripts = distribution("commiteam").entry_points.select(group="console_scripts")
    code, out, _ = start((sys.executable, "-m", "commiteam.runner"), "--help")

    assert [script.name for script in scripts] == ["commiteam"]
    assert code == 0
    assert out.startswith("usage: commiteam.runner ")


def test_both_ways_show_the_same_help() -> None:
    code, out, err = start(COMMAND, "--help")

    assert (code, err) == (0, "")
    assert out.startswith("usage: commiteam ")
    assert "send-back" in out
    assert start(MODULE, "--help") == (code, out, err)


@pytest.mark.parametrize(
    ("args", "expected", "message"),
    [
        (["status"], 2, "commiteam: error: the following arguments are required"),
        (["--config", "none.yaml", "status"], 1, "Error: cannot read the config"),
    ],
)
def test_both_ways_refuse_in_the_same_way(
    args: list[str], expected: int, message: str
) -> None:
    code, out, err = start(COMMAND, *args)

    assert (code, out) == (expected, "")
    assert message in err
    assert start(MODULE, *args) == (code, out, err)


def test_both_ways_work_with_the_same_queue(world: World) -> None:
    config = ("--config", str(world.config_file))
    empty = start(COMMAND, *config, "status")

    for program, number in ((COMMAND, 1), (MODULE, 2)):
        code, out, _ = start(program, *config, "add", "Add zero", stdin="Support 0.")
        assert (code, out.strip()) == (0, str(number))
    status = start(COMMAND, *config, "status")

    assert (empty[0], status[0]) == (0, 0)
    assert "No unfinished tasks." in empty[1]
    tasks = [(task.title, task.text) for task in world.store.tasks()]
    assert tasks == [("Add zero", "Support 0.")] * 2
    assert start(COMMAND, *config, "status")[:2] == status[:2]
    assert start(MODULE, *config, "status")[:2] == status[:2]
