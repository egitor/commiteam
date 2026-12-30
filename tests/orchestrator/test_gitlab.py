"""A project on GitLab: what the commands and the loop do with the configuration. The
way of a task is in tests/test_flow.py."""

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from commiteam.orchestrator.__main__ import _git_host, _start_loop
from commiteam.orchestrator.github import GitHub
from commiteam.runner.config import load_config
from commiteam.runner.process import RunError

from .world import FakeGitHub, World, use_token

GITLAB: dict[str, Any] = {
    "url": "https://gitlab.example.com",
    "project": "group/name",
    "token_command": ["false"],
}


def use_gitlab(world: World, **change: Any) -> None:
    config = yaml.safe_load(world.config_file.read_text())
    config.pop("github", None)
    config |= {"gitlab": GITLAB | change, "publish": {"merge": "manual"}}
    world.config_file.write_text(yaml.safe_dump(config))


def test_the_configuration_chooses_the_adapter(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_token(monkeypatch)
    assert isinstance(_git_host(load_config(world.config_file)), GitHub)
    built: list[tuple[Any, ...]] = []

    def build(*args: Any) -> FakeGitHub:
        built.append(args)
        return world.github

    monkeypatch.setattr("commiteam.orchestrator.__main__.GitLab", build)
    use_gitlab(world, ca_file="~/ca.pem")
    _git_host(load_config(world.config_file))
    assert built == [(GITLAB["url"], GITLAB["project"], "t", Path.home() / "ca.pem")]


@pytest.mark.parametrize("key", ["url", "project", "token_command", "ca_file"])
def test_changed_gitlab_settings_end_the_loop(world: World, key: str) -> None:
    use_gitlab(world)
    world.restart()
    world.add()
    changed = {
        "url": "https://other.example.com",
        "project": "group/other",
        "token_command": ["true"],
        "ca_file": "/ca.pem",
    }
    use_gitlab(world, **{key: changed[key]})
    with pytest.raises(RunError, match="gitlab or github changed"):
        world.loop.step()
    assert world.agents.calls == []


def test_change_of_the_host_ends_the_loop(world: World) -> None:
    world.add()
    use_gitlab(world)
    with pytest.raises(RunError, match="restart the loop"):
        world.loop.step()
    assert world.agents.calls == []


def test_change_while_the_token_command_runs_ends_the_loop(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The adapter has the old host, so the loop must not take the new one as its
    own."""

    class ChangingToken:
        def read(self) -> str:
            use_gitlab(world)
            return "t"

    monkeypatch.setattr(
        "commiteam.orchestrator.__main__._secret_source", lambda _: ChangingToken()
    )
    args = argparse.Namespace(config=world.config_file)
    loop = _start_loop(args, load_config(world.config_file), world.store)

    with pytest.raises(RunError, match="restart the loop"):
        loop.refresh()


def test_wrong_gitlab_settings_make_the_loop_wait(world: World) -> None:
    use_gitlab(world)
    world.restart()
    world.add()
    use_gitlab(world, url="http://gitlab.example.com")
    assert not world.loop._look()
    assert (world.task().state, world.agents.calls) == ("analyze", [])


def test_add_issue_is_not_possible_yet(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object) -> None:
        raise AssertionError("no token and no request")

    for name in ("TokenCommand", "GitHub", "GitLab"):
        monkeypatch.setattr(f"commiteam.orchestrator.__main__.{name}", forbidden)
    use_gitlab(world)

    code, output = command("add", "--issue", "42")

    assert code == 1 and "not possible yet with a GitLab project" in output
    assert world.store.tasks() == []
