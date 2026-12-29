"""Whole loop: the folder of the specification and the design (spec_folder.py).
Plain values are in tests/test_spec_folder.py."""

import json
import subprocess
from collections.abc import Callable
from typing import Any

import pytest

from commiteam.orchestrator import (
    agent_input,
    spec_folder,
)
from commiteam.orchestrator import git as git_calls

from .world import (
    APPROVE,
    BAD_SPEC,
    CO_AUTHORS,
    DESIGN,
    FOLDER,
    HOST_TESTS,
    PULL_BRANCH,
    SPEC,
    Crash,
    World,
    approved,
    assert_nothing_published,
    check_forward,
    commit_change,
    deleted_and_changed,
    git,
    keep,
    open_before_merge,
    waiting_pull,
)

# The folder of the specification and the design in the project


def blob(world: World, commit: str, path: str) -> bytes:
    command = ["git", "-C", str(world.root), "cat-file", "blob", f"{commit}:{path}"]
    return subprocess.run(command, check=True, capture_output=True).stdout


def spec_files(world: World, commit: str) -> list[str]:
    """Every file under docs/spec in the commit."""
    listed = git(world.root, "ls-tree", "-r", "--name-only", commit, "docs/spec")
    return listed.splitlines()


def written(text: str) -> bytes:
    return f"<!-- fmt: off -->\n\n{text}".encode()


def assert_folder(
    world: World,
    commit: str,
    spec: str | None = "Zero is valid.",
    design: str | None = "Change a.py.",
    folder: str = FOLDER,
) -> None:
    texts = {f"{folder}/design.md": design, f"{folder}/spec.md": spec}
    expected = {path: text for path, text in texts.items() if text is not None}
    assert spec_files(world, commit) == list(expected)
    for path, text in expected.items():
        assert blob(world, commit, path) == written(text)


def merged_commit(world: World) -> str:
    assert world.task().state == "merged"
    return world.github.merges[-1][1]


def test_merged_commit_has_the_full_texts(world: World) -> None:
    long = "# Design\n\n" + "A line of the design.\n" * 700 + "The end."
    assert len(long) > 10_000
    world.add()
    world.agents.add("analyst", summary=SPEC)
    answer = {"status": "ready", "design": long, "problems": []}
    world.agents.add("architect", summary=json.dumps(answer))
    world.agents.good()
    world.steps(6)

    head = merged_commit(world)
    assert_folder(world, head, design=long)
    assert blob(world, head, "run-3.py") == b""
    assert world.github.merge_texts == [f"run-3\n\n{CO_AUTHORS}"]


@pytest.mark.parametrize("missing", ["analyst", "architect", "both"])
def test_folder_has_only_the_texts_of_the_task(world: World, missing: str) -> None:
    analyst = None if missing in ("analyst", "both") else "analyst"
    architect = None if missing in ("architect", "both") else "architect"
    world.save_config(analyst=analyst, architect=architect)
    world.restart()
    world.add()
    if analyst:
        world.agents.add("analyst", summary=SPEC)
    if architect:
        world.agents.add("architect", summary=DESIGN)
    world.agents.good()
    world.steps(6)

    head = merged_commit(world)
    assert_folder(
        world,
        head,
        spec="Zero is valid." if analyst else None,
        design="Change a.py." if architect else None,
    )
    told = [agent_input.FOLDER_TITLE in text for _, text, _ in world.agents.calls]
    engineer, reviewer = told[-3], told[-1]
    assert (engineer, reviewer) == (missing != "both", missing != "both")


def test_folder_has_the_specification_that_was_written_again(world: World) -> None:
    second = {"status": "ready", "spec": "Only zero.", "questions": []}
    world.add()
    world.agents.add("analyst", summary=SPEC)
    world.agents.add("architect", summary=BAD_SPEC)
    world.agents.add("analyst", summary=json.dumps(second))
    world.agents.add("architect", summary=DESIGN)
    world.agents.good()
    world.steps(8)

    assert_folder(world, merged_commit(world), spec="Only zero.")


