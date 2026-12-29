"""The state store: the task queue and the list of runs.

Store is the interface. SqliteStore implements it with one SQLite file.
"""

import fcntl
import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator

from commiteam.orchestrator.after import owner_note
from commiteam.orchestrator.schema import LEGACY_NOTE as LEGACY_NOTE
from commiteam.orchestrator.schema import SCHEMA, upgrade
from commiteam.runner.artifact import Artifact

State = Literal[
    "analyze",
    "design",
    "implement",
    "check",
    "review",
    "publish",
    "waits_merge",
    "merged",
    "needs_owner",
    "cancelled",
]
Kind = Literal[
    "queue",
    "work",
    "limit",
    "failure",
    "questions",
    "no_attempts",
    "blocked",
    "manual_merge",
    "finished",
    "unknown",
]
Cause = Literal[
    "added",
    "dispatched",
    "interrupted",
    "unrecorded",
    "done",
    "skipped",
    "no_result",
    "questions",
    "bad_spec",
    "check_failed",
    "changes_requested",
    "not_validated",
    "base_moved",
    "blocked",
    "limit",
    "failure",
    "cancelled",
    "merged",
    "pull_closed",
    "answer",
    "retry",
    "approve",
    "send_back",
]
ORDER: tuple[State, ...] = (
    "analyze",
    "design",
    "implement",
    "check",
    "review",
    "publish",
)
ACTIVE = frozenset(ORDER)
FINISHED = {"merged", "cancelled"}
WAITS_OWNER = {"needs_owner", "waits_merge"}
# The largest number that SQLite takes.
MAX_NUMBER = 2**63 - 1
# Raise the format when an older version cannot use the queue, and add the upgrade
# in schema.py.
# Keep recognizing older unversioned schemas so copies have the right format number.
FORMAT = 14
# Loops from older versions use this name.
LOOP_LOCK = "orchestrator.lock"
log = logging.getLogger(__name__)
# SqliteStore looks up this name at each call, so a test can put a failure here.
_upgrade = upgrade


class OwnerFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str
    pull: int | None = None
    note: str | None = None
    # The planning step to which a comment on a saved plan went. It can be set
    # although the role of that step is missing. A later plain answer looks the same
    # in the timeline, so only this tells the two apart.
    corrects: State | None = None


class Resolution(BaseModel):
    """What the engineer decided about the conflicts of one merge."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    # The commit that the decision is about.
    commit: str
    # Why the merge result is right, one reason for each entry of conflicts.
    # None means that the engineer committed a change.
    reasons: tuple[str, ...] | None = None


class BaseMove(BaseModel):
    """A host merge of a newer base into the saved work."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base: str
    old_base: str
    new_base: str
    old_head: str
    commit: str
    conflicts: tuple[str, ...]
    pull: int | None
    # What git said about the conflicts. None means that it was not saved.
    messages: tuple[str, ...] | None = None
    resolution: Resolution | None = None


