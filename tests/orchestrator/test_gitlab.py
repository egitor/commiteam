"""A project on GitLab: what the commands and the loop do with the configuration. The
way of a task is in tests/test_flow.py."""

import argparse
from pathlib import Path
from typing import Any

import pytest

from commiteam.orchestrator.__main__ import _git_host, _start_loop
from commiteam.orchestrator.github import GitHub
from commiteam.runner.config import load_config
from commiteam.runner.process import RunError

from .world import GITLAB, FakeGitHub, World, use_gitlab, use_token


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
