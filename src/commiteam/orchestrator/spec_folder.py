"""The folder in the project with the specification and the design of a task.

The platform writes it into the branch of the task, not the agents. So the commit that
is merged has exactly the texts of the platform.
"""

import re
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from typing import Any

from commiteam.orchestrator import git, git_tree
from commiteam.orchestrator.step_result import StepEnd, Stop, say_cancelled
from commiteam.orchestrator.store import PlatformCommit, Store, Task, _branch, _head
from commiteam.runner.config import Author

SLUG_LENGTH = 50
# ruff formats the Python blocks in Markdown. This line stops it up to the end of the
# file, and GitHub does not show it.
FIRST_LINES = "<!-- fmt: off -->\n\n"


def folder_files(task: Task) -> dict[str, bytes]:
    """The files of the folder by name. A task without a text has none."""
    texts = {"spec.md": task.spec, "design.md": task.design}
    return {
        name: f"{FIRST_LINES}{text}".encode() for name, text in texts.items() if text
    }


def folder_path(task: Task) -> str | None:
    """Where the folder of the task is, or None if the task has none.

    Only values that never change are in the name, and the id keeps two tasks apart.
    """
    if not folder_files(task):
        return None
    words = re.sub(r"[^a-z0-9]+", "-", task.title.lower()).strip("-")
    slug = words[:SLUG_LENGTH].strip("-")
    name = f"{task.id}-{slug}" if slug else str(task.id)
    return f"docs/spec/{task.created_at.astimezone(UTC):%Y-%m-%d-%H%M}-{name}"


def blocked_note(task: Task, blocked: str, base: str, *, in_work: bool) -> str:
    """What the maintainer reads if the folder has no place. in_work: the saved work
    of the task can have the thing that is in the way, so a fix of base alone may not
    help."""
    reason = (
        f"`{blocked}` is not a folder, so the platform cannot write the "
        "specification and the design there."
    )
    if task.pull is None:
        if in_work:
            return (
                f"{reason} Fix it in {base} and run "
                f"`retry {task.id} --from implement`, which starts a new branch."
            )
        return f"{reason} Fix it in {base} and run `retry {task.id}`."
    pull = f"PR #{task.pull} on GitHub."
    if in_work:
        return f"{reason} Merge or close {pull}"
    return (
        f"{reason} Fix it in {base} and use `send-back {task.id}`, or merge or close "
        f"{pull}"
    )


def with_folder(root: Path, tree: str, task: Task) -> str:
    """The tree with exactly the folder of the task."""
    path = folder_path(task)
    if path is None:
        return tree
    return git.put_folder(root, tree, path, folder_files(task))


def without_folder(root: Path, tree: str, task: Task) -> str:
    """The tree without the folder of the task: what the work itself has."""
    path = folder_path(task)
    return tree if path is None else git.put_folder(root, tree, path, {})


def require_place(root: Path, commit: str, task: Task) -> None:
    """Raise git.NotAFolderError if the folder of the task has no place."""
    path = folder_path(task)
    if path is not None:
        git_tree.folder_id(git.read_place(root, commit, path), folder_files(task))


def work_id(root: Path, commit: str, task: Task) -> str:
    """The id of without_folder() for the tree of the commit. It writes nothing."""
    path = folder_path(task)
    if path is None:
        return git.tree(root, commit)
    return git_tree.folder_id(git.read_place(root, commit, path), {})


def is_written(root: Path, commit: str, task: Task) -> bool:
    """Does the commit have exactly the folder of the task?"""
    path = folder_path(task)
    if path is None:
        return True
    place = git.read_place(root, commit, path)
    try:
        return git_tree.folder_id(place, folder_files(task)) == place.tree
    except git.NotAFolderError:
        return False


def _path_to_add(task: Task) -> str | None:
    """Where the saved commit must have the folder before it goes on. Nowhere if this
    commit is on the PR already: it stays as it is while nothing new is pushed."""
    if task.pull is not None and task.pull_head in (None, task.head_sha):
        return None
    return folder_path(task)


def folder_missing(root: Path, task: Task) -> bool:
    """Must the folder be added to the saved commit?"""
    return _path_to_add(task) is not None and not is_written(root, _head(task), task)