class PlatformCommit(BaseModel):
    """A commit that the platform made in the branch. It is nobody's work."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    commit: str
    parent: str


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: int
    title: str
    text: str
    # Set only by the maintainer's add --closes or add --issue.
    issue: int | None
    # The permission to change protected files. Set only by add --allow-protected.
    allow_protected: bool
    # The earlier task that must be merged first, set only by add --after. It counts
    # only in analyze: a task that was cancelled while it waited keeps the number.
    waits_for: int | None
    state: State
    # The step where retry and answer go on. None means it is unknown.
    resume: State | None
    attempt: int
    # The texts of the analyst and of the architect.
    spec: str | None
    design: str | None
    # How many rounds of owner_history the run of the saved text got. Of them, a
    # specification makes only the comments about it done. The number counts only
    # while that text is saved, so no drop of a text has to reset it.
    spec_rounds: int = 0
    design_rounds: int = 0
    # The architect returned this design, and it waits for the approval of the
    # maintainer. It counts only in needs_owner.
    plan_ready: bool
    branch: str | None
    # The tip of branch that the last step saw. Checks and approvals are for it.
    head_sha: str | None
    base_sha: str | None
    base_moves: tuple[BaseMove, ...]
    # They add or take out the folder of the specification and the design.
    platform_commits: tuple[PlatformCommit, ...]
    feedback: str | None
    pull: int | None
    # Text of the current send-back and its marker. Agents get owner_history.
    owner_feedback: str | None
    owner_history: tuple[OwnerFeedback, ...]
    pull_branch: str | None
    pull_head: str | None
    # A PR that waited for the maintainer still needs them after a base update.
    manual_merge: bool
    # The place among tasks returned by the maintainer. None when it does not wait.
    return_order: int | None
    note: str | None
    # The last confirmed warning that the PR check used an older base.
    # It counts only in waits_merge.
    base_warning: str | None
    not_before: AwareDatetime | None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @field_validator("owner_history", "base_moves", "platform_commits", mode="before")
    @classmethod
    def _read_history(cls, value: Any) -> Any:
        return json.loads(value) if isinstance(value, str) else value

    @property
    def fresh(self) -> bool:
        """The task has yet to start. The first step saves its base before the run."""
        return (
            self.state == "analyze"
            and self.attempt == 0
            and self.not_before is None
            and self.base_sha is None
        )

    @property
    def started(self) -> bool:
        return self.state in ACTIVE and not self.fresh

    @property
    def waits_turn(self) -> bool:
        return self.state in ACTIVE and self.return_order is not None

    @property
    def waits_approval(self) -> bool:
        return self.state == "needs_owner" and self.plan_ready

    @property
    def merge_warning(self) -> str | None:
        return self.base_warning if self.state == "waits_merge" else None


def _head(task: Task) -> str:
    if task.head_sha is None:
        raise ValueError(f"task {task.id} has no commit in the state {task.state}")
    return task.head_sha


def _base(task: Task) -> str:
    if task.base_sha is None:
        raise ValueError(f"task {task.id} has no base in the state {task.state}")
    return task.base_sha


def _branch(task: Task) -> str:
    if task.branch is None:
        raise ValueError(f"task {task.id} has no branch in the state {task.state}")
    return task.branch


CHANGEABLE = Task.model_fields.keys() - {
    "id",
    "issue",
    "allow_protected",
    "waits_for",
    "owner_history",
    "created_at",
    "updated_at",
}


class Run(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: int
    step: str
    artifact: Artifact


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    at: AwareDatetime | None
    kind: Kind
    step: State
    cause: Cause
    note: str | None
    retry_at: AwareDatetime | None


def utc_now() -> datetime:
    return datetime.now(UTC)


def time_text(moment: datetime) -> str:
    """One zone and one length, so that the order of texts is the order of times."""
    if moment.tzinfo is None:
        raise ValueError(f"a time without a zone: {moment}")
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


class QueueError(Exception):
    """The queue cannot be used now. The message is for the maintainer."""


class UpgradeBlocked(QueueError):
    """The queue needs an upgrade, and a loop that works holds it."""


@contextmanager
def loop_lock(folder: Path) -> Iterator[bool]:
    """Try to hold the same lock as the loop until the file closes."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / LOOP_LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


class History(NamedTuple):
    """A task, its timeline and its runs, all from one moment of the queue."""

    task: Task
    events: list[Event]
    # In the order in which they were saved, with the discarded ones.
    runs: list[Run]


