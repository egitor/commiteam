"""A base branch that moved: read it, watch it for the PRs that wait, warn the
maintainer and merge it into the work of a task."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from commiteam.orchestrator import git
from commiteam.orchestrator.configuration import RolesError
from commiteam.orchestrator.conflicts import _conflict_text
from commiteam.orchestrator.evidence import passed_check
from commiteam.orchestrator.git_host import GitHost, MissingBranch, Pull
from commiteam.orchestrator.open_pull import OpenPull
from commiteam.orchestrator.reason import BROKEN_RULES
from commiteam.orchestrator.spec_folder import (
    blocked_note,
    with_folder,
    without_folder,
)
from commiteam.orchestrator.step_result import (
    Pause,
    StepEnd,
    Stop,
    say,
    say_cancelled,
)
from commiteam.orchestrator.store import (
    BaseMove,
    PlatformCommit,
    Store,
    Task,
    _base,
    _branch,
    _head,
)
from commiteam.orchestrator.text import _list, _short
from commiteam.runner.changes import changed_paths, check_carried
from commiteam.runner.config import Config
from commiteam.runner.process import RunError
from commiteam.runner.roles import Role

# The maintainer sees this name in the output of the loop, so it stays as it was.
log = logging.getLogger("commiteam.orchestrator.machine")

BASE_WARNING = (
    "Warning: {base} moved. The check used {base} at {old}, "
    "and the branch is now at {new}."
)


@dataclass(frozen=True)
class MergeResult:
    """What git.merge_tree returns, in the order of its values."""

    tree: str
    paths: tuple[str, ...]
    places: tuple[str, ...]
    messages: tuple[str, ...]

    @property
    def conflicts(self) -> tuple[str, ...]:
        return (*self.paths, *self.places)


def unsaved_work_refusal(task: Task, where: str) -> str | None:
    """Why the saved work cannot be merged, or None if it can."""
    if task.base_sha is None or task.head_sha is None:
        return f"{where}. The saved work has no base or head commit."
    return None


def history_refusal(where: str, base: str, rewritten: bool) -> str | None:
    if rewritten:
        return f"{where}. The history of {base} was rewritten."
    return None


def nothing_left_refusal(
    where: str, base: str, merge: MergeResult, base_tree: str | None, pull: int | None
) -> str | None:
    """Why the merged work has nothing to publish, or None if it has.

    base_tree is the tree of the new base. It counts only without conflicts.
    """
    if merge.conflicts or merge.tree != base_tree:
        return None
    reason = f"{where}. {base} already has all the changes of the task."
    if pull is not None:
        reason += f" Merge or close PR #{pull} on GitHub."
    return reason


def rules_refusal(where: str, problems: list[str]) -> str | None:
    if not problems:
        return None
    return (
        f"{where}. With it, the work of the task would break the rules "
        f"{BROKEN_RULES}{_short('; '.join(problems))}"
    )


def step_after_merge(conflicts: tuple[str, ...]) -> Literal["implement", "check"]:
    return "implement" if conflicts else "check"


def merge_message(
    base: str, live: str, task_id: int, conflicts: tuple[str, ...]
) -> str:
    message = f"Merge {base} {live} into the work of task {task_id}"
    if conflicts:
        message += "\n\nConflicts:\n" + "\n".join(conflicts)
    return message


def merge_record(
    task: Task, base: str, live: str, ours: str, commit: str, merge: MergeResult
) -> BaseMove:
    """ours: the commit of the work that was merged with the base."""
    return BaseMove(
        base=base,
        old_base=_base(task),
        new_base=live,
        old_head=ours,
        commit=commit,
        conflicts=merge.conflicts,
        pull=task.pull,
        messages=merge.messages,
    )


def merge_changes(
    task: Task, move: BaseMove, branch: str, where: str, conflict_text: str | None
) -> dict[str, Any]:
    """What to save about a merge. A value that does not apply is left out, so that
    the saved one stays."""
    changes: dict[str, Any] = {
        "state": step_after_merge(move.conflicts),
        "branch": branch,
        "head_sha": move.commit,
        "base_sha": move.new_base,
        "base_moves": (*task.base_moves, move),
    }
    if task.pull is not None:
        changes["pull_branch"] = task.pull_branch or _branch(task)
        # Not move.old_head: a PR never has a commit without the folder of the task.
        changes["pull_head"] = task.pull_head or _head(task)
    if task.state == "waits_merge":
        changes["manual_merge"] = True
    if move.conflicts:
        changes["feedback"] = conflict_text
        # The timeline keeps it, also if nobody resolves the conflict.
        messages = _list(list(move.messages or ()))
        changes["note"] = f"{where}. Git reports:\n{messages}"
    return changes


def merge_report(where: str, conflicts: tuple[str, ...]) -> str:
    action = (
        "sent the conflicts to the engineer"
        if conflicts
        else "carried the work forward"
    )
    return f"{where}. The platform {action}."


class MovedBase:
    """What the platform does about a base branch that moved."""

    def __init__(
        self,
        github: GitHost,
        store: Store,
        root: Path,
        end: StepEnd,
        open_pull: OpenPull,
        config: Callable[[], Config],
        roles: Callable[[], dict[str, Role]],
    ) -> None:
        self.github = github
        self.store = store
        self.root = root
        self.end = end
        self.open_pull = open_pull
        # Both are asked at each use: the maintainer can change them meanwhile.
        self._config = config
        self._load_roles = roles

    @property
    def config(self) -> Config:
        return self._config()

    @property
    def base_ref(self) -> str:
        """The fresh base branch from GitHub, in the repository of the maintainer."""
        return f"commiteam/{self.config.workflow.base}"

    def fetch_base(self) -> str:
        """Fetch the base branch and return its commit. It saves nothing."""
        base = self.config.workflow.base
        return self.github.fetch(self.root, base, f"refs/heads/{self.base_ref}")

    def fresh_base(self, task: Task) -> str | None:
        """Return the commit to start from, or None if the maintainer cancelled it."""
        commit = self.fetch_base()
        if self.store.update(task, base_sha=commit):
            return commit
        say_cancelled(task)
        return None

    def live_base(self, task: Task) -> str:
        try:
            return self.fetch_base()
        except MissingBranch as error:
            raise Stop(
                f"{self.base_move_where(task, None)}. The maintainer must decide."
            ) from error

    def base_move_where(self, task: Task, live: str | None) -> str:
        base = self.config.workflow.base
        old = task.base_sha[:12] if task.base_sha is not None else "an unknown commit"
        where = (
            f"{base} moved from {old} to {live[:12]}"
            if live is not None
            else f"{base} no longer exists on GitHub (last checked base {old})"
        )
        return where if task.pull is None else f"{where}, PR #{task.pull}"

    def entry_warning(self, task: Task) -> str | None:
        try:
            tip = self.fetch_base()
        except RunError as error:
            base = self.config.workflow.base
            say(task, f"cannot read the branch {base}: {error}", logging.WARNING)
            return None
        return self._base_warning(task, tip)

    def watch_base(self, waiting: list[tuple[Task, Pull]]) -> None:
        if not waiting:
            return
        base = self.config.workflow.base
        try:
            tip = self.fetch_base()
        except MissingBranch:
            tip = None
        except RunError as error:
            log.warning("cannot read the branch %s: %s", base, error)
            return
        current = self.store.current()
        free = current is None or current.fresh
        blocked: RolesError | None = None
        for task, pull in waiting:
            warning = None
            if free and task.base_sha is not None and task.base_sha != tip:
                if task.not_before and task.not_before > self.store.now():
                    continue
                # Only one PR is updated, so this is the only error to keep.
                blocked = self._try_update(task, pull, tip)
                free = False
                continue
            if tip is not None and (pull.head, pull.base) == (task.head_sha, base):
                warning = self._base_warning(task, tip)
            if warning != task.base_warning and self.store.update(
                task, base_warning=warning
            ):
                say(task, warning or "cleared the base warning")
        if blocked:
            raise blocked

    def _try_update(self, task: Task, pull: Pull, tip: str | None) -> RolesError | None:
        """Update the PR. Return why the roles cannot be used, so that the later
        PRs still get their warnings before the loop hears of it."""
        try:
            self._update_waiting_pull(task, pull, tip)
        except RolesError as error:
            return error
        return None

    def carry_forward(self, task: Task, live: str) -> None:
        where = self.base_move_where(task, live)
        if reason := unsaved_work_refusal(task, where):
            raise Stop(reason)
        self._verify_saved_commits(task, where)
        try:
            rewritten = git.rewritten(self.root, _base(task), live)
            if reason := history_refusal(where, self.config.workflow.base, rewritten):
                raise Stop(reason)
            if task.pull is not None and not self._correct_pull(task, live):
                return
            # git could take a file of the folder for the new name of another file,
            # or move it. So the folder is not a part of the merge.
            ours, platform = self._without_folder_commit(task)
            merge = self._merged(ours, live)
            tree = without_folder(self.root, merge.tree, task)
            merge = replace(merge, tree=tree)
            self._verify_merge(task, live, where, merge)
            self._save_merge(task, live, where, ours, platform, merge)
        except RunError as error:
            raise Pause(
                f"{where}. Could not carry the work forward: {error}", None
            ) from error

    def _base_warning(self, task: Task, tip: str) -> str | None:
        old = task.base_sha
        if (
            old is None
            or tip == old
            or passed_check(self.store, task, self.config.workflow.check_command)
            is None
        ):
            return None
        return BASE_WARNING.format(
            base=self.config.workflow.base, old=old[:12], new=tip[:12]
        )

    def _update_waiting_pull(self, task: Task, pull: Pull, tip: str | None) -> None:
        self._load_roles()
        where = self.base_move_where(task, tip)
        if not self.store.start(task):
            say_cancelled(task)
            return
        self.end.visit = task.id
        try:
            if tip is None:
                raise Stop(f"{where}. The maintainer must decide.")
            if not (task.branch and task.head_sha):
                raise Stop(f"{where}. The saved work is missing.")
            try:
                self.open_pull.verify_revision_pull(
                    task, pull, task.pull_head or task.head_sha
                )
            except Stop as error:
                raise Stop(f"{where}. {error}") from error
            self.carry_forward(task, tip)
        except Stop as error:
            self.end.move(
                task, cause="base_moved", state="needs_owner", note=str(error)
            )
        except Pause as pause:
            self.end.pause(task, str(pause), pause.resets_at, pause.run, pause.cause)
        finally:
            self.end.visit = None

    def _verify_saved_commits(self, task: Task, where: str) -> None:
        try:
            for commit in (_base(task), _head(task)):
                if git.object_type(self.root, commit) != "commit":
                    raise RunError(f"{commit[:12]} is not a commit")
        except RunError as error:
            raise Stop(f"{where}. A saved commit is missing: {error}") from error

    def _correct_pull(self, task: Task, live: str) -> bool:
        """Correct the warning of the open PR for the new base. Return False if the
        step must end here.

        The PR keeps its commit until the new one passes, which can take long. Its
        warning must be right for the new base until then.
        """
        assert task.pull is not None
        published = task.pull_head or _head(task)
        pull = self.github.pull(task.pull)
        if pull.state != "open":
            self.open_pull.closed(task, pull)
            return False
        self.open_pull.verify_revision_pull(task, pull, published)
        protected = self.open_pull.protected(task, live, published)
        return self.open_pull.update_warning(task, pull, protected)

    def _merged(self, ours: str, theirs: str) -> MergeResult:
        """The result of git.merge_tree. A name that is not UTF-8 stops the task."""
        try:
            return MergeResult(*git.merge_tree(self.root, ours, theirs))
        except git.NameNotUtf8Error as error:
            raise Stop(
                f"The merge with {self.config.workflow.base} has a conflict in a file "
                "and the name is not UTF-8. The task cannot change such a file."
            ) from error

    def _verify_merge(
        self, task: Task, live: str, where: str, merge: MergeResult
    ) -> None:
        base = self.config.workflow.base
        base_tree = without_folder(self.root, git.tree(self.root, live), task)
        if reason := nothing_left_refusal(where, base, merge, base_tree, task.pull):
            raise Stop(reason)
        problems = self._carry_problems(task, base_tree, merge.tree, merge.paths)
        if reason := rules_refusal(where, problems):
            raise Stop(reason)

    def _without_folder_commit(
        self, task: Task
    ) -> tuple[str, tuple[PlatformCommit, ...]]:
        """The work of the task without its folder, and the record of the commit
        that this needs. Work without the folder stays as it is."""
        head = _head(task)
        tree = git.tree(self.root, head)
        bare = without_folder(self.root, tree, task)
        if bare == tree:
            return head, ()
        message = f"Take out the folder of task {task.id} for a merge"
        commit = git.commit_tree(self.root, bare, (head,), message, self.config.author)
        return commit, (PlatformCommit(commit=commit, parent=head),)

    def _save_merge(
        self,
        task: Task,
        live: str,
        where: str,
        ours: str,
        platform: tuple[PlatformCommit, ...],
        merge: MergeResult,
    ) -> None:
        base = self.config.workflow.base
        try:
            tree = with_folder(self.root, merge.tree, task)
        except git.NotAFolderError as error:
            note = blocked_note(task, error.path, base, in_work=False)
            raise Stop(f"{where}. {note}") from error
        message = merge_message(base, live, task.id, merge.conflicts)
        commit = git.commit_tree(
            self.root, tree, (ours, live), message, self.config.author
        )
        branch = f"agent/sync-{commit}"
        git.set_branch(self.root, branch, commit)
        move = merge_record(task, base, live, ours, commit, merge)
        text = (
            _conflict_text(self.root, move, task.feedback) if merge.conflicts else None
        )
        changes = merge_changes(task, move, branch, where, text)
        changes["platform_commits"] = (*task.platform_commits, *platform)
        if self.end.move(task, cause="base_moved", **changes):
            say(task, merge_report(where, merge.conflicts))

    def _carry_problems(
        self, task: Task, base_tree: str, tree: str, conflicts: tuple[str, ...]
    ) -> list[str]:
        """Why the merged work may not go on.

        A path that the task already changed was open then. If the maintainer protected
        it later, the PR waits for the maintainer.
        """
        return check_carried(
            self.root,
            base_tree,
            tree,
            conflicts,
            self._load_roles()[self.config.workflow.author],
            self.config.zones,
            task.allow_protected,
            known=set(changed_paths(self.root, _base(task), _head(task))),
        )
