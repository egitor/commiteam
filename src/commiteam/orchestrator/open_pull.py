"""What more than one duty does with a pull request that is already open: read it,
check it, correct its warning and save its end."""

import logging
from collections.abc import Callable
from pathlib import Path

from commiteam.orchestrator import git
from commiteam.orchestrator.evidence import _check_result, _vendor_note, task_runs
from commiteam.orchestrator.git_host import GitHost, Pull
from commiteam.orchestrator.pull_text import _corrected, _notice, _warning
from commiteam.orchestrator.reason import MERGE_WAITED
from commiteam.orchestrator.spec_folder import folder_files, folder_path, is_written
from commiteam.orchestrator.step_result import (
    Pause,
    StepEnd,
    Stop,
    say,
    say_cancelled,
)
from commiteam.orchestrator.store import ACTIVE, Store, Task, _branch, _head
from commiteam.orchestrator.text import _lf
from commiteam.runner.changes import changed_paths
from commiteam.runner.config import Config
from commiteam.runner.process import RunError

CHECK_RESULTS = {
    "passed": "Its check passed.",
    "failed": "Its check failed.",
    None: "It has no check result.",
}


class OpenPull:
    """What more than one duty does with a PR that is already open."""

    def __init__(
        self,
        github: GitHost,
        store: Store,
        root: Path,
        end: StepEnd,
        config: Callable[[], Config],
    ) -> None:
        self.github = github
        self.store = store
        self.root = root
        self.end = end
        # Asked at each use: the maintainer can change the configuration meanwhile.
        self._config = config

    @property
    def config(self) -> Config:
        return self._config()

    def settle(self, task: Task) -> Pull | None:
        """Return the open PR, or save its end if it has ended."""
        assert task.pull is not None
        try:
            pull = self.read(task)
        except RunError as error:
            text = f"cannot read the state of PR #{task.pull}: {error}"
            say(task, text, logging.WARNING)
            return None
        if pull.state == "open":
            return pull
        self.closed(task, pull)
        return None

    def read(self, task: Task) -> Pull:
        """Read the PR with the saved number of the task."""
        assert task.pull is not None
        return self._own(task, self.github.pull(task.pull))

    def _own(self, task: Task, pull: Pull) -> Pull:
        """Raise RunError if this is not the PR of the task. Then it must not decide
        about the task and gets no edit."""
        if reason := identity_refusal(task, pull):
            raise RunError(reason)
        return pull

    def publish_pull(self, task: Task, before_push: str | None = None) -> Pull:
        assert task.pull is not None
        try:
            if before_push is not None:
                pull = self.github.pull_after_push(task.pull, before_push)
            else:
                pull = self.github.pull(task.pull)
        except RunError as error:
            if task.pull_head == task.head_sha and task.pull_head is not None:
                raise _pending_description(task, str(error)) from error
            raise
        # Outside of the try: the pause there says that the commit is on the PR, and a
        # PR of something else does not have it.
        return self._own(task, pull)

    def opened_pull(self, task: Task) -> Pull:
        """The PR that was just created. It should have the head of the task."""
        assert task.pull is not None
        return self._own(task, self.github.pull_after_open(task.pull, _head(task)))

    def verify_revision_pull(self, task: Task, pull: Pull, expected: str) -> None:
        self.pause_if_behind(task, pull, expected)
        if reason := pull_refusal(task, pull, self.config.workflow.base, expected):
            raise Stop(reason)

    def pause_if_behind(self, task: Task, pull: Pull, expected: str | None) -> None:
        """Raise Pause if the PR only lags behind its branch. A host can show an old
        commit long after a push. Nobody else changed the branch if it still has the
        commit that the platform put there."""
        if not can_lag(pull, self.config.workflow.base, expected):
            return
        assert expected is not None
        try:
            tip = self.github.branch_tip(self.root, _pull_branch(task))
        except RunError as error:
            # Without the branch, nobody can say if somebody changed it.
            raise _unread_branch(task, expected, str(error)) from error
        if pause := lag_pause(task, expected, tip):
            raise pause

    def protected(self, task: Task, tip: str, *heads: str) -> list[str]:
        """The files that only the maintainer may merge, guards first, if one of these
        commits is merged into the commit tip of the base branch.

        A merge and the page of the PR compare with the last common commit, not with
        the start of the task: a part of the task can already be in the base. There can
        be several such commits, and then the files of all of them count.

        The configuration could change since the run, so a path in no zone counts too:
        only an open file may reach the base without the maintainer. The one exception
        are the files that the platform itself wrote into the folder of the task.
        """
        zones = self.config.zones
        paths: set[str] = set()
        for head in heads:
            changed = {
                path
                for common in git.merge_bases(self.root, tip, head)
                for path in changed_paths(self.root, common, head)
            }
            paths |= changed - self._platform_paths(task, head)
        found = [path for path in paths if zones.zone(path) != "open"]
        return sorted(found, key=lambda path: (not zones.is_guard(path), path))

    def _platform_paths(self, task: Task, head: str) -> set[str]:
        """The files of the folder of the task, if this commit has exactly them."""
        folder = folder_path(task)
        if folder is None or not is_written(self.root, head, task):
            return set()
        return {f"{folder}/{name}" for name in folder_files(task)}

    def update_warning(self, task: Task, pull: Pull, protected: list[str]) -> bool:
        """Correct the warning of an open PR, and leave out a report of another commit.
        Return False if the publish step must end here."""
        assert task.pull is not None
        warnings, notice = _warning(protected, self.config.zones), _notice(task.id)
        # The commit of the PR: before a push, it is not the head of the task.
        body = _corrected(pull.body, warnings, notice, pull.head, task.issue)
        if body == _lf(pull.body):
            return True
        if self.end.cancelled(task):
            return False
        answer = self.github.edit_pull(task.pull, body)
        if answer.state != "open":
            self.closed(task, answer)
            return False
        # The maintainer can change the target or the commit during the request.
        self.verify_revision_pull(task, answer, pull.head)
        if _lf(answer.body) != body:
            raise RunError(
                f"the git host did not confirm the description of PR #{task.pull}"
            )
        say(task, f"corrected the description of PR #{task.pull}")
        return True

    def keep_pull(self, task: Task, pull: int) -> None:
        """The maintainer cancelled the task, but its PR exists. The loop follows it."""
        say_cancelled(task)
        self.store.update(self.store.get(task.id), pull=pull)
        say(task, f"PR #{pull} is already open")

    def closed(self, task: Task, pull: Pull) -> None:
        """Save the end of a pull request that was merged or closed."""
        base = self.config.workflow.base
        old = task.note if task.state == "needs_owner" else None
        if pull.state == "merged":
            vendor = _vendor_note(self.store, task, pull.head)
            # The digest cuts a long note, so this comes first.
            notes = [*([vendor] if vendor else []), *self._merge_notes(task, pull)]
            if pull.base != base:
                notes.append(f"The PR was merged into {pull.base}, not into {base}.")
            if task.state == "cancelled":
                notes.append("The task was cancelled, but the PR was merged.")
            if old:
                notes.append(f"{MERGE_WAITED}{old}")
            self.end.move(
                task,
                cause="merged",
                state="merged",
                note=" ".join(notes) or None,
                merged_into=pull.base if pull.base != base else None,
            )
            return
        note = f"PR #{task.pull} was closed without a merge."
        if task.state in ("waits_merge", "cancelled") or (
            task.state in ACTIVE
            and (task.owner_feedback is not None or task.manual_merge)
            and not self._retried(task)
        ):
            self.end.move(
                task, cause="pull_closed", state="cancelled", pull=None, note=note
            )
        else:
            note = f"{note} {old}" if old else note
            self.end.move(
                task,
                cause="pull_closed",
                state="needs_owner",
                pull=None,
                note=note,
                resume="analyze",
                spec=None,
                feedback=None,
            )

    def _retried(self, task: Task) -> bool:
        """The maintainer continued this revision with `retry`. If its PR closes,
        the task goes to the maintainer, as if the close had been seen before it."""
        for event in reversed(self.store.timeline(task.id)):
            if event.cause == "retry":
                return True
            if event.cause == "send_back" or event.step == "waits_merge":
                break
        return False

    def _merge_notes(self, task: Task, pull: Pull) -> list[str]:
        if pull.head == task.head_sha:
            return []
        checks = task_runs(self.store, task, "check")
        result = CHECK_RESULTS[_check_result(checks, pull.head)]
        notes = [f"Merged commit {pull.head[:12]}. {result}"]
        later = task.head_sha
        if later is None:
            return notes
        result = CHECK_RESULTS[_check_result(checks, later)]
        if pull.head == task.pull_head:
            source = "of the revision" if task.owner_feedback else "of the platform"
            notes.append(
                f"The merge left out the later commit {later[:12]} {source}. "
                f"It is not in {pull.base}. {result}"
            )
        else:
            notes.append(f"The last commit of the platform was {later[:12]}. {result}")
        return notes