class Store(Protocol):
    """The tasks, their timelines and their runs.

    All that a call saved is there after the store is opened again. Several processes
    can use the same data at the same time. When a call changes a task to merged or
    cancelled, it also ends the wait of the tasks that come after it: a merge into the
    configured base frees them, else they go to the maintainer.
    """

    def now(self) -> datetime:
        """The clock for the times that the store saves."""
        ...

    def check(self) -> None:
        """Check the format again after taking the loop lock.

        Raise QueueError if a newer version of the platform has changed the format
        since the store was opened.
        """
        ...

    def add(
        self,
        title: str,
        text: str,
        issue: int | None = None,
        *,
        allow_protected: bool = False,
        after: int | None = None,
        refuse_same_issue: bool = False,
    ) -> int:
        """Save a new task and return its number.

        With after, the new task waits until that task is merged. If that one is
        merged already, the new task is a normal one. ValueError if there is no such
        task or it is cancelled, and then nothing is added.

        With refuse_same_issue, ValueError if an unfinished task has this issue, and
        then nothing is added. No other process can add such a task in between.
        """
        ...

    def get(self, id: int) -> Task:
        """KeyError if there is no task with this number.

        A number that is too large for the database may raise another error.
        """
        ...

    def tasks(self) -> list[Task]:
        """All tasks in the order of their numbers."""
        ...

    def current(self) -> Task | None:
        """Keep the started task first, then take returned tasks before new ones.

        Returned tasks go in the order of their return, new ones by their number.
        Only a task in a state of ORDER has a turn. A task that waits for an earlier
        one has no turn yet.
        """
        ...

    def start(self, task: Task) -> bool:
        """Record a dispatch and take the task out of the maintainer's return queue.

        Return False and change nothing if the task has left task.state.
        """
        ...

    def hold(self, task: Task, note: str) -> bool:
        """Record that the task waits before a step with an agent. From now on it
        keeps its turn, also if it was new. note goes only into the timeline, in one
        event for each wait: a second call of the same wait changes nothing.

        Return False and change nothing if the task has left task.state.
        """
        ...

    def update(
        self,
        task: Task,
        *,
        add_feedback: OwnerFeedback | None = None,
        cause: Cause | None = None,
        kind: Kind | None = None,
        result: bool = False,
        **changes: Any,
    ) -> bool:
        """Return False and change nothing if the task has left task.state.

        The maintainer can cancel a task while a step of it is running. With the cause
        pull_closed or merged, the same counts for task.pull.

        add_feedback goes to the end of owner_history. TypeError for a change of a
        field that the caller cannot change.

        A cause adds an event to the timeline, without one there is no event.
        result says that the save ends the work that start recorded. Without it, an
        event after a dispatch first records that the work was interrupted.
        """
        ...

    def update_with_run(
        self,
        task: Task,
        run: Artifact | None,
        *,
        cause: Cause | None = None,
        kind: Kind | None = None,
        result: bool = False,
        discard_run: bool = False,
        merged_into: str | None = None,
        **changes: Any,
    ) -> bool:
        """The same as update, and save the run of the step in any case.

        The run and the change of the task with its event are saved together or not
        at all: after a crash the result of a run is applied or not saved. If the
        task has left its state, only the run is saved and the result is False.

        discard_run: keep the run only as history, because the loop refused it.
        merged_into: the branch of a merge that did not go into the configured base.
        """
        ...

    def send_back(
        self,
        task: Task,
        add_feedback: OwnerFeedback | None,
        *,
        discard_steps: tuple[State, ...] = (),
        cause: Cause | None = None,
        kind: Kind | None = None,
        result: bool = False,
        only_unchanged: bool = False,
        **changes: Any,
    ) -> bool:
        """Queue the task last among returned tasks if its state and PR match.

        only_unchanged: also refuse if the saved task differs from task in any way.
        The state and the PR can be the same again after other commands and runs.

        The store sets return_order, so a change of it is a TypeError. The saved
        runs of discard_steps then stay only as history.
        """
        ...

    def timeline(self, id: int) -> list[Event]:
        """The events of a task in the order in which they were saved.

        KeyError for every unknown number.
        """
        ...

    def history(self, id: int) -> History:
        """What get, timeline and task_runs give for all steps, but from one moment.

        KeyError for every unknown number.
        """
        ...

    def runs(
        self, since: datetime, until: datetime, *, current_only: bool = False
    ) -> list[Run]:
        """The runs that started in [since, until), with history by default."""
        ...

    def all_runs(self) -> list[Run]:
        """All runs in the order in which they were saved, with the discarded ones."""
        ...

    def task_runs(
        self, id: int, *steps: State, current_only: bool = False
    ) -> list[Run]:
        """The runs of these steps of a task in the order in which they were saved.

        The clock of the host can go back, so the start times do not show this order.
        """
        ...


