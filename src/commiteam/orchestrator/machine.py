"""The loop that takes a task from the queue to a merged pull request. No LLM here."""

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from commiteam.orchestrator import git, limit_pause, revision
from commiteam.orchestrator.agent_input import (
    _analyst_text,
    _architect_text,
    _author_text,
    _reviewer_text,
)
from commiteam.orchestrator.answers import (
    Analysis,
    Design,
    Verdict,
    _answer,
    _finding_lines,
)
from commiteam.orchestrator.approval import ready_design_changes
from commiteam.orchestrator.base_move import MovedBase
from commiteam.orchestrator.configuration import (
    ConfigError,
    RolesError,
    load_roles,
    read_config,
    read_role,
)
from commiteam.orchestrator.conflicts import (
    _conflict_changes,
    _conflict_markers,
    _conflict_report,
    _conflict_text,
    _kept_report,
    _kept_result,
    _only_empty_commit,
    open_conflict,
)
from commiteam.orchestrator.correction import covered_rounds, request_round
from commiteam.orchestrator.digest import write_due
from commiteam.orchestrator.early_end import (
    ends_without_agent,
    moved_text,
    refuse_blocked_folder,
    refuse_moved,
)
from commiteam.orchestrator.evidence import (
    Member,
    Pair,
    _authors,
    _member,
    _pair_problem,
    commit_approval,
    configuration_warnings,
    earlier_reviews,
    last_commit_run,
    plan_authors,
    task_runs,
)
from commiteam.orchestrator.git_host import GitHost
from commiteam.orchestrator.notify import Channel, tell
from commiteam.orchestrator.open_pull import OpenPull
from commiteam.orchestrator.publish import Publisher, step_after_check
from commiteam.orchestrator.reason import (
    MARKERS_FEEDBACK,
    bad_spec_reason,
    check_reason,
    failure_reason,
    limit_reason,
    markers_reason,
    no_result_feedback,
    no_result_reason,
    questions_reason,
    review_reason,
)
from commiteam.orchestrator.reserve import (
    Hold,
    hold_text,
    may_hold,
    role_of,
    row_note,
    task_hold,
    to_tell,
)
from commiteam.orchestrator.spec_folder import (
    add_folder,
    read_result_finding,
    returned_to_check,
)
from commiteam.orchestrator.step_result import (
    Pause,
    StepEnd,
    Stop,
    say,
    say_cancelled,
)
from commiteam.orchestrator.store import (
    ACTIVE,
    State,
    Store,
    Task,
    _base,
    _branch,
    _head,
    loop_lock,
)
from commiteam.orchestrator.text import FEEDBACK_LENGTH, _list, _one_line, _quote
from commiteam.runner.artifact import Artifact
from commiteam.runner.config import Config
from commiteam.runner.process import RunError
from commiteam.runner.roles import Role
from commiteam.runner.run import run

log = logging.getLogger(__name__)

IDLE_S = 60
# The pull requests of these tasks are not ours to merge, but their end matters.
WATCHED = frozenset({"waits_merge", "needs_owner", "cancelled"})


class AnotherLoop(RunError):
    """The loop did not start, because another one works."""


class OtherDestination(RunError):
    """The configuration now names a destination that needs a new start."""


def present_role(config: Config, folder: Path, state: State) -> Role | None:
    """The role whose agent does the step of this state now. None: the step has no
    agent, or the role cannot be read."""
    name = role_of(state, config.workflow)
    if name is None:
        return None
    # Only this role: a mistake in another one must not change a pause.
    try:
        return read_role(folder, name)
    except ValueError:
        return None


def without_ended_pause(store: Store, config: Config, folder: Path, task: Task) -> Task:
    """The task as the loop takes it now: without a pause for a limit that another
    agent or model of its role has ended. A task with a pause is read again, so it
    can have moved on since the caller read it. Saves nothing."""
    now = store.now()
    if task.not_before is None or task.not_before <= now:
        return task
    # One read: newer events of a loop that went on would not prove an older pause.
    saved, events, runs = store.history(task.id)
    role = present_role(config, folder, saved.state)
    if not limit_pause.ended(saved, events, runs, role, now):
        return saved
    return limit_pause.released(saved, now)