def _pull_branch(task: Task) -> str:
    """The branch of the PR of this task."""
    return task.pull_branch or _branch(task)


def identity_refusal(task: Task, pull: Pull) -> str | None:
    """Why the PR with the saved number is not the PR of this task, or None. The number
    alone does not prove it: config.yaml can name another server or project now."""
    if pull.branch is None or pull.branch == _pull_branch(task):
        return None
    return (
        f"PR #{task.pull} does not come from the branch {_pull_branch(task)} of this "
        f"project, so it is not the PR of task {task.id}. Restore the git host in "
        f"config.yaml, or use `cancel {task.id}`."
    )


def can_lag(pull: Pull, base: str, expected: str | None) -> bool:
    """Can the PR only lag behind its branch? Not with another target."""
    return expected is not None and pull.base == base and pull.head != expected


def lag_pause(task: Task, expected: str, tip: str | None) -> Pause | None:
    """The pause for a PR that does not show the commit expected, if its branch has it.
    tip: the last commit of the branch. None: somebody else changed the branch."""
    if tip != expected:
        return None
    return Pause(
        f"PR #{task.pull}: the git host still shows the previous head. "
        f"Its branch has commit {expected[:12]}.",
        None,
    )


def _unread_branch(task: Task, expected: str, reason: str) -> Pause:
    return Pause(
        f"PR #{task.pull} shows another commit than {expected[:12]}, and its branch "
        f"cannot be read: {reason}",
        None,
    )


def pull_refusal(task: Task, pull: Pull, base: str, expected: str) -> str | None:
    """Why the open PR cannot take a revision of this task, or None if it can."""
    if pull.base != base:
        return (
            f"PR #{task.pull} targets {pull.base}, expected {base}. "
            f"Change the base back to {base} and run "
            f"`send-back {task.id}` again, or merge or close the PR. See `status`."
        )
    if pull.head != expected:
        return (
            f"PR #{task.pull} has commit {pull.head[:12]}, "
            f"expected {expected[:12]}. Somebody else changed its branch. "
            f"Merge or close the PR, or restore its branch to "
            f"{expected[:12]} and run `send-back {task.id}` again. See `status`."
        )
    return None


def _pending_description(task: Task, reason: str) -> Pause:
    return Pause(
        f"Commit {_head(task)[:12]} is on PR #{task.pull}, "
        f"but its description is not updated yet: {reason}",
        None,
    )