class SqliteStore:
    """The Store in one SQLite file."""

    def __init__(self, path: Path, now: Callable[[], datetime] = utc_now) -> None:
        self.path = path
        self.now = now
        with closing(self._connect()) as connection:
            found = _format(connection)
            if found == FORMAT:
                return
            if found is not None and found > FORMAT:
                raise _newer(path, found)

            # Another command may have changed the format while we waited.
            connection.execute("BEGIN IMMEDIATE")
            found = _format(connection)
            if found == FORMAT:
                return
            if found is None:
                connection.executescript(SCHEMA)
                connection.execute(f"PRAGMA user_version = {FORMAT}")
                connection.execute("COMMIT")
                return
            if found > FORMAT:
                raise _newer(path, found)

            with loop_lock(path.parent) as free:
                if not free:
                    raise UpgradeBlocked(
                        f"the queue {path} needs an upgrade while the loop is running,"
                        " so stop the loop and run the same command again"
                    )
                try:
                    copy = _save_copy(path, found)
                    log.warning(
                        "saved a copy of the queue before the upgrade: %s", copy
                    )
                    try:
                        _upgrade(connection)
                        connection.execute(f"PRAGMA user_version = {FORMAT}")
                        connection.execute("COMMIT")
                    except sqlite3.Error as error:
                        raise QueueError(
                            f"could not upgrade the queue {path}, so it is unchanged"
                            f" and the copy is saved at {copy}"
                        ) from error
                finally:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")

    def check(self) -> None:
        with closing(self._connect()) as connection:
            found = _format(connection)
            if found is not None and found > FORMAT:
                raise _newer(self.path, found)

    def add(
        self,
        title: str,
        text: str,
        issue: int | None = None,
        *,
        allow_protected: bool = False,
        after: int | None = None,
        refuse_same_issue: bool = False,
    ) -> int:
        if not title.strip() or title.splitlines() != [title]:
            raise ValueError("a title must be one line and not empty")
        if not text.strip():
            raise ValueError("a task must have a text")
        if issue is not None:
            check_issue_number(issue)
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = time_text(self.now())
            # Before the insert, so that the new task cannot come after itself.
            waits_for = None if after is None else _unmerged(connection, after)
            if refuse_same_issue and issue is not None:
                _refuse_same_issue(connection, issue)
            rows = connection.execute(
                "INSERT INTO tasks (title, text, issue, allow_protected, waits_for,"
                " created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
                (title, text, issue, allow_protected, waits_for, now, now),
            ).fetchall()
            id = int(rows[0]["id"])
            _record(connection, id, now, "queue", "analyze", "added")
            connection.execute("COMMIT")
        return id

    def get(self, id: int) -> Task:
        rows = self._execute("SELECT * FROM tasks WHERE id = ?", (id,))
        if not rows:
            raise KeyError(id)
        return Task.model_validate(dict(rows[0]))

    def tasks(self) -> list[Task]:
        rows = self._execute("SELECT * FROM tasks ORDER BY id")
        return [Task.model_validate(dict(row)) for row in rows]

    def current(self) -> Task | None:
        return whose_turn(self.tasks())

    def start(self, task: Task) -> bool:
        return self._update(task, None, {"return_order": None}, cause="dispatched")

    def hold(self, task: Task, note: str) -> bool:
        with closing(self._connect()) as connection:
            # Closing the connection without COMMIT takes everything back.
            connection.execute("BEGIN IMMEDIATE")
            now = time_text(self.now())
            found = connection.execute(
                "SELECT 1 FROM tasks WHERE id = ? AND state = ?", (task.id, task.state)
            ).fetchone()
            if found is None:
                return False
            if not _waits(connection, task.id):
                # A time of a pause in the past makes a new task a started one.
                connection.execute(
                    "UPDATE tasks SET not_before = COALESCE(not_before, ?),"
                    " return_order = NULL, updated_at = ? WHERE id = ?",
                    (now, now, task.id),
                )
                _record(
                    connection, task.id, now, "limit", task.state, "limit", note=note
                )
            connection.execute("COMMIT")
        return True

    def update(
        self,
        task: Task,
        *,
        add_feedback: OwnerFeedback | None = None,
        cause: Cause | None = None,
        kind: Kind | None = None,
        result: bool = False,
        **changes: Any,
    ) -> bool:
        return self._update(
            task,
            None,
            changes,
            add_feedback=add_feedback,
            cause=cause,
            kind=kind,
            result=result,
        )

    def update_with_run(
        self,
        task: Task,
        run: Artifact | None,
        *,
        cause: Cause | None = None,
        kind: Kind | None = None,
        result: bool = False,
        discard_run: bool = False,
        merged_into: str | None = None,
        **changes: Any,
    ) -> bool:
        return self._update(
            task,
            run,
            changes,
            cause=cause,
            kind=kind,
            result=result,
            discard_run=discard_run,
            merged_into=merged_into,
        )

    def send_back(
        self,
        task: Task,
        add_feedback: OwnerFeedback | None,
        *,
        discard_steps: tuple[State, ...] = (),
        cause: Cause | None = None,
        kind: Kind | None = None,
        result: bool = False,
        only_unchanged: bool = False,
        **changes: Any,
    ) -> bool:
        return self._update(
            task,
            None,
            changes,
            queue_return=True,
            only_unchanged=only_unchanged,
            add_feedback=add_feedback,
            discard_steps=discard_steps,
            cause=cause,
            kind=kind,
            result=result,
        )

    def _update(
        self,
        task: Task,
        run: Artifact | None,
        changes: dict[str, Any],
        *,
        queue_return: bool = False,
        only_unchanged: bool = False,
        add_feedback: OwnerFeedback | None = None,
        discard_steps: tuple[State, ...] = (),
        cause: Cause | None = None,
        kind: Kind | None = None,
        result: bool = False,
        discard_run: bool = False,
        merged_into: str | None = None,
    ) -> bool:
        changeable = CHANGEABLE - {"return_order"} if queue_return else CHANGEABLE
        if unknown := changes.keys() - changeable:
            raise TypeError(f"cannot change {sorted(unknown)}")
        changed = Task.model_validate(task.model_dump() | changes)
        values = _column_values(changed, changes)
        columns = ", ".join([*(f"{name} = ?" for name in values), "updated_at = ?"])
        if queue_return:
            columns += (
                ", return_order ="
                " (SELECT COALESCE(MAX(return_order), 0) + 1 FROM tasks)"
            )
        if add_feedback is not None:
            columns += ", owner_history = json_insert(owner_history, '$[#]', json(?))"
        # A concurrent command can settle a PR without changing needs_owner.
        check_pull = queue_return or cause in ("pull_closed", "merged")
        same_pull = " AND pull IS ?" if check_pull else ""
        with closing(self._connect()) as connection:
            # Closing the connection without COMMIT takes everything back.
            connection.execute("BEGIN IMMEDIATE")
            if only_unchanged and _saved_task(connection, task.id) != task:
                return False
            now = time_text(self.now())
            if run is not None:
                connection.execute(
                    "INSERT INTO runs"
                    " (run_id, task_id, step, started_at, discarded, artifact)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        run.task_id,
                        task.id,
                        task.state,
                        time_text(run.started_at),
                        discard_run,
                        run.model_dump_json(),
                    ),
                )
            update_values = [
                time_text(value) if isinstance(value, datetime) else value
                for value in values.values()
            ]
            update_values.append(now)
            if add_feedback is not None:
                update_values.append(add_feedback.model_dump_json())
            rows = connection.execute(
                f"UPDATE tasks SET {columns} WHERE id = ? AND state = ?{same_pull}"
                " RETURNING id",
                (
                    *update_values,
                    task.id,
                    task.state,
                    *((task.pull,) if check_pull else ()),
                ),
            ).fetchall()
            if rows and discard_steps:
                # Keep the run history, but stop using these runs to publish work.
                placeholders = ", ".join("?" for _ in discard_steps)
                connection.execute(
                    f"UPDATE runs SET discarded = 1"
                    f" WHERE task_id = ? AND step IN ({placeholders})",
                    (task.id, *discard_steps),
                )
            if rows and cause is not None:
                kind = kind or _kind(cause, changed.state)
                retry_at = changed.not_before if kind in ("limit", "failure") else None
                _record(
                    connection,
                    task.id,
                    now,
                    kind,
                    changed.state,
                    cause,
                    changed.note if "note" in changes else None,
                    time_text(retry_at) if retry_at is not None else None,
                    result,
                )
            # In the same transaction, so that a crash cannot leave a task that
            # waits for a finished one.
            if rows and "state" in changes and changed.state in FINISHED:
                closed_pull = task.pull if cause == "pull_closed" else None
                _end_wait(
                    connection, task.id, now, changed.state, closed_pull, merged_into
                )
            connection.execute("COMMIT")
        return bool(rows)

    def timeline(self, id: int) -> list[Event]:
        if not -(2**63) <= id < 2**63:
            raise KeyError(id)
        with closing(self._connect()) as connection:
            events = _events(connection, id)
        if not events:
            self.get(id)
        return events

    def history(self, id: int) -> History:
        if not -(2**63) <= id < 2**63:
            raise KeyError(id)
        with closing(self._connect()) as connection:
            # One transaction, so that no save of the loop comes in between.
            connection.execute("BEGIN")
            found = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (id,)
            ).fetchone()
            if found is None:
                raise KeyError(id)
            events = _events(connection, id)
            rows = connection.execute(
                "SELECT task_id, step, artifact FROM runs"
                " WHERE task_id = ? ORDER BY rowid",
                (id,),
            ).fetchall()
        task = Task.model_validate(dict(found))
        return History(task, events, [_read_run(row) for row in rows])

    def runs(
        self, since: datetime, until: datetime, *, current_only: bool = False
    ) -> list[Run]:
        current = " AND discarded = 0" if current_only else ""
        rows = self._execute(
            "SELECT task_id, step, artifact FROM runs"
            f" WHERE started_at >= ? AND started_at < ?{current}"
            " ORDER BY started_at, run_id",
            (time_text(since), time_text(until)),
        )
        return [_read_run(row) for row in rows]

    def all_runs(self) -> list[Run]:
        rows = self._execute("SELECT task_id, step, artifact FROM runs ORDER BY rowid")
        return [_read_run(row) for row in rows]

    def task_runs(
        self, id: int, *steps: State, current_only: bool = False
    ) -> list[Run]:
        current = " AND discarded = 0" if current_only else ""
        rows = self._execute(
            "SELECT task_id, step, artifact FROM runs"
            f" WHERE task_id = ? AND step IN ({', '.join('?' for _ in steps)}){current}"
            " ORDER BY rowid",
            (id, *steps),
        )
        return [_read_run(row) for row in rows]

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, autocommit=True)
        connection.row_factory = sqlite3.Row
        return connection

    def _execute(self, sql: str, values: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        """Run one statement on its own connection.

        Each statement is a whole transaction, so no lock stays between calls.
        """
        with closing(self._connect()) as connection:
            return connection.execute(sql, values).fetchall()


class SavedTask(NamedTuple):
    """A task and its runs, all from one moment of the queue."""

    task: Task
    # In the order in which they were saved, with the discarded ones.
    runs: tuple[Run, ...]
    # The ids of the runs that are not discarded.
    current: frozenset[str]
    # The loop takes this task next, or works on it now.
    has_turn: bool = False
    # The runs of all tasks, in the order in which they were saved.
    all_runs: tuple[Artifact, ...] = ()
    # The timeline of the task.
    events: tuple[Event, ...] = ()


def read_saved_task(path: Path, id: int) -> SavedTask:
    """Read one task and change nothing. Unlike SqliteStore, this does not create or
    upgrade the queue.

    KeyError if there is no queue or no task with this number.
    """
    # SQLite cannot take a number outside this range.
    if not 1 <= id <= MAX_NUMBER or not path.exists():
        raise KeyError(id)
    # Not mode=ro: it cannot take back what a crashed writer left in its journal.
    uri = f"{path.absolute().as_uri()}?mode=rw"
    try:
        with closing(
            sqlite3.connect(uri, uri=True, timeout=30, autocommit=True)
        ) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            # One transaction, so that no save of the loop comes in between.
            connection.execute("BEGIN")
            found = _format(connection)
            if found is None:
                raise KeyError(id)
            if found > FORMAT:
                raise _newer(path, found)
            if found < FORMAT:
                raise _older(path)
            found_tasks = connection.execute("SELECT * FROM tasks").fetchall()
            rows = connection.execute(
                "SELECT task_id, step, discarded, artifact FROM runs ORDER BY rowid"
            ).fetchall()
            events = _events(connection, id)
    except sqlite3.Error as error:
        raise QueueError(f"cannot read the queue {path}: {error}") from error
    tasks = {row["id"]: Task.model_validate(dict(row)) for row in found_tasks}
    if id not in tasks:
        raise KeyError(id)
    all_runs = tuple(map(_read_run, rows))
    own = [
        (run, row["discarded"])
        for run, row in zip(all_runs, rows, strict=True)
        if run.task_id == id
    ]
    turn = whose_turn(tasks.values())
    return SavedTask(
        task=tasks[id],
        runs=tuple(run for run, _ in own),
        current=frozenset(run.artifact.task_id for run, gone in own if not gone),
        has_turn=turn is not None and turn.id == id,
        all_runs=tuple(run.artifact for run in all_runs),
        events=tuple(events),
    )


def _events(connection: sqlite3.Connection, task_id: int) -> list[Event]:
    """The timeline of a task in the order in which it was saved."""
    rows = connection.execute(
        "SELECT at, kind, step, cause, note, retry_at FROM timeline"
        " WHERE task_id = ? ORDER BY seq",
        (task_id,),
    ).fetchall()
    return [Event.model_validate(dict(row)) for row in rows]


def _older(path: Path) -> QueueError:
    return QueueError(
        f"the queue {path} has an older format and needs an upgrade. `show` changes "
        "nothing, so stop the loop and run `status`, which upgrades it."
    )


def _read_run(row: sqlite3.Row) -> Run:
    return Run(
        task_id=row["task_id"],
        step=row["step"],
        artifact=Artifact.model_validate_json(row["artifact"]),
    )


def _column_values(task: Task, names: Iterable[str]) -> dict[str, Any]:
    """The values of these fields as their columns store them."""
    values = {name: getattr(task, name) for name in names}
    for name in values.keys() & {"base_moves", "platform_commits"}:
        values[name] = json.dumps([item.model_dump() for item in getattr(task, name)])
    return values


def _saved_task(connection: sqlite3.Connection, id: int) -> Task:
    row = connection.execute("SELECT * FROM tasks WHERE id = ?", (id,)).fetchone()
    return Task.model_validate(dict(row))


def _kind(cause: Cause, state: State) -> Kind:
    if cause == "dispatched":
        return "work"
    if cause in ("limit", "failure", "questions"):
        return cause
    if cause in ("interrupted", "unrecorded"):
        return "unknown"
    if state in ("merged", "cancelled"):
        return "finished"
    if state == "waits_merge":
        return "manual_merge"
    if state == "needs_owner":
        return "blocked"
    return "queue"


def _record(
    connection: sqlite3.Connection,
    task_id: int,
    at: str,
    kind: Kind,
    step: State,
    cause: Cause,
    note: str | None = None,
    retry_at: str | None = None,
    result: bool = False,
) -> None:
    if not result:
        last = connection.execute(
            "SELECT kind, step FROM timeline WHERE task_id = ?"
            " ORDER BY seq DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        if last is not None and last["kind"] == "work":
            connection.execute(
                "INSERT INTO timeline (task_id, kind, step, cause)"
                " VALUES (?, 'unknown', ?, 'interrupted')",
                (task_id, last["step"]),
            )
    connection.execute(
        "INSERT INTO timeline (task_id, at, kind, step, cause, note, retry_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (task_id, at, kind, step, cause, note, retry_at),
    )


def _waits(connection: sqlite3.Connection, task_id: int) -> bool:
    """Is the last event the one of a wait of hold()? A real limit always has a
    time for a retry."""
    last = connection.execute(
        "SELECT cause, retry_at FROM timeline WHERE task_id = ?"
        " ORDER BY seq DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return last is not None and last["cause"] == "limit" and last["retry_at"] is None


def check_issue_number(issue: int) -> None:
    if not 1 <= issue <= MAX_NUMBER:
        raise ValueError(f"an issue number must be from 1 to {MAX_NUMBER}")


def _refuse_same_issue(connection: sqlite3.Connection, issue: int) -> None:
    rows = connection.execute(
        "SELECT id, state FROM tasks WHERE issue = ? ORDER BY id", (issue,)
    ).fetchall()
    ids = [str(row["id"]) for row in rows if row["state"] not in FINISHED]
    if not ids:
        return
    if len(ids) == 1:
        found = f"task {ids[0]} is not finished and closes"
    else:
        found = f"tasks {', '.join(ids)} are not finished and close"
    raise ValueError(f"{found} the issue #{issue} already")


def _unmerged(connection: sqlite3.Connection, earlier: int) -> int | None:
    """The task that a new one must wait for. None: it is merged already."""
    row = None
    # SQLite cannot take a number outside this range.
    if 1 <= earlier <= MAX_NUMBER:
        row = connection.execute(
            "SELECT state FROM tasks WHERE id = ?", (earlier,)
        ).fetchone()
    if row is None:
        raise ValueError(f"there is no task {earlier}, so no task can come after it")
    if row["state"] == "cancelled":
        raise ValueError(f"task {earlier} is cancelled, so no task can come after it")
    return None if row["state"] == "merged" else earlier


# A task that was cancelled while it waited must stay cancelled.
_STILL_WAITING = "WHERE waits_for = ? AND state = 'analyze'"


def _end_wait(
    connection: sqlite3.Connection,
    earlier: int,
    at: str,
    state: State,
    closed_pull: int | None,
    merged_into: str | None,
) -> None:
    """The earlier task is finished. Free the tasks that wait for it if its change
    is in the base branch, else give them to the maintainer."""
    if state == "merged" and merged_into is None:
        _release_waiting(connection, earlier, at)
        return
    _block_waiting(
        connection, earlier, at, owner_note(earlier, closed_pull, merged_into)
    )


def _release_waiting(connection: sqlite3.Connection, earlier: int, at: str) -> None:
    connection.execute(
        f"UPDATE tasks SET waits_for = NULL, updated_at = ? {_STILL_WAITING}",
        (at, earlier),
    )


def _block_waiting(
    connection: sqlite3.Connection, earlier: int, at: str, note: str
) -> None:
    """Give the tasks that wait for this one to the maintainer."""
    rows = connection.execute(
        "UPDATE tasks SET state = 'needs_owner', resume = 'analyze', note = ?,"
        f" waits_for = NULL, updated_at = ? {_STILL_WAITING} RETURNING id",
        (note, at, earlier),
    ).fetchall()
    for row in rows:
        _record(connection, row["id"], at, "blocked", "needs_owner", "blocked", note)


def whose_turn(tasks: Iterable[Task]) -> Task | None:
    """The choice of Store.current() among these tasks."""
    active = [task for task in tasks if task.state in ACTIVE and task.waits_for is None]
    return min(active, key=_turn, default=None)


def _turn(task: Task) -> tuple[int, int, int]:
    if task.fresh:
        return (2, 0, task.id)
    if task.waits_turn:
        assert task.return_order is not None
        return (1, task.return_order, task.id)
    return (0, 0, task.id)


def _format(connection: sqlite3.Connection) -> int | None:
    version, columns, runs, timeline = connection.execute(
        "SELECT (SELECT user_version FROM pragma_user_version),"
        " (SELECT group_concat(name) FROM pragma_table_info('tasks')),"
        " EXISTS(SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'runs'),"
        " EXISTS(SELECT 1 FROM sqlite_schema"
        " WHERE type = 'table' AND name = 'timeline')"
    ).fetchone()
    if version > 0:
        return int(version)
    if columns is None:
        return 0 if runs else None
    if runs:
        fields = set(columns.split(","))
        if Task.model_fields.keys() <= fields and timeline:
            return FORMAT
        later = {"platform_commits", "plan_ready", "spec_rounds", "design_rounds"}
        known = Task.model_fields.keys() - later
        if known <= fields and timeline:
            return 7
        if known - {"waits_for"} <= fields and timeline:
            return 6
        known -= {"allow_protected", "waits_for"}
        if known <= fields:
            return 4 if timeline else 3
        if known - {"resume"} <= fields:
            return 2
        if known - {"resume", "base_moves", "manual_merge"} <= fields:
            return 1
    return 0


def _save_copy(path: Path, found: int) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    copy = path.with_name(f"{path.stem}.format-{found}.{stamp}{path.suffix}")
    part = copy.with_name(f"{copy.name}.part")
    try:
        part.touch(mode=0o600, exist_ok=False)
        try:
            # A second connection can read while the first holds the write lock.
            with (
                closing(sqlite3.connect(path, timeout=30)) as source,
                closing(sqlite3.connect(part)) as target,
            ):
                source.backup(target)
            os.link(part, copy)
        finally:
            part.unlink(missing_ok=True)
    except (OSError, sqlite3.Error) as error:
        raise QueueError(
            f"could not save a copy of the queue at {copy}, so the queue is unchanged"
        ) from error
    return copy


def _newer(path: Path, found: int) -> QueueError:
    copies = sorted(path.parent.glob(f"{path.stem}.format-{FORMAT}.*{path.suffix}"))
    message = (
        f"the queue {path} is from a newer version of the platform"
        f" (format {found}, this version reads format {FORMAT})"
    )
    if copies:
        return QueueError(
            f"{message}, so update the platform or put back the copy {copies[-1]}."
        )
    return QueueError(
        f"{message}, and there is no copy for this version, so update the platform."
    )
