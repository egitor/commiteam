"""The step from the push to the merge. It decides what reaches the base branch."""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from commiteam.orchestrator import git
from commiteam.orchestrator.base_move import MovedBase, history_refusal
from commiteam.orchestrator.co_authors import co_author_lines, split_co_authors
from commiteam.orchestrator.conflicts import _conflict_report
from commiteam.orchestrator.evidence import (
    _approval,
    _authors,
    _vendor_note,
    from_before_a_move,
    last_commit_run,
    passed_check,
    work_warnings,
)
from commiteam.orchestrator.git_host import GitHost, Pull
from commiteam.orchestrator.open_pull import (
    OpenPull,
    _pending_description,
    pull_refusal,
)
from commiteam.orchestrator.pull_text import (
    _protected_note,
    _warning,
    full_description,
)
from commiteam.orchestrator.spec_folder import returned_to_check, work_id
from commiteam.orchestrator.step_result import (
    Pause,
    StepEnd,
    Stop,
    say,
    say_cancelled,
)
from commiteam.orchestrator.store import (
    Store,
    Task,
    _base,
    _branch,
    _head,
)
from commiteam.orchestrator.text import _lf
from commiteam.runner.artifact import Artifact
from commiteam.runner.config import Config, MergeRule
from commiteam.runner.process import RunError

# GitHub refuses a longer title (256).
TITLE_LENGTH = 200

# GitHub reads this in a commit title as an order to close an issue. The word has
# only English letters: without the ASCII flag, the long s (U+017F) would count as "s".
_CLOSING_FORM = re.compile(
    r"(?ai:(close[sd]?|fix(?:es|ed)?|resolve[sd]?)(:?) )"
    r"((?:[A-Za-z0-9-]+/[A-Za-z0-9._-]+)?#[0-9]+)"
)

# The commit of an open PR: the new one of the task, the one that the platform put
# there before, or a commit of somebody else.
OnPull = Literal["new", "earlier", "other"]


@dataclass(frozen=True)
class Proof:
    """What is proven about the head, and if a reviewer is configured."""

    checked: bool
    approved: bool
    reviewer: bool

    @property
    def complete(self) -> bool:
        return self.checked and (self.approved or not self.reviewer)


def takes_update(task: Task) -> bool:
    """Is the open PR of this task updated with a revision?"""
    return task.owner_feedback is not None or task.pull_head is not None


def missing_step(task: Task, proof: Proof) -> Literal["check", "review"] | None:
    """Which step must the task go back to before its commit gets on a PR, if any?
    An open PR that takes no update goes back to none: without a proof, it waits for
    the maintainer."""
    if proof.complete or (task.pull is not None and not takes_update(task)):
        return None
    return "review" if proof.checked else "check"


def step_after_check(
    commit: str, approval: Artifact | None, reviewer: bool
) -> Literal["review", "publish"]:
    """Which step follows a passed check of this commit? Only an approval from before
    a move of the base replaces the review. After a check that runs again on the
    reviewed commit itself, the review runs again."""
    if not reviewer:
        return "publish"
    if approval and from_before_a_move(approval, commit):
        return "publish"
    return "review"


def carries_forward(proof: Proof, moved: bool) -> bool:
    """Does the publish step merge the moved base into the work first?"""
    return moved and proof.complete


def pull_problem(
    pull: Pull, base: str, commit: str
) -> Literal["ended", "other_base", "other_head"] | None:
    """Why the PR cannot take the description of this commit, or None if it can."""
    if pull.state != "open":
        return "ended"
    if pull.base != base:
        return "other_base"
    if pull.head != commit:
        return "other_head"
    return None


def describes(pull: Pull, body: str) -> bool:
    """Does the PR already have this description?"""
    return _lf(pull.body) == body


def confirms(before: Pull, answer: Pull, body: str) -> bool:
    """Can the answer to an edit of the description be used? Not if the PR is as it
    was, but without the new text. A PR that ended or changed is for the caller."""
    if answer.state != "open":
        return True
    if (answer.head, answer.base) != (before.head, before.base):
        return True
    return describes(answer, body)


def pull_title(title: str) -> str:
    """The title of the PR: the title of the task, cut, and without closing forms."""
    # Cut first: the rule is about the text that the host gets.
    return _without_closing_forms(title[:TITLE_LENGTH])


def merged_title(title: str, pull: int) -> str:
    """The title of the merged commit. title: the title of the task."""
    return f"{pull_title(title)} (#{pull})"