class Orchestrator:
    def __init__(
        self,
        config_file: Path,
        store: Store,
        github: GitHost,
        channel: Callable[[Config], Channel | None] = lambda _: None,
        *,
        loaded: Config | None = None,
    ) -> None:
        self.config_file = config_file
        # The adapter in github comes from loaded. A change of the file since then
        # must end the loop at the first reload, so it must not be the baseline.
        self.config = loaded or read_config(config_file)
        self.root = Path(self.config.repo).expanduser()
        self.state_dir = Path(self.config.state_dir).expanduser()
        self.store = store
        self.github = github
        self.end = StepEnd(
            store,
            lambda: self.config.workflow.max_attempts,
            lambda: channel(self.config),
        )
        self.open_pull = OpenPull(
            github, store, self.root, self.end, lambda: self.config
        )
        self.moved_base = MovedBase(
            github,
            store,
            self.root,
            self.end,
            self.open_pull,
            lambda: self.config,
            self._require_roles,
        )
        self.publisher = Publisher(
            github,
            store,
            self.root,
            self.end,
            self.open_pull,
            self.moved_base,
            lambda: self.config,
        )
        self._load_roles()
        # What the log has said about a wait, so that it says it only once.
        self._told_hold: tuple[int, str] | None = None
        self._told_unreadable: int | None = None
        # The last logged problem of the files. None: the loop does not wait for them.
        self._files_problem: str | None = None

    def work(self) -> None:
        """Work until the process is stopped."""
        with _only_one_loop(self.state_dir):
            self.store.check()
            log.info("loop started: repository %s", self.root)
            try:
                self._log_warnings(self._load_roles())
            except RolesError as error:
                self._wait_for_files(error)
            while True:
                if not self._look():
                    time.sleep(IDLE_S)

    def _look(self) -> bool:
        """One look of the loop at the PRs, the digest and the queue. Return False if
        the loop can sleep."""
        if self._files_problem is not None and not self._check_files_again():
            return False
        try:
            return self._do_due_work()
        except (ConfigError, RolesError) as error:
            self._wait_for_files(error)
            return False

    def _do_due_work(self) -> bool:
        blocked = False
        try:
            self.refresh()
        except RolesError as error:
            # A PR waits for roles. The digest needs none.
            self._wait_for_files(error)
            blocked = True
        self._write_digest()
        return False if blocked else self.step()

    def _write_digest(self) -> None:
        folder = self.state_dir / "digests"
        now = self.store.now()
        if digest := write_due(
            self.store, folder, now, self._digest_wait, self._without_ended_pause
        ):
            log.info("digest written: %s", digest)

    # The wait for correct files of the maintainer

    def _check_files_again(self) -> bool:
        """Return False if config.yaml is still wrong, so nothing can be done."""
        try:
            self._reload()
            self._require_roles()
        except ConfigError as error:
            self._wait_for_files(error)
            return False
        except RolesError as error:
            self._wait_for_files(error)  # Work that needs no role goes on.
        return True

    def _wait_for_files(self, error: ConfigError | RolesError) -> None:
        """Log what is wrong. Tell the maintainer only when the wait starts."""
        reason = error.reason if isinstance(error, RolesError) else str(error)
        problem = _one_line(reason)
        if problem == self._files_problem:
            return
        log.warning("the loop waits until the configuration is correct: %s", problem)
        started = self._files_problem is None
        self._files_problem = problem
        if started:
            tell(self.end.channel(), "config_wait")

    def _require_roles(self) -> dict[str, Role]:
        """The roles for work that cannot go on without them. They end a wait for
        the files, so read config.yaml before."""
        roles = self._load_roles()
        if self._files_problem is not None:
            self._files_problem = None
            log.info("the configuration is correct again, the loop goes on")
            self._log_warnings(roles)
        return roles

    def _log_warnings(self, roles: dict[str, Role]) -> None:
        flow = self.config.workflow
        for text in configuration_warnings(roles, flow, flow.base):
            log.warning("configuration: %s", text)

    def refresh(self) -> None:
        """Check open PRs and queue saved work when its base has moved."""
        self._reload()
        waiting = []
        for task in self.store.tasks():
            if task.pull is not None and (
                task.state in WATCHED or task.state in ACTIVE
            ):
                pull = self.open_pull.settle(task)
                if pull is not None and task.state == "waits_merge":
                    waiting.append((task, pull))
        self.moved_base.watch_base(waiting)

    def send_back(self, task: Task, feedback: str) -> None:
        """Verify the open PR and queue a revision from the latest saved work."""
        if reason := revision.saved_refusal(task):
            raise ValueError(reason)
        expected = revision.expected_head(task)
        assert task.pull is not None and task.branch and expected is not None
        try:
            pull = self.open_pull.read(task)
        except RunError as error:
            raise RunError(
                f"Cannot read PR #{task.pull}: {error}. Restore access to the git "
                f"host and run `send-back {task.id}` again. "
                "See `status` for the queue state."
            ) from error
        if pull.state != "open":
            self.open_pull.closed(task, pull)
            after = self.store.get(task.id)
            raise ValueError(revision.ended_refusal(task.pull, pull.state, after))
        try:
            self.open_pull.verify_revision_pull(task, pull, expected)
        except Stop as error:
            raise ValueError(str(error)) from error
        except Pause as pause:
            raise ValueError(
                f"{pause} Run `send-back {task.id}` again later."
            ) from pause
        if reason := revision.tip_refusal(task, git.tip(self.root, task.branch)):
            raise ValueError(reason)
        if not self.store.send_back(
            task,
            cause="send_back",
            add_feedback=revision.feedback_entry(task, feedback),
            **revision.revision_changes(task, feedback, pull.head),
        ):
            raise ValueError(f"task {task.id} changed meanwhile. See `status`.")

    def step(self) -> bool:
        """Do one step of the current task. Return False if there is nothing to do."""
        self._reload()
        task = self.store.current()
        if task is None:
            return False
        if task.not_before and task.not_before > self.store.now():
            seen = self._without_ended_pause(task)
            if (seen.state, seen.not_before) == (task.state, task.not_before):
                # A pause can last days: wrong roles are told now, not at its end.
                self._require_roles()
                self._say_hold_during_pause(task)
                return False
            if not self._save_end_of_pause(task, seen.not_before):
                return True
            task = seen
        # The proof of finished work is in the run records, not in the roles. Only a
        # moved base needs them for publishing.
        if task.state == "publish":
            self._require_roles_to_carry(task)
        else:
            self._require_roles()
        refused: Stop | None = None
        try:
            if self._waits(task):
                return False
        except Stop as stop:
            refused = stop  # It is saved as the end of the step, below.
        self._told_hold = self._told_unreadable = None
        if not self.store.start(task):
            say_cancelled(task)
            return True
        if task.waits_turn:
            _say_turn(task)
            task = task.model_copy(update={"return_order": None})
        self._run_step(task, refused)
        return True

    def _require_roles_to_carry(self, task: Task) -> None:
        """Raise RolesError before the dispatch of a publishing that needs roles
        which cannot be used."""
        try:
            self._load_roles()
        except RolesError:
            if self._publishing_carries(task):
                raise

    def _publishing_carries(self, task: Task) -> bool:
        try:
            return self.publisher.carries_moved_base(task)
        except Stop, RunError:
            # The publishing meets the same problem and saves it. No role is needed.
            return False

    # The pause of a limit that another agent or model ends

    def _without_ended_pause(self, task: Task) -> Task:
        folder = self.config_file.parent / "roles"
        return without_ended_pause(self.store, self.config, folder, task)

    def _save_end_of_pause(self, task: Task, until: datetime | None) -> bool:
        """task: as the loop read it first. False if a command changed it meanwhile."""
        # Roles that cannot be used make the loop wait here, before anything is saved.
        self._require_roles()
        # The write is refused for another state than the one of task.
        if not self.store.update(task, not_before=until):
            say_cancelled(task)
            return False
        say(
            task,
            "the role has another agent or model, so the pause for the limit ends",
        )
        return True

    # The wait for the part of the subscription that is kept for the maintainer

    def _task_hold(self, task: Task) -> Hold | None:
        """What holds back the agent of the next step. Computed anew at each look."""
        flow, reserve = self.config.workflow, self.config.reserve
        if not may_hold(task, flow, reserve):
            return None
        roles = self._load_roles()
        runs = [run.artifact for run in self.store.all_runs()]
        return task_hold(task, flow, roles, reserve, runs, self.store.now())

    def _waits(self, task: Task) -> bool:
        """Leave the step for later if the reserve holds its agent back. Stop: the
        step needs no agent, and the task goes to the maintainer at once."""
        held = self._task_hold(task)
        if held is None:
            return False
        try:
            if self._ends_without_agent(task):
                return False
        except RunError as error:
            # Not a pause and no attempt: the step was not due yet.
            self._say_hold(task, held)
            self._say_unreadable(task, error)
            return True
        self._told_unreadable = None
        # A cancelled task does not wait, and the start of the step says so.
        if not self.store.hold(task, row_note(held)):
            return False
        if task.waits_turn:
            _say_turn(task)
        self._say_hold(task, held)
        return True

    def _ends_without_agent(self, task: Task) -> bool:
        role = role_of(task.state, self.config.workflow)
        assert role is not None  # Only a step with an agent is held back.
        return ends_without_agent(
            self.root,
            self.store,
            task,
            _planned(role, self._load_roles()),
            self.config.workflow.base,
            self.moved_base.fetch_base,
        )

    def _say_hold(self, task: Task, held: Hold) -> None:
        told = (task.id, hold_text(held))
        if told != self._told_hold:
            say(task, f"waits, {told[1]}")
            self._told_hold = told

    def _say_hold_during_pause(self, task: Task) -> None:
        """The pause of the task goes on. Say if the task will wait after it too."""
        held = self._task_hold(task)
        if held:
            self._say_hold(task, held)
        else:
            self._told_hold = None

    def _say_unreadable(self, task: Task, error: RunError) -> None:
        if task.id != self._told_unreadable:
            text = f"cannot read the repository, so the task keeps waiting: {error}"
            say(task, text, logging.WARNING)
            self._told_unreadable = task.id

    def _digest_wait(self, task: Task) -> str | None:
        """What the digest says about the wait of the task whose turn it is."""
        try:
            held = to_tell(self._task_hold(task), task.not_before)
        except RolesError:
            return None  # The digest claims no wait, and the step reports the roles.
        return hold_text(held) if held else None

    def _run_step(self, task: Task, refused: Stop | None) -> None:
        """Do the step of the dispatched task and save how it ends. refused: why it
        must not start."""
        steps = {
            "analyze": self._analyze,
            "design": self._design,
            "implement": self._implement,
            "check": self._check,
            "review": self._review,
            "publish": self.publisher.publish,
        }
        say(task, f"step {task.state}")
        self.end.visit = task.id
        try:
            if refused:
                raise refused
            steps[task.state](task)
        except Pause as pause:
            self.end.pause(task, str(pause), pause.resets_at, pause.run, pause.cause)
        except OtherDestination:
            raise  # It ends the loop, so it is no pause of the task.
        except Stop as stop:
            # The loop refused the run, so nothing may use its answer later.
            self.end.move(
                task,
                run=stop.run,
                discard_run=True,
                cause="blocked",
                state="needs_owner",
                note=str(stop),
            )
        except RunError as error:
            say(task, f"step {task.state} failed: {error}", logging.ERROR)
            self.end.pause(task, failure_reason(str(error)), None)
        finally:
            self.end.visit = None

    # The steps

    def _analyze(self, task: Task) -> None:
        analyst = self.config.workflow.analyst
        if analyst is None:
            # They can only be from before the maintainer removed the analyst.
            self.end.move(
                task, cause="skipped", state="design", spec=None, feedback=None
            )
            return
        start = self.moved_base.fresh_base(task)
        if start is None:
            return
        text = _analyst_text(task, request_round(task))
        artifact = self._run(task, analyst, text, self.moved_base.base_ref, start)
        answer = _answer(Analysis, artifact)
        if answer is None:
            self.end.no_answer(task, "the analyst", artifact)
        elif answer.status == "ready":
            self.end.move(
                task,
                run=artifact,
                cause="done",
                state="design",
                spec=answer.spec,
                spec_rounds=covered_rounds(task),
                feedback=None,
            )
        else:
            # Not cut: the maintainer must see every question.
            note = questions_reason(answer.questions)
            self.end.move(
                task, run=artifact, cause="questions", state="needs_owner", note=note
            )

    def _design(self, task: Task) -> None:
        flow = self.config.workflow
        # The code has its own attempts, so the counter starts again after this step.
        if flow.architect is None:
            # A design that waited for its correction must not pass for a new one.
            self.end.move(
                task, cause="skipped", state="implement", attempt=0, design=None
            )
            return
        authors = plan_authors(self.store, task)
        start = self.moved_base.fresh_base(task)
        if start is None:
            return
        text = _architect_text(task, request_round(task))
        artifact = self._run(
            task,
            flow.architect,
            text,
            self.moved_base.base_ref,
            start,
            ("plan", authors),
        )
        answer = _answer(Design, artifact)
        if answer is None:
            self.end.no_answer(task, "the architect", artifact)
            return
        if answer.status == "ready":
            self.end.move(
                task,
                run=artifact,
                cause="done",
                attempt=0,
                design=answer.design,
                design_rounds=covered_rounds(task),
                # flow is from before the run: the setting counts from the next step.
                **ready_design_changes(flow.approve_plan, task.spec),
            )
            return
        problems = _list(answer.problems)
        note = bad_spec_reason(answer.problems)
        if flow.analyst is None:  # Only the maintainer can fix the task.
            self.end.move(
                task, run=artifact, cause="bad_spec", state="needs_owner", note=note
            )
            return
        feedback = (
            "The architect refused the specification above. Correct it and "
            f"return all of it. The problems:\n{_quote(problems[:FEEDBACK_LENGTH])}"
        )
        # The design is for the refused specification, so it goes too.
        self.end.fail(
            task,
            note,
            "bad_spec",
            run=artifact,
            state="analyze",
            feedback=feedback,
            design=None,
        )

    def _implement(self, task: Task) -> None:
        flow = self.config.workflow
        if task.branch is not None:
            ref, start, base = task.branch, _head(task), _base(task)
        else:
            fresh = self.moved_base.fresh_base(task)
            if fresh is None:
                return
            ref, start, base = self.moved_base.base_ref, fresh, fresh
        refuse_blocked_folder(self.root, task, start, self.config.workflow.base)
        conflict = open_conflict(self.root, task)
        text = _author_text(task, conflict, _kept_report(self.root, self.store, task))
        artifact = self._run(task, flow.author, text, ref, start)
        status, summary = artifact.status, artifact.summary
        finding = ""  # What the platform itself says about the result.
        if status == "ok" and artifact.output_sha is not None:
            refusal = read_result_finding(
                self.root, task, artifact.output_sha, start, base
            )
            if refusal is None:
                self.end.move(
                    task,
                    run=artifact,
                    cause="done",
                    state="check",
                    branch=artifact.branch,
                    head_sha=artifact.output_sha,
                    feedback=None,
                    **_conflict_changes(self.root, task, artifact, artifact.output_sha),
                )
                return
            status, finding = "failed", refusal
        elif conflict is not None and _only_empty_commit(artifact):
            marked = _conflict_markers(self.root, task)
            finding, changes = _kept_result(task, conflict, artifact, marked)
            if changes:
                self.end.move(
                    task,
                    run=artifact,
                    cause="done",
                    state="check",
                    feedback=None,
                    **changes,
                )
                return
        reason = no_result_feedback(status, finding)
        reason += _quote(summary[: FEEDBACK_LENGTH - len(finding)])
        # The branch did not change, so the old feedback still waits for an answer.
        feedback = f"{task.feedback}\n\n{reason}" if task.feedback else reason
        note = no_result_reason(status, finding, summary)
        self.end.fail(task, note, "no_result", run=artifact, feedback=feedback)

    def _check(self, task: Task) -> None:
        flow = self.config.workflow
        if marked := _conflict_markers(self.root, task):
            files = _list(marked)
            self.end.fail(
                task,
                markers_reason(marked),
                "check_failed",
                state="implement",
                feedback=f"{MARKERS_FEEDBACK}{files}\n\n"
                f"{_conflict_text(self.root, task.base_moves[-1], None)}",
            )
            return
        written = add_folder(self.root, self.store, task, self.config.author, flow.base)
        if written is None:
            return
        task = written
        artifact = self._run(
            task, flow.check, flow.check_command, _branch(task), _head(task)
        )
        if artifact.status == "ok":
            approval = commit_approval(self.store, task, _head(task))
            next_step = step_after_check(_head(task), approval, bool(flow.reviewer))
            self.end.move(task, run=artifact, cause="done", state=next_step)
            return
        output = artifact.summary[-FEEDBACK_LENGTH:]
        feedback = (
            f"The command `{flow.check_command}` failed on this branch "
            f"({artifact.status}). The end of its output:\n{_quote(output)}"
        )
        self.end.fail(
            task,
            check_reason(artifact.status, artifact.summary),
            "check_failed",
            run=artifact,
            state="implement",
            feedback=feedback,
        )

    def _review(self, task: Task) -> None:
        reviewer = self.config.workflow.reviewer
        if (
            reviewer is None
        ):  # The maintainer removed the reviewer from the configuration.
            self.end.move(task, cause="skipped", state="publish")
            return
        if returned_to_check(self.root, self.end, task):
            return
        runs = _authors(self.store, task)
        author = last_commit_run(runs)
        earlier = earlier_reviews(
            task,
            task_runs(self.store, task, "implement"),
            task_runs(self.store, task, "review"),
        )
        artifact = self._run(
            task,
            reviewer,
            _reviewer_text(task, author, _conflict_report(self.store, task), earlier),
            _branch(task),
            _head(task),
            ("code", list(map(_member, runs))),
        )
        verdict = _answer(Verdict, artifact)
        if verdict is None:
            # It is not the fault of the author, so the review is repeated.
            self.end.no_answer(task, "the reviewer", artifact)
        elif verdict.verdict == "approve":
            self.end.move(task, run=artifact, cause="done", state="publish")
        else:
            problems = _finding_lines(verdict.findings)
            quoted = _quote(problems[:FEEDBACK_LENGTH])
            feedback = f"The reviewer asks for changes:\n{quoted}"
            self.end.fail(
                task,
                review_reason(verdict.findings),
                "changes_requested",
                run=artifact,
                state="implement",
                feedback=feedback,
            )

    # Helpers of the steps

    def _run(
        self,
        task: Task,
        role: str,
        text: str,
        ref: str,
        commit: str,
        pair: tuple[Pair, list[Member]] | None = None,
    ) -> Artifact:
        """Run the role on this commit of the branch ref.

        pair: who wrote what the role checks.
        The caller saves the run together with its result.
        """
        planned = _planned(role, self._load_roles())
        if pair and (problem := _pair_problem(task, *pair, planned)):
            raise Stop(problem)
        refuse_moved(self.root, ref, commit)
        try:
            artifact = run(
                role,
                text,
                config_file=self.config_file,
                base_ref=ref,
                allow_protected=task.allow_protected,
            )
        except Exception:
            # run() reads the files again. If they are wrong now, the loop waits.
            self._reload()
            self._load_roles()
            raise
        if artifact.status == "limit":
            reason = limit_reason(artifact.summary)
            raise Pause(reason, artifact.resets_at, artifact, "limit")
        if artifact.status == "error":
            reason = failure_reason(artifact.summary)
            raise Pause(reason, artifact.resets_at, artifact)
        if artifact.input_sha != commit:
            raise Stop(moved_text(ref, commit), artifact)
        # run() reads the role files again, and they could change since the check above.
        if pair and (problem := _pair_problem(task, *pair, _member(artifact))):
            raise Stop(problem, artifact)
        return artifact

    def _reload(self) -> None:
        """The maintainer can change the configuration while the loop works.

        The workflow and the roles count from the next step. Another repository,
        state folder or git host needs a new start of the loop.
        """
        config = read_config(self.config_file)
        if (config.repo, config.state_dir, config.gitlab, config.github) != (
            self.config.repo,
            self.config.state_dir,
            self.config.gitlab,
            self.config.github,
        ):
            raise OtherDestination(
                "repo, state_dir, gitlab or github changed in the configuration: "
                "restart the loop"
            )
        self.config = config

    def _load_roles(self) -> dict[str, Role]:
        return load_roles(self.config, self.config_file)


def _planned(role: str, roles: dict[str, Role]) -> Member:
    """Who will do the run of the role."""
    return Member(role, roles[role].agent, roles[role].model)


def _say_turn(task: Task) -> None:
    text = (
        f"sent back, PR #{task.pull} starts its turn"
        if task.pull is not None
        else "released by the maintainer, starts its turn"
    )
    say(task, text)


@contextmanager
def _only_one_loop(state_dir: Path) -> Iterator[None]:
    """The system frees the lock after a crash."""
    with loop_lock(state_dir) as free:
        if not free:
            raise AnotherLoop("another loop already works with this folder")
        yield