def returned_to_check(root: Path, end: StepEnd, task: Task) -> bool:
    """Send a saved commit without the folder back to the check, which adds it. Only
    an older version of the platform saved such a commit after the check."""
    if not folder_missing(root, task):
        return False
    end.move(task, cause="not_validated", state="check")
    return True


@dataclass(frozen=True)
class Content:
    """What a commit has, as ids of trees."""

    tree: str  # The full tree.
    work: str  # The tree without the folder of the task.
    blocked: str | None = None  # The file, link or submodule in the way of the folder.


def result_finding(
    folder: str | None,
    output: Content,
    base: Content | None = None,
    start: Content | None = None,
) -> str | None:
    """Why the result of a run of the engineer does not count, or None if it does.

    output: its last commit. start: the commit that the run started from. A fact that
    is not read yet is None, so the answer None is final only with the facts of all
    rules. Without a folder, no rule needs start.
    """
    if output.blocked is not None:
        return (
            f"`{output.blocked}` is not a folder in the result, so the platform "
            "cannot write the specification and the design there.\n"
        )
    # A later attempt can take back all the work of the earlier ones.
    if base is not None and output.work == base.work:
        outside = f" outside {folder}, which the platform writes" if folder else ""
        return f"The branch has no change against the base commit{outside}.\n"
    # A run that changes nothing at all has failed before it comes here.
    if (
        folder
        and start is not None
        and output.tree != start.tree
        and output.work == start.work
    ):
        return f"The run changed nothing outside {folder}, which the platform writes.\n"
    return None


def _read_content(root: Path, commit: str, task: Task) -> Content:
    path = folder_path(task)
    if path is None:
        tree = git.tree(root, commit)
        return Content(tree=tree, work=tree)
    place = git.read_place(root, commit, path)
    blocked = None
    try:
        git_tree.folder_id(place, folder_files(task))  # Has it a place?
    except git.NotAFolderError as error:
        blocked = error.path
    return Content(place.tree, git_tree.folder_id(place, {}), blocked)


def read_result_finding(
    root: Path, task: Task, output: str, start: str, base: str
) -> str | None:
    """result_finding() with the facts from git. It reads only as far as the answer
    needs, so a fact that does not matter cannot fail the step."""
    folder = folder_path(task)
    made = _read_content(root, output, task)
    if refusal := result_finding(folder, made):
        return refusal
    before = _read_content(root, base, task)
    if refusal := result_finding(folder, made, before):
        return refusal
    if folder is None:  # No rule needs start then.
        return None
    return result_finding(folder, made, before, _read_content(root, start, task))


def add_folder(
    root: Path, store: Store, task: Task, author: Author, base: str
) -> Task | None:
    """Make sure that the saved commit and the branch of the task have the folder.
    Return the task with that commit, or None if the maintainer cancelled the task."""
    if path := _path_to_add(task):
        place = git.read_place(root, _head(task), path)
        try:
            tree = git.write_folder(root, place, folder_files(task))
        except git.NotAFolderError as error:
            note = blocked_note(task, error.path, base, in_work=True)
            raise Stop(note) from error
        if tree != place.tree:
            saved = _save_folder_commit(root, store, task, tree, author)
            if saved is None:
                return None
            task = saved
    _move_branch(root, task)
    return task


def _save_folder_commit(
    root: Path, store: Store, task: Task, tree: str, author: Author
) -> Task | None:
    """Commit the tree on the saved commit and save it in the task. Return None if the
    maintainer cancelled the task."""
    head = _head(task)
    message = f"Add the specification and the design of task {task.id}"
    commit = git.commit_tree(root, tree, (head,), message, author)
    made = PlatformCommit(commit=commit, parent=head)
    changes: dict[str, Any] = {
        "head_sha": commit,
        "platform_commits": (*task.platform_commits, made),
    }
    if not store.update(task, **changes):
        say_cancelled(task)
        return None
    return task.model_copy(update=changes)


def _move_branch(root: Path, task: Task) -> None:
    """Move the branch to a saved commit of the platform. Also after a crash between
    the save and this move."""
    head, branch = _head(task), _branch(task)
    for made in task.platform_commits:
        if made.commit == head and git.tip(root, branch) == made.parent:
            git.set_branch(root, branch, head, made.parent)