def _without_closing_forms(title: str) -> str:
    """The title with the number of each closing form in brackets."""
    # Again until nothing changes: in "fix #1fix #2" the second word is a form only
    # after the first change puts a bracket before it.
    while (new := _CLOSING_FORM.sub(_bracketed, title)) != title:
        title = new
    return title


def _bracketed(found: re.Match[str]) -> str:
    """The new text for a match of _CLOSING_FORM. After a letter, a digit or an
    underscore the word is a part of a longer word, and the text stays."""
    before = found.string[: found.start()][-1:]
    # Not \w: it also has numbers such as "½", which are no letters and no digits.
    if before.isalpha() or before.isdecimal() or before == "_":
        return found[0]
    return f"{found[1]}{found[2]} ({found[3]})"


def merged_text(message: str, title: str, co_authors: list[str]) -> str:
    """The text of the merged commit: the message of a commit without its title line,
    and at its end one block of co-author lines. The block has the lines of the
    message that stay, and then co_authors. A message without other text than the
    title line and co-author lines keeps the title line. title is the title of the
    merged commit, for a message without any text."""
    # splitlines() would also break lines where git does not.
    lines = message.split("\n")
    written = [number for number, line in enumerate(lines) if line.strip()]
    text, kept = title, list[str]()
    if written:
        body, kept = split_co_authors(lines[written[0] + 1 :])
        first = next((n for n, line in enumerate(body) if line.strip()), len(body))
        text = "\n".join(body[first:]) or lines[written[0]].strip()
    block = "\n".join([*kept, *co_authors])
    return f"{text}\n\n{block}" if block else text


def has_kept_merge(task: Task) -> bool:
    """Is the work of the task a merge result that was kept?"""
    kept = task.base_moves[-1].resolution if task.base_moves else None
    return kept is not None and kept.reasons is not None


def nothing_to_publish(task: Task, base: str) -> str:
    """What the maintainer reads if the work has no change against the base."""
    note = (
        f"The work has no change against {base} at {_base(task)[:12]}, so there is "
        f"nothing to publish. The branch {_branch(task)} and the decisions about it "
        "are kept. "
    )
    if task.pull is None:
        return note + f"Use `cancel {task.id}` or `retry {task.id} --from implement`."
    published = f" with commit {task.pull_head[:12]}" if task.pull_head else ""
    return note + (
        f"PR #{task.pull} stays as it is{published}. Merge or close it, "
        f"or use `send-back {task.id}`."
    )


def commit_on_pull(head: str, new: str, earlier: str) -> OnPull:
    """Which commit is on the PR?"""
    if head == new:
        return "new"
    return "earlier" if head == earlier else "other"


def expected_commit(head: str, new: str, earlier: str) -> str:
    """Which commit must the PR have, so that it can take the update?"""
    return new if commit_on_pull(head, new, earlier) == "new" else earlier


def update_refusal(task: Task, pull: Pull, base: str) -> str | None:
    """Why the open PR cannot take the revision of this task, or None if it can."""
    if task.pull_branch is None or task.pull_head is None:
        return (
            f"PR #{task.pull} has no saved branch or starting commit. "
            "Merge or close the PR, then see `status`."
        )
    expected = expected_commit(pull.head, _head(task), task.pull_head)
    return pull_refusal(task, pull, base, expected)


def has_unsaved_commit(task: Task, pull: Pull) -> bool:
    """Is the new commit on the PR already, but not saved as its commit?"""
    return pull.head == task.head_sha and task.pull_head != task.head_sha


def update_action(
    on_pull: OnPull, unchanged: bool
) -> Literal["push", "describe", "nothing"]:
    """What does the update do with a PR that may take it? Nothing, if the work is
    the same as the base, also if the PR has the new commit."""
    if unchanged:
        return "nothing"
    return "describe" if on_pull == "new" else "push"


def still_shows_earlier(pull: Pull, base: str, new: str, earlier: str) -> bool:
    """Does the host still show the commit from before the push? Only with the right
    target: else the PR was changed."""
    return pull.base == base and commit_on_pull(pull.head, new, earlier) == "earlier"


