"""The ends of a step that need no agent. Such a step never waits for the
subscription, so the loop asks before it waits. Nothing here saves anything.
"""

from collections.abc import Callable
from pathlib import Path

from commiteam.orchestrator import git
from commiteam.orchestrator.evidence import (
    Member,
    Pair,
    _authors,
    _member,
    _pair_problem,
    plan_authors,
)
from commiteam.orchestrator.spec_folder import (
    blocked_note,
    folder_missing,
    folder_path,
    require_place,
)
from commiteam.orchestrator.step_result import Stop
from commiteam.orchestrator.store import Store, Task, _branch, _head


def moved_text(ref: str, commit: str) -> str:
    return f"The branch {ref} changed outside the platform: expected {commit[:12]}."


def refuse_moved(root: Path, ref: str, commit: str) -> None:
    """Stop if the branch ref is not at this commit any more."""
    if git.tip(root, ref) != commit:
        raise Stop(moved_text(ref, commit))


def refuse_blocked_folder(root: Path, task: Task, start: str, base: str) -> None:
    """Stop before the engineer works if the folder of the task has no place."""
    try:
        require_place(root, start, task)
    except git.NotAFolderError as error:
        in_work = task.branch is not None
        note = blocked_note(task, error.path, base, in_work=in_work)
        raise Stop(note) from error


def ends_without_agent(
    root: Path,
    store: Store,
    task: Task,
    reader: Member,
    base: str,
    read_base: Callable[[], str],
) -> bool:
    """Would the step of the task end without its agent? reader: the role that would
    start. read_base: fetches the base branch.

    True: the ordinary step ends by itself. False: it would start the agent. Stop: the
    task goes to the maintainer. RunError: it cannot be told now.
    """
    if task.state == "design":
        _refuse_pair(task, "plan", plan_authors(store, task), reader)
    elif task.state == "implement":
        _refuse_work(root, task, base, read_base)
    elif task.state == "review":
        if folder_missing(root, task):
            return True  # Back to the check.
        authors = list(map(_member, _authors(store, task)))
        _refuse_pair(task, "code", authors, reader)
        refuse_moved(root, _branch(task), _head(task))
    return False


def _refuse_pair(task: Task, kind: Pair, authors: list[Member], reader: Member) -> None:
    if problem := _pair_problem(task, kind, authors, reader):
        raise Stop(problem)


def _refuse_work(
    root: Path, task: Task, base: str, read_base: Callable[[], str]
) -> None:
    """Why the engineer cannot start on the saved work, or on the base without it."""
    if task.branch is not None:
        refuse_blocked_folder(root, task, _head(task), base)
        refuse_moved(root, task.branch, _head(task))
    elif folder_path(task) is not None:
        refuse_blocked_folder(root, task, read_base(), base)