def test_platform_restores_a_folder_that_the_engineer_changed(world: World) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check", "failed", "a test failed")
    world.steps(2)
    changed = {
        f"{FOLDER}/spec.md": "mine",
        f"{FOLDER}/design.md": None,
        f"{FOLDER}/more.md": "mine",
        "src/a.py": "a",
    }
    head = world.task().head_sha
    assert head is not None
    world.agents.tree_of = commit_change(world.root, head, changed)
    world.agents.good()
    world.steps(4)

    assert_folder(world, merged_commit(world))


@pytest.mark.parametrize("attempt", ["first", "later", "all work taken back"])
def test_the_folder_alone_is_no_result(world: World, attempt: str) -> None:
    world.planned()
    base = world.github.base
    start = base
    if attempt != "first":
        world.agents.add("engineer")
        world.agents.add("check", "failed", "a test failed")
        world.steps(2)
        start = str(world.task().head_sha)
    change = {f"{FOLDER}/spec.md": "mine"}
    world.agents.tree_of = (
        base
        if attempt == "all work taken back"
        else commit_change(world.root, start, change)
    )
    attempts = world.task().attempt
    world.agents.add("engineer")
    world.steps(1)

    task = world.task()
    assert (task.state, task.attempt) == ("implement", attempts + 1)
    expected = (
        f"The run changed nothing outside {FOLDER}"
        if attempt == "later"
        else f"The branch has no change against the base commit outside {FOLDER}"
    )
    assert task.note is not None and expected in task.note
    assert task.feedback is not None and expected in task.feedback
    assert_nothing_published(world)