def merge_or_wait(
    task: Task, proof: Proof, protected: list[str], rule: MergeRule
) -> Literal["merge", "wait"]:
    """Is the PR merged without the maintainer? rule: what the project says.

    Decided before, and needed for a merge too: the base has not moved
    (carries_forward) and its history is not rewritten (history_refusal), the PR is
    open with the right target and commit (pull_problem, pull_refusal), and the work
    has a change against the base (nothing_to_publish). For an update of an open PR,
    update_refusal and update_action answer some of this. The merge looks at the
    protected files once more.
    """
    if (
        rule == "auto"
        and proof.checked
        and proof.approved
        # Without a reviewer the maintainer merges, also if an earlier one approved.
        and proof.reviewer
        and not task.manual_merge
        and task.owner_feedback is None
        and not protected
    ):
        return "merge"
    return "wait"


def waiting_note(proof: Proof, protected: list[str]) -> str | None:
    """What the maintainer reads about a PR that waits for the merge."""
    notes = []
    if protected:
        notes.append(_protected_note(protected))
    if proof.reviewer and not proof.complete:
        notes.append(
            "This commit has no check or review. The PR waits for the maintainer."
        )
    return " ".join(notes) or None


class Publisher:
    """The publish step: push the commit, open or update the PR, and merge it or
    leave the merge to the maintainer."""

    def __init__(
        self,
        github: GitHost,
        store: Store,
        root: Path,
        end: StepEnd,
        open_pull: OpenPull,
        moved_base: MovedBase,
        config: Callable[[], Config],
    ) -> None:
        self.github = github
        self.store = store
        self.root = root
        self.end = end
        self.open_pull = open_pull
        self.moved_base = moved_base
        # Asked at each use: the maintainer can change the configuration meanwhile.
        self._config = config

    @property
    def config(self) -> Config:
        return self._config()

    def publish(self, task: Task) -> None:
        """Every call here can be the last one before a crash, so the order matters.

        Only the commit that passed the check is published, with the approval that
        counts for it (commit_approval()). Never the branch name: something else can
        move the branch.
        """
        if task.pull is None:
            found = self._find_earlier_pull(task)
            if found is None:
                return
            task = found
        if task.pull is None and returned_to_check(self.root, self.end, task):
            return
        pull = None
        if task.pull is not None:
            # Our own merge also moves the base, so this comes before the next check.
            pull = self.open_pull.publish_pull(task)
            if pull.state != "open":
                self.open_pull.closed(task, pull)
                return
            if takes_update(task):
                self._publish_update(task, pull)
                return
        # The configuration can change between the steps, so the runs are the proof.
        check = passed_check(self.store, task, self.config.workflow.check_command)
        approval = _approval(self.store, task)
        proof = self._proof(check, approval)
        if step := missing_step(task, proof):
            self.end.move(task, cause="not_validated", state=step)
            return
        live = self._base_to_publish_on(task, pull, proof)
        if live is None:
            return
        protected = self.open_pull.protected(task, live, _head(task))
        published = self._put_on_pull(task, check, approval, protected)
        if published is not None:
            self._merge_or_wait(published, proof, protected)

    def carries_moved_base(self, task: Task) -> bool:
        """Would publishing the task now merge a moved base into its work? It needs
        the roles for that. Changes nothing in the queue."""
        proof = self._proof(*self._check_and_approval(task))
        return carries_forward(proof, self.moved_base.live_base(task) != task.base_sha)

    def _find_earlier_pull(self, task: Task) -> Task | None:
        """Look for a PR that was opened before a crash. Return the task, with the PR
        if there is one, or None if the publish step must end here."""
        # The host could create the PR before a crash, and its number was lost.
        # The branch name belongs to one run, so a PR with it is ours.
        found = self.github.find_pull(_branch(task))
        if found is None:
            return task
        if not self.store.update(task, pull=found):
            self.open_pull.keep_pull(task, found)
            return None
        say(task, f"found PR #{found}, opened before a crash")
        return task.model_copy(update={"pull": found})

    def _check_and_approval(
        self, task: Task
    ) -> tuple[Artifact | None, Artifact | None]:
        """Without a check the approval is not read: an unknown author would stop the
        task there, but it goes to the check first."""
        check = passed_check(self.store, task, self.config.workflow.check_command)
        return check, None if check is None else _approval(self.store, task)

    def _proof(self, check: Artifact | None, approval: Artifact | None) -> Proof:
        return Proof(
            checked=check is not None,
            approved=approval is not None,
            reviewer=bool(self.config.workflow.reviewer),
        )

    def _base_to_publish_on(
        self, task: Task, pull: Pull | None, proof: Proof
    ) -> str | None:
        """Read the base branch that the commit is published on. Return None if the
        publish step ends here, because the moved base goes into the work first."""
        live = self.moved_base.live_base(task)
        if carries_forward(proof, live != task.base_sha):
            if pull is not None:
                self.open_pull.verify_revision_pull(task, pull, _head(task))
            self.moved_base.carry_forward(task, live)
            return None
        # Without this commit in the base, the PR has changes from outside the task.
        where = self.moved_base.base_move_where(task, live)
        rewritten = git.rewritten(self.root, _base(task), live)
        if reason := history_refusal(where, self.config.workflow.base, rewritten):
            raise Stop(reason)
        return live

    def _put_on_pull(
        self,
        task: Task,
        check: Artifact | None,
        approval: Artifact | None,
        protected: list[str],
    ) -> Task | None:
        """Put the commit and its description on a PR. Return the task with its PR,
        or None if the publish step must end here."""
        if task.pull is None:
            self._refuse_unchanged(task)
            return self._open_new_pull(task, check, approval, protected)
        # The maintainer could protect more files after the PR was opened.
        pull = self.open_pull.publish_pull(task)
        if not self._accept_pull(task, pull, check, approval, protected):
            return None
        self._refuse_unchanged(task)
        return task

    def _open_new_pull(
        self,
        task: Task,
        check: Artifact | None,
        approval: Artifact | None,
        protected: list[str],
    ) -> Task | None:
        """Push the commit and open its PR. Return the task with the PR, or None if
        the publish step must end here."""
        # missing_step() lets no task without a check come this far.
        assert check is not None
        commit, branch = _head(task), _branch(task)
        if self.end.cancelled(task):
            return None
        self.github.push(self.root, commit, branch)
        say(task, f"pushed commit {commit[:12]} to {branch}")
        if self.end.cancelled(task):
            return None
        title = pull_title(task.title)
        try:
            body = self._pull_body(task, check, approval, protected)
        except RunError as error:
            raise Pause(f"The PR cannot be opened: {error}", None) from error
        if self.end.cancelled(task):
            return None
        base = self.config.workflow.base
        pull_id = self.github.open_pull(branch, base, title, body)
        say(task, f"opened PR #{pull_id}")
        if not self.store.update(task, pull=pull_id):
            self.open_pull.keep_pull(task, pull_id)
            return None
        task = task.model_copy(update={"pull": pull_id})
        # It can be an older PR that find_pull() missed, with another text.
        pull = self.open_pull.opened_pull(task)
        if not self._accept_pull(task, pull, check, approval, protected):
            return None
        return task

    def _keeps_the_base(self, task: Task) -> bool:
        """Only a kept merge result can be the same as the base. Other work without a
        change does not come this far."""
        if not has_kept_merge(task):
            return False
        head, base = (
            work_id(self.root, commit, task) for commit in (_head(task), _base(task))
        )
        return head == base

    def _refuse_unchanged(self, task: Task) -> None:
        if self._keeps_the_base(task):
            raise Stop(nothing_to_publish(task, self.config.workflow.base))

    def _merge_or_wait(self, task: Task, proof: Proof, protected: list[str]) -> None:
        if merge_or_wait(task, proof, protected, self.config.publish.merge) == "merge":
            self._merge(task, _head(task))
        else:
            self._wait_for_owner(task, waiting_note(proof, protected))

    def _wait_for_owner(self, task: Task, note: str | None) -> None:
        self.end.move(
            task,
            cause="done",
            state="waits_merge",
            manual_merge=True,
            note=note,
            base_warning=self.moved_base.entry_warning(task),
        )

    def _merge(self, task: Task, commit: str) -> None:
        """Merge the PR, if every changed file is open.

        This is the only way to an automatic merge, so no step can go around the
        zones. An approval or the permission of the task does not change them. GitHub
        merges only into this base, so the comparison with it is exact.
        """
        assert task.pull is not None
        flow = self.config.workflow
        if protected := self.open_pull.protected(task, _base(task), commit):
            self._wait_for_owner(task, _protected_note(protected))
            return
        title = merged_title(task.title, task.pull)
        result = self.github.merge(
            task.pull,
            commit,
            title,
            self._merged_text(task, title),
            base=flow.base,
            base_sha=_base(task),
            stop=lambda: self.end.cancelled(task),
        )
        if result == "stopped":
            return
        if result == "base_moved":
            live = self.moved_base.live_base(task)
            if live == task.base_sha:
                raise Pause(
                    f"The git host reports that {flow.base} moved, but the fetch shows "
                    "the checked commit.",
                    None,
                )
            self.moved_base.carry_forward(task, live)
            return
        if result == "merged":
            vendor = _vendor_note(self.store, task, commit)
            if not self.end.move(task, cause="merged", state="merged", note=vendor):
                # The maintainer cancelled the task while GitHub merged it.
                note = "The task was cancelled, but the PR is already merged."
                note = f"{vendor} {note}" if vendor else note
                self.store.update(
                    self.store.get(task.id), cause="merged", state="merged", note=note
                )
                say(
                    task,
                    f"PR #{task.pull} is merged, but the task was cancelled",
                    logging.WARNING,
                )
            return
        # The maintainer can close the PR just before the request. Then it is their
        # decision, as for every closed PR, and not a new question for them.
        pull = self.open_pull.read(task)
        if pull.state != "open":
            self.open_pull.closed(task, pull)
            return
        raise self._cannot_merge(task, result)

    def _merged_text(self, task: Task, title: str) -> str:
        """Read the message of the last commit of the engineer in the branch and the
        runs of the task, and build the text of the merged commit from them."""
        commit = last_commit_run(_authors(self.store, task)).output_sha
        assert commit is not None
        # With the discarded runs: who took part does not change with a later result.
        runs = self.store.task_runs(task.id, "analyze", "design", "implement", "review")
        co_authors = co_author_lines(run.artifact for run in runs)
        return merged_text(git.message(self.root, commit), title, co_authors)

    def _cannot_merge(
        self, task: Task, reason: Literal["refused", "other_head", "other_base"]
    ) -> Stop:
        base = self.config.workflow.base
        reasons = {
            "refused": f"a conflict with {base}, or the PR is closed",
            "other_head": "the PR has another commit than the checked one",
            "other_base": f"the PR does not target {base}",
        }
        return Stop(f"Cannot merge PR #{task.pull}: {reasons[reason]}.")

    def _accept_pull(
        self,
        task: Task,
        pull: Pull,
        check: Artifact | None,
        approval: Artifact | None,
        protected: list[str],
    ) -> bool:
        """Check that the PR has the checked commit and the right target, then give it
        the whole description. Return False if the publish step must end here."""
        problem = pull_problem(pull, self.config.workflow.base, _head(task))
        if problem == "ended":
            self.open_pull.closed(task, pull)
            return False
        # The list of files is right only for this commit and this base.
        if problem == "other_head":
            self.open_pull.pause_if_behind(task, pull, _head(task))
        if problem is not None:
            raise self._cannot_merge(task, problem)
        answer = self._describe(task, pull, check, approval, protected)
        if answer is None:
            return False
        if answer.state != "open":
            self.open_pull.closed(task, answer)
            return False
        self.open_pull.verify_revision_pull(task, answer, pull.head)
        return True

    def _publish_update(self, task: Task, pull: Pull) -> None:
        """Put the revision of this task on its open PR, then merge it or leave the
        merge to the maintainer."""
        if reason := update_refusal(task, pull, self.config.workflow.base):
            self.open_pull.pause_if_behind(task, pull, task.pull_head)
            raise Stop(reason)
        # Record the published head before a new check can change the candidate.
        found = self._save_found_commit(task, pull)
        if found is None:
            return
        task = found
        earlier = task.pull_head
        assert earlier is not None
        if returned_to_check(self.root, self.end, task):
            return
        check, approval = self._check_and_approval(task)
        proof = self._proof(check, approval)
        if step := missing_step(task, proof):
            self.end.move(task, cause="not_validated", state=step)
            return

        live = self.moved_base.live_base(task)
        if carries_forward(proof, live != task.base_sha):
            self.moved_base.carry_forward(task, live)
            return

        on_pull = commit_on_pull(pull.head, _head(task), earlier)
        action = update_action(on_pull, self._keeps_the_base(task))
        if action != "describe":
            pushed = self._push_update(task, live, action)
            if pushed is None:
                return
            task, pull = pushed

        protected = self.open_pull.protected(task, live, _head(task))
        answer = self._describe(task, pull, check, approval, protected)
        if answer is None:
            return  # The maintainer cancelled the task before the write.
        if self._shows_update(task, answer, earlier):
            self._merge_or_wait(task, proof, protected)

    def _save_found_commit(self, task: Task, pull: Pull) -> Task | None:
        """Save the new commit if the PR has it already, after a crash or a lost
        reply. Return None if the publish step must end here."""
        if not has_unsaved_commit(task, pull):
            return task
        saved = self._save_pull_head(task)
        if saved is not None:
            say(task, f"PR #{task.pull} already has commit {_head(task)[:12]}")
        return saved

    def _save_pull_head(self, task: Task) -> Task | None:
        """Save that the PR has the commit of the task. Return the task with it, or
        None if the maintainer cancelled the task."""
        commit = _head(task)
        if not self.store.update(task, pull_head=commit):
            say_cancelled(task)
            return None
        return task.model_copy(update={"pull_head": commit})

    def _push_update(
        self, task: Task, live: str, action: Literal["push", "nothing"]
    ) -> tuple[Task, Pull] | None:
        """Push the revision to its open PR. Return the task and the PR with it, or
        None if the publish step must end here. With nothing to publish, only the
        warning of the PR is corrected before the step stops."""
        commit, branch, earlier = _head(task), task.pull_branch, task.pull_head
        assert branch is not None and earlier is not None
        # The target can change while the base is fetched. The push guards the
        # branch head separately.
        pull = self.open_pull.publish_pull(task)
        if pull.state != "open":
            self.open_pull.closed(task, pull)
            return None
        self.open_pull.verify_revision_pull(task, pull, earlier)
        # Until the push succeeds, the PR has the old commit, and after it the new
        # one. So the warning is first for both, also if a call here fails.
        both = self.open_pull.protected(task, live, earlier, commit)
        if not self.open_pull.update_warning(task, pull, both) or self.end.cancelled(
            task
        ):
            return None
        if action == "nothing":
            raise Stop(nothing_to_publish(task, self.config.workflow.base))
        try:
            self.github.push(self.root, commit, branch, expected=earlier)
        except RunError:
            # Git can reject the push if the PR branch moved after the read.
            if not self._still_open_after_refusal(task, earlier):
                return None
            raise
        say(task, f"pushed commit {commit[:12]} to {branch}, PR #{task.pull}")
        saved = self._save_pull_head(task)
        if saved is None:
            return None
        pull = self.open_pull.publish_pull(saved, before_push=earlier)
        if not self._shows_update(saved, pull, earlier):
            return None
        return saved, pull

    def _still_open_after_refusal(self, task: Task, earlier: str) -> bool:
        """Read the PR again after a refused push, to tell the maintainer why. Return
        False if it has ended."""
        pull = self.open_pull.read(task)
        if pull.state != "open":
            self.open_pull.closed(task, pull)
            return False
        expected = expected_commit(pull.head, _head(task), earlier)
        self.open_pull.verify_revision_pull(task, pull, expected)
        return True

    def _shows_update(self, task: Task, pull: Pull, earlier: str) -> bool:
        """Check that the PR shows the new commit. Return False if it has ended."""
        if pull.state != "open":
            self.open_pull.closed(task, pull)
            return False
        commit, base = _head(task), self.config.workflow.base
        if still_shows_earlier(pull, base, commit, earlier):
            raise _pending_description(
                task, "the git host still shows the previous head"
            )
        self.open_pull.verify_revision_pull(task, pull, commit)
        return True

    def _describe(
        self,
        task: Task,
        pull: Pull,
        check: Artifact | None,
        approval: Artifact | None,
        protected: list[str],
    ) -> Pull | None:
        assert task.pull is not None
        try:
            body = self._pull_body(task, check, approval, protected)
            if describes(pull, body):
                return pull
            if self.end.cancelled(task):
                return None
            answer = self.github.edit_pull(task.pull, body)
            if not confirms(pull, answer, body):
                raise RunError("the git host did not confirm the new text")
        except RunError as error:
            raise _pending_description(task, str(error)) from error
        return answer

    def _pull_body(
        self,
        task: Task,
        check: Artifact | None,
        approval: Artifact | None,
        protected: list[str],
    ) -> str:
        """Read what the description of the PR needs, and build it."""
        author = last_commit_run(_authors(self.store, task))
        files = git.changed_files(self.root, _base(task), _head(task))
        command = None
        if check is not None:
            command = check.command
            assert command is not None
        vendor_warnings = work_warnings(self.store, task, self.config.workflow.base)
        conflicts = _conflict_report(self.store, task)
        return full_description(
            task,
            author=author,
            files=files,
            command=command,
            approval=approval,
            vendor_warnings=vendor_warnings,
            conflicts=conflicts,
            warnings=_warning(protected, self.config.zones),
        )
