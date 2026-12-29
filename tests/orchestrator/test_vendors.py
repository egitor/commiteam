"""Whole loop: models and vendors of roles that check each other (evidence.py,
configuration.py, pull_text.py)."""

import io
import sqlite3
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from commiteam.orchestrator import (
    evidence,
    pull_text,
    store,
)
from commiteam.orchestrator.configuration import (
    RolesError,
)
from commiteam.orchestrator.git_host import Merge
from commiteam.orchestrator.store import (
    Task,
)
from commiteam.runner.process import RunError

from .world import (
    APPROVE,
    CHANGES,
    DESIGN,
    LABEL,
    NO_SHARES,
    OWNER_FEEDBACK,
    OWNER_SECTION,
    PULL_BRANCH,
    SPEC,
    Crash,
    World,
    after_shares,
    after_the_first_read,
    approved,
    assert_described,
    assert_nothing_published,
    assert_waits_for_the_owner,
    check_forward,
    code_roles,
    commit,
    done,
    fail_the_merge,
    forget,
    git,
    save_role,
    use_token,
    waiting_pull,
    warnings_of,
)

# Vendors and the configuration


def test_vendors_swapped_before_the_review(world: World) -> None:
    """Claude wrote the code. After the swap the same model would review it."""
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(1)
    world.swap_vendors()
    world.restart()
    world.steps(2)
    task = world.task()
    assert (task.state, task.resume, task.attempt) == ("needs_owner", "review", 0)
    assert task.note is not None and "same model" in task.note
    assert [call[0] for call in world.agents.calls][-1] == "check"
    assert_nothing_published(world)


def test_vendors_swapped_during_the_review(world: World) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    world.agents.before = world.swap_vendors
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt) == ("needs_owner", 0)
    assert task.note is not None and "same model" in task.note
    assert world.runs() == 5
    assert_nothing_published(world)

    # The saved verdict does not count, so another reviewer must look.
    save_role(world.roles, "reviewer", "codex", [])
    save_role(world.roles, "engineer", "claude", "zones")
    world.agents.before = lambda: None
    assert world.store.update(task, state="publish")
    world.steps(1)
    assert world.task().state == "review"
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    assert world.task().state == "merged"


def test_vendors_swapped_after_the_approval(world: World) -> None:
    """The approval came from another vendor than the author, so it is valid."""
    world.planned()
    world.agents.good()
    world.steps(3)
    world.swap_vendors()
    world.restart()
    world.steps(1)
    assert world.task().state == "merged"
    body = world.github.pulls[1]["body"]
    assert "Role `engineer`, model `claude-model`, effort `high`" in body
    assert "Role `reviewer`, model `codex-model`, effort `high`" in body


def test_vendors_swapped_before_the_design(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    """Codex wrote the specification. After the swap Codex makes the design too."""
    world.add()
    world.agents.add("analyst", summary=SPEC)
    world.steps(1)
    world.swap_vendors()
    world.restart()
    world.agents.add("architect", summary=DESIGN)
    world.steps(1)
    assert world.task().state == "implement"
    status = command("status")[1]
    assert "Configuration:" not in status
    assert (
        "work of this task: The analyst `analyst` (model `codex-model`) "
        "and the architect `architect` (model `codex-model`)" in status
    )


# One vendor for both roles of a pair

MISS = "Models of one vendor more often miss the same error"


STRENGTH = "the checker must not be weaker than the author"


SAME = "Both roles have the same model."


NO_OTHER = "without a code review by another vendor"


def plan_roles(world: World, analyst: str, architect: str) -> None:
    save_role(world.roles, "analyst", "claude", [], model=analyst)
    save_role(world.roles, "architect", "claude", [], model=architect)


@pytest.mark.parametrize(
    ("pair", "models"),
    [
        ("plan", ("claude-a", "claude-a")),
        ("plan", ("claude-a", "claude-b")),
        ("code", ("claude-a", "claude-b")),
    ],
)
def test_one_vendor_works_with_a_warning(
    world: World,
    command: Callable[..., tuple[int, str]],
    start_log: Callable[[], str],
    pair: str,
    models: tuple[str, str],
) -> None:
    (plan_roles if pair == "plan" else code_roles)(world, *models)
    log = start_log()
    code, status = command("status")
    assert code == 0 and status.startswith("Configuration: ")
    assert status.endswith("\nNo unfinished tasks.\n") and "work of" not in status

    world.add()
    world.agents.plan()
    world.agents.good()
    world.steps(5)
    work = command("status")[1].split("work of this task: ")[1]
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.feedback) == ("merged", 0, None)
    assert world.github.merges == [(1, task.head_sha, "Add zero (#1)")]
    assert [role for role, _, _ in world.agents.calls] == [
        *("analyst", "architect", "engineer", "check", "reviewer")
    ]
    assert world.runs() == 5
    first, second = (
        ("analyst", "architect") if pair == "plan" else ("engineer", "reviewer")
    )
    for text in (log, status, work, warnings_of(world.github.pulls[1]["body"])):
        assert f"The {first} `{first}` (model `{models[0]}`)" in text
        assert f"the {second} `{second}` (model `{models[1]}`)" in text
        assert MISS in text and STRENGTH in text
        assert (SAME in text) == (models[0] == models[1])
        target = "the target branch" if text in (status, work) else "`main`"
        assert (f"can go into {target} {NO_OTHER}" in text) == (pair == "code")
    assert done(world).count(LABEL) == (1 if pair == "code" else 0)


