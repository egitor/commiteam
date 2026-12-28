"""The test world itself (world.py): its copies and its input reader, with
agent_input.py and the whole loop."""

import os
import subprocess
from pathlib import Path

import pytest

from .world import World, commit, commit_change, git


def test_worlds_from_one_ready_repository_are_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ready: Path
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    changed, other = (World(tmp_path / name, monkeypatch, ready) for name in "ab")
    base = git(ready, "rev-parse", "main")
    new = commit(changed.root, base, "new")
    git(changed.root, "update-ref", "refs/heads/main", new)
    git(changed.root, "config", "user.name", "another")
    (changed.root / ".git/objects" / base[:2] / base[2:]).unlink()
    for repo in (other.root, ready):
        assert git(repo, "rev-parse", "main") == base
        assert git(repo, "config", "user.name") == "owner"
        assert git(repo, "cat-file", "-t", base) == "commit"


@pytest.mark.parametrize("gone", ["Makefile", "makefile"])
def test_commit_keeps_names_that_differ_in_case(world: World, gone: str) -> None:
    git(world.root, "config", "core.ignorecase", "true")
    both = commit_change(world.root, "main", {"Makefile": "a", "makefile": "b"})
    one = commit_change(world.root, both, {gone: None})
    names = ["Makefile", "makefile"]
    assert git(world.root, "ls-tree", "--name-only", both).split() == names
    names.remove(gone)
    assert git(world.root, "ls-tree", "--name-only", one).split() == names


@pytest.mark.parametrize(
    "path",
    ["a b.md", "a\nb.md", 'a"\\b.md', "src/\u0438\u0306.md", "src/\udcff.md"],
)
def test_commit_keeps_the_bytes_of_a_name(world: World, path: str) -> None:
    head = commit_change(world.root, "main", {path: ""})
    command = ["git", "-C", str(world.root), "ls-tree", "-r", "-z", "--name-only", head]
    names = subprocess.run(command, check=True, capture_output=True).stdout
    assert names == os.fsencode(path) + b"\0"


def test_commit_is_loose_and_leaves_no_ref(world: World) -> None:
    refs = git(world.root, "for-each-ref")
    files = {f"src/{number}.py": str(number) for number in range(120)}
    head = commit_change(world.root, "main", files)
    assert (world.root / ".git/objects" / head[:2] / head[2:]).is_file()
    assert list((world.root / ".git/objects/pack").iterdir()) == []
    assert git(world.root, "for-each-ref") == refs


def test_failed_commit_raises_and_leaves_no_ref(world: World) -> None:
    refs = git(world.root, "for-each-ref")
    with pytest.raises(subprocess.CalledProcessError):
        commit_change(world.root, "1" * 40, {"a.py": ""})
    assert git(world.root, "for-each-ref") == refs