@pytest.mark.parametrize("moment", ["before the save", "before the branch moves"])
def test_crash_while_the_platform_writes_the_folder(
    world: World, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    def crash(*_: object, **__: object) -> None:
        raise Crash(moment)

    world.planned()
    world.agents.good()
    world.steps(1)
    with monkeypatch.context() as broken:
        if moment == "before the save":
            broken.setattr(world.store, "update", crash)
        else:
            broken.setattr(git_calls, "set_branch", crash)
        with pytest.raises(Crash):
            world.loop.step()
    world.restart()
    world.steps(3)

    head = merged_commit(world)
    assert_folder(world, head)
    assert git(world.root, "rev-parse", "agent/run-3") == head
    assert git(world.root, "rev-list", "--count", f"main..{head}") == "2"
    assert sum(role == "engineer" for role, _, _ in world.agents.calls) == 1


def test_cancel_while_the_platform_writes_the_folder(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    make = git_calls.commit_tree

    def cancel_first(*args: Any) -> str:
        world.cancel()
        return make(*args)

    world.planned()
    world.agents.good()
    world.steps(1)
    monkeypatch.setattr(git_calls, "commit_tree", cancel_first)
    world.steps(1)

    task = world.task()
    assert task.state == "cancelled" and task.branch == "agent/run-3"
    assert task.head_sha == git(world.root, "rev-parse", "agent/run-3")
    assert [role for role, _, _ in world.agents.calls[2:]] == ["engineer"]
    assert_nothing_published(world)


def test_moved_base_keeps_the_folder(world: World) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    world.github.move_base()
    world.steps(1)
    check_forward(world, reviewer=False)
    world.steps(1)

    head = merged_commit(world)
    assert_folder(world, head)
    names = git(world.root, "ls-tree", "--name-only", head).splitlines()
    assert {"run-3.py", "base0.py"} <= set(names)


def test_base_moves_twice_under_a_waiting_pull(world: World) -> None:
    waiting_pull(world)
    for _ in range(2):
        world.github.move_base()
        world.loop.refresh()
        task = world.task()
        assert task.state == "check" and task.head_sha is not None
        assert task.pull_head == world.github.pushed[PULL_BRANCH] != task.head_sha
        assert_folder(world, task.head_sha)
        world.agents.add("check")
        world.steps(2)
        assert world.task().state == "waits_merge"
        assert world.github.pushed[PULL_BRANCH] == task.head_sha


def test_kept_merge_has_the_folder(world: World) -> None:
    deleted_and_changed(
        world, {"src/a.md": None, "src/b.py": "b"}, {"src/a.md": "main\n"}, False
    )
    world.agents.keep(keep("Main needs the file."))
    world.steps(1)
    check_forward(world)
    world.steps(1)

    assert_folder(world, merged_commit(world))


def test_renamed_docs_folder_gives_no_conflict_in_our_files(world: World) -> None:
    text = "".join(f"line {number}\n" for number in range(20))
    base = commit_change(world.root, world.github.base, {"docs/guide.md": text})
    world.github.base = base
    change = {"docs/new.md": "new", "src/a.py": "a"}
    world.agents.tree_of = commit_change(world.root, base, change)
    world.planned()
    world.agents.good()
    world.steps(3)
    renamed = {"docs/guide.md": None, "src/guide.md": text}
    world.github.base = commit_change(world.root, base, renamed)
    world.steps(1)

    task = world.task()
    assert task.head_sha is not None
    assert task.base_moves, task.note
    conflicted_paths = task.base_moves[-1].conflicts
    # git moves the new file of the task, and only that one.
    assert conflicted_paths == ("src/new.md",)
    assert_folder(world, task.head_sha)


@pytest.mark.parametrize("with_pull", [False, True])
def test_base_has_everything_but_the_folder(
    world: World, command: Callable[..., tuple[int, str]], with_pull: bool
) -> None:
    if with_pull:
        waiting_pull(world)
    else:
        world.planned()
        world.agents.good()
        world.steps(3)
    pushed = dict(world.github.pushed)
    world.github.base = commit_change(world.root, world.github.base, {"run-3.py": ""})
    if with_pull:
        world.loop.refresh()
    else:
        world.steps(1)

    task = world.task()
    assert task.state == "needs_owner" and task.note is not None
    assert "main already has all the changes of the task." in task.note
    assert ("Merge or close PR #1." in task.note) == with_pull
    for _ in range(2):
        code, text = command("status")
        assert code == 0
        assert "main already has all the changes of the task." in text
        assert ("Merge or close PR #1." in text) == with_pull
    assert world.github.pushed == pushed
    assert world.github.merges == []


def test_send_back_twice_keeps_one_folder(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    waiting_pull(world)
    for _ in range(2):
        assert send_back()[0] == 0
        world.agents.add("engineer")
        world.agents.add("check")
        world.steps(3)
        assert (world.task().state, world.task().pull) == ("waits_merge", 1)
        assert_folder(world, world.github.pushed[PULL_BRANCH])
    assert list(world.github.pulls) == [1]


def test_tasks_with_one_title_have_their_own_folders(world: World) -> None:
    world.add()
    world.add()
    folders = [FOLDER, FOLDER.replace("-1-add-zero", "-2-add-zero")]
    for task_id in (1, 2):
        world.agents.plan()
        world.agents.good()
        world.steps(6)
        assert world.task(task_id).state == "merged"
        world.github.base = world.github.merges[-1][1]

    files = spec_files(world, world.github.base)
    assert files == [
        f"{folder}/{name}" for folder in folders for name in ("design.md", "spec.md")
    ]


@pytest.mark.parametrize("zone", ["none", "protected", "guard"])
def test_the_folder_does_not_make_a_pull_wait(world: World, zone: str) -> None:
    if zone == "protected":
        world.save_zones(protected=["docs/spec"])
    elif zone == "guard":
        world.save_zones(guards={"paths": ["docs/spec"], "host_tests": HOST_TESTS})
    world.restart()
    world.add()
    world.agents.plan()
    world.agents.good()
    world.steps(6)

    task = world.task()
    assert (task.state, task.note) == ("merged", None)
    body = world.github.pulls[1]["body"]
    assert "protected" not in body and HOST_TESTS not in body


def test_another_file_in_the_spec_folder_still_waits(world: World) -> None:
    approved(world, {"docs/spec/notes.md": "x", "src/a.py": "a"})
    world.steps(1)

    task = world.task()
    assert task.state == "waits_merge" and task.note is not None
    assert "files changed: 1." in task.note
    assert task.base_sha is not None and task.head_sha is not None
    waits = world.loop.open_pull.protected(task, task.base_sha, task.head_sha)
    assert waits == ["docs/spec/notes.md"]


@pytest.mark.parametrize("name", ["spec.md", "design.md"])
def test_another_text_in_the_folder_still_waits(world: World, name: str) -> None:
    approved(world, {"src/a.py": "a"})
    task = world.task()
    assert task.base_sha is not None and task.head_sha is not None
    protected = world.loop.open_pull.protected
    # The texts of the platform do not wait, so only the other text does below.
    assert protected(task, task.base_sha, task.head_sha) == []

    other = commit_change(world.root, task.head_sha, {f"{FOLDER}/{name}": "mine"})

    assert f"{FOLDER}/{name}" in protected(task, task.base_sha, other)


@pytest.mark.parametrize("name", ["spec", "design"])
def test_folder_follows_a_changed_text(world: World, name: str) -> None:
    approved(world, {"src/a.py": "a"})
    task = world.task()
    head = task.head_sha
    assert head is not None and spec_folder.is_written(world.root, head, task)

    changes: dict[str, Any] = {name: "New text."}
    assert world.store.update(task, **changes)
    task = world.task()
    assert not spec_folder.is_written(world.root, head, task)
    author = world.loop.config.author
    added = spec_folder.add_folder(world.root, world.store, task, author, "main")

    assert added is not None and added.head_sha is not None
    assert added.head_sha != head
    assert blob(world, added.head_sha, f"{FOLDER}/{name}.md") == written("New text.")


@pytest.mark.parametrize("step", ["check", "review", "publish"])
def test_commit_of_an_older_version_gets_the_folder(
    world: World, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    world.planned()
    world.agents.good()
    with monkeypatch.context() as older:
        older.setattr(spec_folder, "folder_path", lambda task: None)
        world.steps({"check": 1, "review": 2, "publish": 3}[step])
    old = world.task()
    assert old.state == step and old.head_sha is not None
    assert spec_files(world, old.head_sha) == []
    world.agents.script.clear()
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps({"check": 3, "review": 4, "publish": 4}[step])

    task = world.task()
    assert task.attempt == 0
    head = merged_commit(world)
    assert head != old.head_sha
    assert_folder(world, head)


def test_open_pull_of_an_older_version_stays(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as older:
        older.setattr(spec_folder, "folder_path", lambda task: None)
        old = open_before_merge(world)
    world.steps(1)

    head = merged_commit(world)
    assert head == old.head_sha
    assert spec_files(world, head) == []


def test_sent_back_pull_of_an_older_version_gets_the_folder(
    world: World,
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as older:
        older.setattr(spec_folder, "folder_path", lambda task: None)
        waiting_pull(world)
    assert send_back()[0] == 0
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(3)

    assert world.task().state == "waits_merge"
    assert_folder(world, world.github.pushed[PULL_BRANCH])


def test_blocked_folder_goes_to_the_owner_before_the_engineer(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    free = world.github.base
    world.github.base = commit_change(world.root, free, {"docs/spec": "x"})
    world.planned()
    world.steps(1)
    task = world.task()
    assert (task.state, task.resume) == ("needs_owner", "implement")
    assert task.note is not None and "`docs/spec` is not a folder" in task.note
    assert "run `retry 1`." in task.note
    assert len(world.agents.calls) == 2

    world.github.base = commit_change(world.root, free, {"a.py": ""})
    assert command("retry", "1")[0] == 0
    world.agents.good()
    world.steps(4)
    assert_folder(world, merged_commit(world))


@pytest.mark.parametrize("path", ["docs", "docs/spec"])
def test_engineer_who_blocks_the_folder_fails_the_attempt(
    world: World, path: str
) -> None:
    world.planned()
    change = {path: "x" * 1_000_000, "src/a.py": "a"}
    world.agents.tree_of = commit_change(world.root, world.github.base, change)
    world.agents.add("engineer")
    world.steps(1)

    task = world.task()
    assert (task.state, task.attempt, task.branch) == ("implement", 1, None)
    assert task.feedback is not None
    assert (
        f"`{path}` is not a folder in the result, so the platform cannot write the "
        "specification and the design there.\n"
    ) in task.feedback


def test_base_that_blocks_the_folder_stops_the_merge(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.planned()
    world.agents.good()
    world.steps(3)
    free = world.github.base
    world.github.base = commit_change(world.root, free, {"docs/spec": "x"})
    world.steps(1)
    task = world.task()
    assert task.state == "needs_owner" and task.note is not None
    assert "`docs/spec` is not a folder" in task.note and "`retry 1`" in task.note
    assert_nothing_published(world)

    world.github.base = commit_change(world.root, free, {"a.py": ""})
    assert command("retry", "1")[0] == 0
    world.steps(1)
    check_forward(world, reviewer=False)
    world.steps(1)
    assert_folder(world, merged_commit(world))