def test_two_vendors_give_no_warning(
    world: World,
    command: Callable[..., tuple[int, str]],
    start_log: Callable[[], str],
) -> None:
    assert start_log() == ""
    world.planned()
    world.agents.good()
    world.steps(3)
    status = command("status")[1]
    assert status == f"{NO_SHARES}1 | publish | failed attempts 0 | Add zero\n"
    world.steps(1)
    assert world.task().state == "merged" and world.task().note is None
    assert "vendor" not in world.github.pulls[1]["body"]
    assert "vendor" not in done(world)


@pytest.mark.parametrize("absent", ["analyst", "reviewer"])
def test_pair_with_an_absent_role_gives_no_warning(
    world: World,
    command: Callable[..., tuple[int, str]],
    start_log: Callable[[], str],
    absent: str,
) -> None:
    if absent == "reviewer":
        # The same model is no problem either: this role does not work.
        code_roles(world, "claude-a", "claude-a")
    else:
        plan_roles(world, "claude-a", "claude-a")
    world.save_config_with(**{absent: None})
    assert start_log() == ""
    assert command("status") == (0, f"{NO_SHARES}No unfinished tasks.\n")


def test_same_model_of_engineer_and_reviewer_is_refused(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_token(monkeypatch)
    for effort in ("high", "max"):
        save_role(world.roles, "reviewer", "claude", [], effort=effort)
        code, text = command("run")
        assert code == 1 and text.startswith("Error: ") and text.count("\n") == 1
        for part in (
            "the engineer 'engineer' and the reviewer 'reviewer'",
            "same model 'claude-model'",
            "Another effort is not enough: choose a different model",
        ):
            assert part in text
        code, text = command("status")
        assert code == 0 and text.startswith("Configuration: the roles cannot be used")
        assert "same model 'claude-model'" in text


def test_same_model_while_the_loop_works(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    """The loop stops before any new work, and nothing of the task is lost."""
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(3)
    before, history = world.task(), world.store.timeline(1)
    assert before.state == "implement" and before.feedback
    code_roles(world, "claude-a", "claude-a")
    with pytest.raises(RolesError, match=r"Correct the roles.*unchanged"):
        world.loop.step()
    assert (world.task(), world.store.timeline(1)) == (before, history)
    assert len(world.agents.calls) == 5
    code, status = command("status")
    assert code == 0 and "same model 'claude-a'" in status
    assert "1 | implement | failed attempts 1" in status

    code_roles(world, "claude-a", "claude-b")
    world.restart()
    world.agents.good()
    world.steps(4)
    assert "zero is lost" in world.agents.calls[5][1]
    assert (world.task().state, world.task().attempt) == ("merged", 1)


def test_same_model_with_a_waiting_pull_whose_base_moved(world: World) -> None:
    waiting_pull(world, "reviewer")
    before = world.task()
    world.github.move_base()
    code_roles(world, "claude-a", "claude-a")
    with pytest.raises(RolesError):
        world.loop.refresh()
    assert world.task() == before
    code_roles(world)
    world.loop.refresh()
    assert world.task().state == "check"


@pytest.mark.parametrize(
    ("into", "pair"), [(True, "plan"), (True, "code"), (False, "code")]
)
def test_warning_follows_the_work_and_not_the_configuration(
    world: World, command: Callable[..., tuple[int, str]], pair: str, into: bool
) -> None:
    """The roles change after the author worked and before the check of its work."""
    author, checker = (
        ("analyst", "architect") if pair == "plan" else ("engineer", "reviewer")
    )
    other = "codex" if into else "claude"
    write: str | list[str] = "zones" if pair == "code" else []
    save_role(world.roles, author, "claude", write, model="claude-old")
    save_role(world.roles, checker, other, [], model=f"{other}-first")
    world.add()
    world.agents.plan()
    world.agents.good()
    world.steps(1 if pair == "plan" else 4)
    # Now the configuration says the opposite of what the work will be.
    now = "claude" if into else "codex"
    save_role(world.roles, author, "codex", write, model="codex-new")
    save_role(world.roles, checker, now, [], model=f"{now}-checks")
    world.steps(1)
    status = command("status")[1]
    expected = (
        f"The {author} `{author}` (model `claude-old`) "
        f"and the {checker} `{checker}` (model `claude-checks`)"
    )
    assert (f"work of this task: {expected}" in status) == into
    assert ("work of this task" in status) == into
    assert (f"Configuration: The {author}" in status) == (not into)
    if pair == "plan":
        # The planners are gone, but the design still comes from them.
        world.save_config_with(analyst=None, architect=None)
        world.steps(3)
    world.steps(1)
    assert world.task().state == "merged"
    section = warnings_of(world.github.pulls[1]["body"])
    assert (expected in section, "codex-new" in section) == (into, False)
    assert bool(section) == into
    assert (LABEL in done(world)) == (into and pair == "code")


def test_warning_names_the_model_that_really_reviewed(world: World) -> None:
    """The role changes after the check of the loop and before the run reads it."""
    world.planned()
    world.agents.good()
    world.steps(2)
    world.agents.before = lambda: code_roles(world)
    world.steps(1)
    save_role(world.roles, "reviewer", "codex", [])
    world.steps(1)
    assert world.task().state == "merged"
    section = warnings_of(world.github.pulls[1]["body"])
    assert "the reviewer `reviewer` (model `claude-b`)" in section
    assert LABEL in done(world)


def test_approval_stays_valid_after_any_change_of_the_roles(world: World) -> None:
    code_roles(world)
    world.planned()
    world.agents.good()
    world.steps(3)
    world.add()
    code_roles(world, "claude-c", "claude-c")
    world.steps(1)
    assert world.task(1).state == "merged"
    section = warnings_of(world.github.pulls[1]["body"])
    assert "claude-model" in section and "claude-b" in section
    assert "claude-c" not in section
    with pytest.raises(RolesError):
        world.loop.step()
    assert world.task(2).fresh


def test_model_of_an_earlier_engineer_may_not_review(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check", "failed", "red")
    world.steps(2)
    code_roles(world, engineer="claude-c", reviewer="claude-model")
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(3)
    task = world.task()
    assert (task.state, task.resume, task.attempt) == ("needs_owner", "review", 1)
    assert task.note is not None
    assert "`reviewer` (model `claude-model`) has the same model" in task.note
    assert "`retry 1`" in task.note
    assert len(world.agents.calls) == 6
    assert_nothing_published(world)

    save_role(world.roles, "reviewer", "claude", [], model="claude-b")
    assert command("retry", "1")[0] == 0
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    assert world.task().state == "merged"
    section = warnings_of(world.github.pulls[1]["body"])
    for model in ("claude-c", "claude-model", "claude-b"):
        assert section.count(f"`{model}`") == 1


@pytest.mark.parametrize("how", ["crash", "lost answer", "cancel"])
def test_digest_names_the_merge_once(
    world: World, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    code_roles(world)
    world.planned()
    world.agents.good()
    world.steps(3)
    merge = world.github.merge

    def merge_then(*args: Any, **kwargs: Any) -> Any:
        result = merge(*args, **kwargs)
        if how == "lost answer":
            raise RunError("no response after the merge")
        world.cancel()
        return result

    if how == "crash":
        world.github.crash_after = "merge"
        with pytest.raises(Crash):
            world.loop.step()
    else:
        monkeypatch.setattr(world.github, "merge", merge_then)
        world.steps(1)
    save_role(world.roles, "reviewer", "codex", [])
    world.restart()
    for _ in range(2):
        world.loop.refresh()
    task = world.task()
    assert task.state == "merged" and len(world.github.merges) == 1
    assert task.note is not None and task.note.startswith(LABEL)
    assert ("cancelled" in task.note) == (how == "cancel")
    assert done(world).count(LABEL) == 1


def test_discarded_approval_gives_no_label(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    code_roles(world)
    world.planned()
    world.agents.good()
    world.steps(3)
    task = world.task()
    assert world.store.update(task, state="needs_owner", resume="publish")
    assert "work of this task" in command("status")[1]
    assert command("retry", "1", "--from", "review")[0] == 0
    assert "work of this task" not in command("status")[1]
    save_role(world.roles, "reviewer", "codex", [])
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    assert world.task().state == "merged" and world.task().note is None
    assert warnings_of(world.github.pulls[1]["body"]) == ""


def protected_pull(world: World, owner_text: str = "") -> str:
    """A PR with an approval of the same vendor. It waits for the maintainer."""
    code_roles(world)
    approved(world, {"Makefile": "a"})
    world.steps(1)
    assert_waits_for_the_owner(world, 1)
    body = world.github.pulls[1]["body"]
    assert "`claude-b`" in warnings_of(body)
    world.github.pulls[1]["body"] = body + owner_text
    return world.github.pushed[PULL_BRANCH]


@pytest.mark.parametrize("merged", ["published", "foreign"])
def test_label_belongs_to_the_merged_commit(
    world: World, send_back: Callable[..., tuple[int, str]], merged: str
) -> None:
    """The maintainer merges the PR while a revision is in work."""
    published = protected_pull(world)
    assert send_back()[0] == 0
    world.agents.add("engineer")
    world.steps(1)
    if merged == "foreign":
        foreign = commit(world.root, published, "foreign")
        world.github.pushed[PULL_BRANCH] = foreign
    world.github.pulls[1]["state"] = "merged"
    world.loop.refresh()
    note = world.task().note
    assert world.task().state == "merged" and note is not None
    assert note.startswith(LABEL) == (merged == "published")
    assert (LABEL in done(world)) == (merged == "published")


def test_revision_replaces_the_warning(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    """Two engineers of two vendors wrote the new commit, and the reviewer changed."""
    mine = "\n\n### Maintainer note\n\nKeep this.\n"
    old_head = protected_pull(world, mine)
    old = warnings_of(world.github.pulls[1]["body"])
    assert world.add() == 2
    assert send_back()[0] == 0
    save_role(world.roles, "engineer", "codex", "zones", model="codex-new")
    save_role(world.roles, "reviewer", "claude", [], model="claude-c")
    world.agents.good()
    world.steps(3)
    assert world.github.pushed[PULL_BRANCH] == old_head
    assert warnings_of(world.github.pulls[1]["body"]) == old

    world.github.fail = "edit_pull"
    world.steps(1)
    when = world.task().not_before
    assert world.task().state == "publish" and when is not None
    assert warnings_of(world.github.pulls[1]["body"]) == old
    world.github.fail = ""
    world.clock.time = when
    world.restart()
    world.steps(1)
    pull = world.github.pull(1)
    assert world.task().state == "waits_merge" and list(world.github.pulls) == [1]
    assert pull.head == world.task().head_sha != old_head
    assert "Maintainer note" not in pull.body
    section = warnings_of(pull.body)
    assert "`claude-model`" in section and "`claude-c`" in section
    assert "claude-b" not in section and "codex-new" not in section
    assert world.github.merges == [] and world.task(2).fresh
    assert OWNER_FEEDBACK in pull.body


def test_carried_pull_gets_the_warning_of_its_new_review(world: World) -> None:
    old_head = protected_pull(world)
    world.github.move_base()
    save_role(world.roles, "reviewer", "codex", [])
    world.loop.refresh()
    # Only a repair gets a new review: a clean move keeps the old one.
    world.agents.add("check", status="failed")
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(4)
    assert world.github.pushed[PULL_BRANCH] == old_head
    assert "`claude-b`" in warnings_of(world.github.pulls[1]["body"])
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull) == ("waits_merge", 1)
    assert world.github.pushed[PULL_BRANCH] == task.head_sha != old_head
    assert warnings_of(world.github.pulls[1]["body"]) == ""
    assert world.github.merges == []


@pytest.mark.parametrize("merger", ["platform", "maintainer"])
def test_kept_approval_keeps_the_warning_about_one_vendor(
    world: World, merger: str
) -> None:
    code_roles(world)
    files: dict[str, str | None] = {"src/a.py": "a"}
    if merger == "maintainer":
        files = {"Makefile": "a"}
    approved(world, files)
    if merger == "maintainer":
        world.steps(1)
    # The warning is about the review that was made, not about the next reviewer.
    save_role(world.roles, "reviewer", "codex", [])
    world.github.move_base()
    world.loop.refresh()
    if merger == "platform":
        world.steps(1)
    check_forward(world, reviewer=False)
    world.steps(1)
    body = world.github.pulls[1]["body"]
    assert "`claude-b`" in warnings_of(body)
    assert "before the last move of `main`" in body
    if merger == "maintainer":
        world.github.pulls[1]["state"] = "merged"
        world.loop.refresh()
    assert world.task().state == "merged"
    assert LABEL in done(world)


def test_review_with_an_unknown_model_is_not_kept(world: World) -> None:
    code_roles(world)
    approved(world, {"src/a.py": "a"})
    world.github.move_base()
    world.steps(1)
    forget(world, "review", "model")
    world.agents.add("check")
    world.steps(1)
    assert (world.task().state, world.github.merges) == ("review", [])


@pytest.mark.parametrize("change", ["head", "base"])
def test_moved_pull_is_not_merged_after_a_review_by_one_vendor(
    world: World, change: str
) -> None:
    code_roles(world)
    fail_the_merge(world, {"src/a.py": "a"})
    if change == "head":
        world.github.pushed[PULL_BRANCH] = "b" * 40
    else:
        world.github.pulls[1]["base"] = "other"
    world.steps(1)
    assert world.task().state == "needs_owner"
    assert world.github.merges == []


def two_vendor_revision(world: World, send_back: Callable[..., tuple[int, str]]) -> str:
    """A PR that another vendor approved is sent back, and the new commit passed its
    check. Return the published commit."""
    approved(world, {"Makefile": "a"})
    world.steps(1)
    assert_waits_for_the_owner(world, 1)
    assert warnings_of(world.github.pulls[1]["body"]) == ""
    assert send_back()[0] == 0
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(2)
    return world.github.pushed[PULL_BRANCH]


def test_refused_review_of_the_published_commit_gives_no_label(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    """The branch goes back to the published commit just before the reviewer starts."""
    published = two_vendor_revision(world, send_back)
    code_roles(world)
    branch = world.task().branch
    world.agents.before = lambda: git(
        world.root, "update-ref", f"refs/heads/{branch}", published
    )
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(1)
    task = world.task()
    assert task.state == "needs_owner"
    assert task.note is not None and "changed outside the platform" in task.note
    # The run stays in the history, but its verdict is not an approval.
    assert len(world.store.task_runs(1, "review")) == 2
    approval = evidence.commit_approval(world.store, task, published)
    assert approval is not None and approval.agent == "codex"

    world.github.pulls[1]["state"] = "merged"
    world.loop.refresh()
    assert world.task().state == "merged"
    assert "vendor" not in (world.task().note or "") and LABEL not in done(world)


@pytest.mark.parametrize("gap", ["vendor", "commit"])
@pytest.mark.parametrize("opened", [False, True])
def test_unknown_author_is_not_pushed_without_a_reviewer(
    world: World, send_back: Callable[..., tuple[int, str]], gap: str, opened: bool
) -> None:
    if opened:
        two_vendor_revision(world, send_back)
    else:
        world.planned()
        world.agents.add("engineer")
        world.agents.add("check")
        world.steps(2)
    pushed, edits = dict(world.github.pushed), list(world.github.edits)
    forget(world, "implement", "agent" if gap == "vendor" else "output_sha")
    world.save_config(reviewer=None)
    world.steps(2)
    task = world.task()
    assert (task.state, task.attempt) == ("needs_owner", 0)
    assert task.note is not None and "It is unknown who wrote" in task.note
    way = "Merge or close PR #1" if opened else "`retry 1 --from implement`"
    assert way in task.note
    assert (world.github.pushed, world.github.edits) == (pushed, edits)
    assert len(world.github.pulls) == opened and world.github.merges == []


def test_clock_that_goes_back_keeps_the_plan_warning(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    plan_roles(world, "claude-a", "claude-b")
    world.add()
    world.agents.plan()
    world.agents.good()
    world.steps(1)
    world.clock.time -= timedelta(days=1)
    world.steps(1)
    expected = "(model `claude-a`) and the architect `architect` (model `claude-b`)"
    assert expected in command("status")[1]
    world.steps(4)
    assert world.task().state == "merged"
    assert expected in warnings_of(world.github.pulls[1]["body"])


def test_status_reads_only_the_runs_that_it_needs(
    world: World,
    command: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.planned()
    world.agents.good()
    world.steps(4)
    assert world.task().state == "merged"
    world.add()
    world.agents.plan()
    world.steps(2)
    for _ in range(3):
        world.add()
    read: list[int] = []
    read_run = store._read_run

    def count(row: sqlite3.Row) -> store.Run:
        read.append(row["task_id"])
        return read_run(row)

    monkeypatch.setattr(store, "_read_run", count)
    assert after_shares(command("status")[1]).count("\n") == 4
    # Each run once for the shares of the subscription. Then, for the warnings, not
    # the finished task, and nothing for the new ones.
    shares = [1] * 5 + [2] * 2
    assert read == [*shares, 2, 2]


def test_failed_check_with_one_vendor_does_not_merge(world: World) -> None:
    code_roles(world)
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check", "failed", "red")
    world.steps(2)
    assert (world.task().state, world.task().attempt) == ("implement", 1)
    assert_nothing_published(world)


def test_unknown_author_with_an_open_pull(
    world: World,
    command: Callable[..., tuple[int, str]],
    send_back: Callable[..., tuple[int, str]],
) -> None:
    published = protected_pull(world)
    assert send_back()[0] == 0
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(2)
    task = world.task()
    assert task.branch and task.head_sha
    outside = commit(world.root, task.head_sha, "outside")
    git(world.root, "update-ref", f"refs/heads/{task.branch}", outside)
    assert world.store.update(task, head_sha=outside)
    world.steps(1)
    note = world.task().note
    assert world.task().state == "needs_owner" and note is not None
    assert "It is unknown who wrote" in note
    assert "Merge or close PR #1. After a close, `retry 1`" in note
    assert world.github.pushed == {PULL_BRANCH: published}
    assert world.github.merges == []

    world.github.pulls[1]["state"] = "closed"
    assert command("retry", "1")[0] == 0
    assert (world.task().state, world.task().pull) == ("analyze", None)
    world.agents.plan()
    world.agents.good()
    world.steps(6)
    assert (world.task().state, world.task().pull) == ("merged", 2)


def test_an_unchecked_revision_with_an_unknown_author_is_checked_first(
    world: World, send_back: Callable[..., tuple[int, str]]
) -> None:
    published = waiting_pull(world)
    assert send_back()[0] == 0
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(2)
    task = world.task()
    assert task.state == "publish" and task.branch and task.head_sha
    outside = commit(world.root, task.head_sha, "outside")
    git(world.root, "update-ref", f"refs/heads/{task.branch}", outside)
    assert world.store.update(task, head_sha=outside)
    world.steps(1)
    assert world.task().state == "check"
    assert world.store.timeline(task.id)[-1].cause == "not_validated"
    assert world.github.pushed == {PULL_BRANCH: published}


def stopped_revision(world: World, send_back: Callable[..., tuple[int, str]]) -> Task:
    """The reviewer of the revision has the model of an earlier engineer."""
    protected_pull(world)
    assert send_back()[0] == 0
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(2)
    code_roles(world, engineer="claude-c", reviewer="claude-model")
    world.steps(1)
    stopped = world.task()
    assert (stopped.state, stopped.resume, stopped.pull) == ("needs_owner", "review", 1)
    return stopped


def test_same_model_with_an_open_pull_goes_on_from_the_review(
    world: World,
    command: Callable[..., tuple[int, str]],
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped = stopped_revision(world, send_back)
    calls = len(world.agents.calls)

    for args in (("retry", "1", "--from", "review"), ("answer", "1")):
        monkeypatch.setattr("sys.stdin", io.StringIO("Yes."))
        code, text = command(*args)
        assert code == 1 and "Continue from the review with `retry 1`" in text
        assert world.task() == stopped

    save_role(world.roles, "reviewer", "claude", [], model="claude-b")
    assert command("retry", "1")[0] == 0
    task = world.task()
    assert (task.state, task.waits_turn, task.note) == ("review", True, None)
    for field in (
        *("pull", "pull_branch", "pull_head", "manual_merge", "owner_feedback"),
        *("owner_history", "head_sha", "base_sha", "spec", "design"),
    ):
        assert getattr(task, field) == getattr(stopped, field)
    assert task.manual_merge and task.owner_feedback == OWNER_FEEDBACK
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    assert [role for role, _, _ in world.agents.calls[calls:]] == ["reviewer"]
    assert OWNER_SECTION in world.agents.calls[-1][1]
    assert world.task().state == "waits_merge" and list(world.github.pulls) == [1]
    assert world.github.pull(1).head == stopped.head_sha
    assert world.github.merges == []


@pytest.mark.parametrize("pull_state", ["open", "closed"])
def test_retry_with_a_pull_needs_its_state(
    world: World,
    command: Callable[..., tuple[int, str]],
    send_back: Callable[..., tuple[int, str]],
    pull_state: str,
) -> None:
    """A queued review of a closed PR would end as a cancelled task."""
    stopped = stopped_revision(world, send_back)
    save_role(world.roles, "reviewer", "claude", [], model="claude-b")
    world.github.pulls[1]["state"] = pull_state
    world.github.fail = "pull"
    code, text = command("retry", "1")
    assert code == 1 and "cannot confirm that PR #1 is open" in text
    assert "Restore access to the git host and run `retry 1` again." in text
    assert world.task() == stopped

    world.github.fail = ""
    assert command("retry", "1")[0] == 0
    world.loop.refresh()
    task = world.task()
    expected = ("review", 1) if pull_state == "open" else ("analyze", None)
    assert (task.state, task.pull) == expected
    assert task.owner_history == stopped.owner_history != ()


def test_delayed_retry_with_an_open_pull_refuses_a_later_change(
    world: World,
    command: Callable[..., tuple[int, str]],
    send_back: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped = stopped_revision(world, send_back)
    save_role(world.roles, "reviewer", "claude", [], model="claude-b")

    def change() -> None:
        assert world.store.update(stopped, note="A later stop.")

    after_the_first_read(monkeypatch, change)

    code, text = command("retry", "1")

    assert code == 1 and "task 1 changed meanwhile" in text
    task = world.task()
    assert (task.state, task.note) == ("needs_owner", "A later stop.")


@pytest.mark.parametrize("reviewed", [False, True])
def test_pull_that_closes_after_a_retry_keeps_the_task(
    world: World,
    command: Callable[..., tuple[int, str]],
    send_back: Callable[..., tuple[int, str]],
    reviewed: bool,
) -> None:
    """GitHub said that the PR is open, and then the maintainer closed it."""
    stopped = stopped_revision(world, send_back)
    save_role(world.roles, "reviewer", "claude", [], model="claude-b")
    assert command("retry", "1")[0] == 0
    if reviewed:
        world.agents.add("reviewer", summary=APPROVE)
        world.steps(1)
    world.github.pulls[1]["state"] = "closed"
    world.loop.refresh()
    task = world.task()
    assert (task.state, task.resume, task.pull) == ("needs_owner", "analyze", None)
    assert (task.branch, task.head_sha) == (stopped.branch, stopped.head_sha)
    assert task.owner_history == stopped.owner_history != ()
    assert command("retry", "1")[0] == 0
    world.agents.plan()
    world.agents.good()
    world.steps(6)
    assert (world.task().state, world.task().pull) == ("merged", 2)


def test_pull_that_closes_after_a_later_send_back_cancels(
    world: World,
    command: Callable[..., tuple[int, str]],
    send_back: Callable[..., tuple[int, str]],
) -> None:
    """An earlier `retry` does not count for the next revision."""
    stopped_revision(world, send_back)
    save_role(world.roles, "reviewer", "claude", [], model="claude-b")
    assert command("retry", "1")[0] == 0
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    assert world.task().state == "waits_merge"
    assert send_back()[0] == 0
    world.github.pulls[1]["state"] = "closed"
    world.loop.refresh()
    assert (world.task().state, world.task().pull) == ("cancelled", None)


def pushed_without_a_pull(world: World, body: str, same_vendor: bool = True) -> None:
    """Publication stops after the push, and the maintainer opens the PR."""
    if same_vendor:
        code_roles(world)
    world.planned()
    world.agents.good()
    world.steps(3)
    world.github.crash_after = "push"
    with pytest.raises(Crash):
        world.loop.step()
    branch = world.task().branch
    assert branch is not None
    world.github.open_pull(branch, "main", "Mine", body)
    world.restart()


@pytest.mark.parametrize("body", ["", "My note.\r\n\r\n<!-- open"])
@pytest.mark.parametrize("listed", [True, False])
def test_pull_of_the_owner_gets_the_warning_before_the_merge(
    world: World, monkeypatch: pytest.MonkeyPatch, body: str, listed: bool
) -> None:
    pushed_without_a_pull(world, body)
    if not listed:
        monkeypatch.setattr(world.github, "find_pull", lambda branch: None)
    world.github.fail = "edit_pull"
    world.steps(1)
    task = world.task()
    assert (task.state, task.pull, task.attempt) == ("publish", 1, 0)
    assert task.note is not None and "description is not updated yet" in task.note
    assert (world.github.pulls[1]["body"], world.github.merges) == (body, [])

    world.github.fail = ""
    world.clock.time += timedelta(hours=1)
    world.steps(1)
    text = world.github.pulls[1]["body"]
    assert "`claude-model`" in warnings_of(text) and "`claude-b`" in warnings_of(text)
    assert_described(world)
    assert "My note." not in text
    assert (world.task().state, len(world.github.edits)) == ("merged", 1)
    assert len(world.github.pulls) == len(world.github.merges) == 1


def test_pull_of_the_owner_gets_the_warning_without_a_check(world: World) -> None:
    """The check command changed, so the maintainer merges. The PR still warns."""
    pushed_without_a_pull(world, "My note.")
    world.save_config_with(check_command="make other")
    world.steps(1)
    assert (world.task().state, world.github.merges) == ("waits_merge", [])
    body = world.github.pulls[1]["body"]
    assert "`claude-b`" in warnings_of(body) and pull_text.NO_CHECK in body
    assert_described(world)


@pytest.mark.parametrize("same_vendor", [True, False])
def test_copy_of_a_warning_does_not_keep_the_report_away(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    same_vendor: bool,
) -> None:
    pushed_without_a_pull(world, "", same_vendor)
    warnings = evidence.work_warnings(world.store, world.task(), "main")
    assert bool(warnings) == same_vendor
    hidden = "\n\n".join(warnings)
    world.github.pulls[1]["body"] = f"<!--\n{hidden}\n-->\nMy note."
    at_merge: list[str] = []
    merge = world.github.merge

    def read_and_merge(*args: Any, **options: Any) -> Merge:
        at_merge.append(world.github.pulls[1]["body"])
        return merge(*args, **options)

    monkeypatch.setattr(world.github, "merge", read_and_merge)
    world.steps(1)
    assert world.task().state == "merged"
    assert at_merge == [world.github.pulls[1]["body"]]
    assert_described(world)
    assert "My note." not in at_merge[0]
    assert warnings_of(at_merge[0]).strip() == hidden


def test_reviewer_removed_after_an_approval_by_one_vendor(world: World) -> None:
    code_roles(world)
    world.planned()
    world.agents.good()
    world.steps(3)
    world.save_config(reviewer=None)
    world.steps(1)
    assert (world.task().state, world.github.merges) == ("waits_merge", [])
    body = world.github.pulls[1]["body"]
    assert "Looks right." in body and pull_text.NO_REVIEW not in body
    assert "`claude-b`" in warnings_of(body)


def test_old_plan_without_a_model(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    plan_roles(world, "claude-a", "claude-a")
    world.add()
    world.agents.plan()
    world.agents.good()
    world.steps(1)
    forget(world, "analyze", "model")
    world.steps(5)
    section = warnings_of(world.github.pulls[1]["body"])
    assert "The analyst `analyst` (unknown model)" in section
    assert SAME not in section and world.task().state == "merged"


def test_plan_with_words_before_the_answer(world: World) -> None:
    plan_roles(world, "claude-a", "claude-a")
    analyst = f"The task is clear.\n\n{SPEC}"
    architect = "Here is the design: " + DESIGN.replace(', "problems": []', "")
    world.add()
    world.agents.add("analyst", summary=analyst)
    world.agents.add("architect", summary=architect)
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.spec) == ("design", 0, "Zero is valid.")
    world.steps(1)
    task = world.task()
    assert (task.state, task.attempt, task.design) == ("implement", 0, "Change a.py.")
    runs = world.store.task_runs(task.id, "analyze", "design", current_only=True)
    assert [run.artifact.summary for run in runs] == [analyst, architect]
    # The warning reads the stored messages again.
    warnings = evidence.work_warnings(world.store, task, "main")
    assert len(warnings) == 1 and SAME in warnings[0]


def test_old_specification_of_an_unknown_vendor(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.add()
    world.agents.add("analyst", summary=SPEC)
    world.steps(1)
    forget(world, "analyze", "agent")
    world.steps(1)
    task = world.task()
    assert (task.state, task.resume, task.attempt) == ("needs_owner", "design", 0)
    assert task.note is not None and "`retry 1 --from analyze`" in task.note
    assert command("retry", "1", "--from", "analyze")[0] == 0
    world.agents.plan()
    world.agents.good()
    world.steps(6)
    assert world.task().state == "merged"


@pytest.mark.parametrize(
    ("field", "vendor", "stops", "way"),
    [
        ("model", "codex", False, ()),
        ("model", "claude", True, ("--from", "implement")),
        ("agent", "codex", True, ("--from", "implement")),
    ],
)
def test_old_code_without_an_identity(
    world: World,
    command: Callable[..., tuple[int, str]],
    field: str,
    vendor: str,
    stops: bool,
    way: tuple[str, ...],
) -> None:
    save_role(world.roles, "reviewer", vendor, [], model=f"{vendor}-b")
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.steps(2)
    forget(world, "implement", field)
    if stops:
        world.steps(1)
        task = world.task()
        assert (task.state, task.resume, task.attempt) == ("needs_owner", "review", 0)
        assert task.note is not None and "nknown" in task.note
        assert f"`{' '.join(('retry', '1', *way))}`" in task.note
        assert_nothing_published(world)
        assert command("retry", "1", *way)[0] == 0
        world.agents.add("engineer")
        world.agents.add("check")
        world.steps(2)
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(2)
    assert world.task().state == "merged"
