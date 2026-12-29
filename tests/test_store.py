"""The queue on a real SQLite file, with a clock that the test moves."""

import errno
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from commiteam.orchestrator import store as queue
from commiteam.orchestrator.__main__ import _retry
from commiteam.orchestrator.stats import row_lines, stat_rows
from commiteam.orchestrator.store import (
    FORMAT,
    LEGACY_NOTE,
    LOOP_LOCK,
    Event,
    OwnerFeedback,
    QueueError,
    Run,
    SqliteStore,
    State,
    time_text,
)
from commiteam.runner.artifact import Artifact, Usage
from commiteam.runner.config import load_config

START = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
CONFIG = Path(__file__).parent / "fixtures/config/config.yaml"
WORKFLOW = load_config(CONFIG).workflow


class Clock:
    def __init__(self) -> None:
        self.time = START

    def __call__(self) -> datetime:
        return self.time


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> SqliteStore:
    return SqliteStore(tmp_path / "queue.db", clock)


def artifact(run_id: str, started_at: datetime = START) -> Artifact:
    return Artifact(
        task_id=run_id,
        role="worker",
        base_ref="main",
        status="ok",
        branch=None,
        commits=[],
        changed_paths=[],
        summary="Done.",
        started_at=started_at,
        duration_s=1.5,
        peak_memory_mb=None,
    )


def test_new_queue_has_a_format_and_no_copy(store: SqliteStore) -> None:
    with closing(sqlite3.connect(store.path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (FORMAT,)
    assert list(store.path.parent.iterdir()) == [store.path]


def test_new_task(store: SqliteStore) -> None:
    task = store.get(store.add("Title", "Long\ntext"))
    assert (task.title, task.text) == ("Title", "Long\ntext")
    assert task.issue is None
    assert task.allow_protected is False
    assert task.owner_history == ()
    assert task.base_warning is None
    assert (task.state, task.attempt, task.not_before) == ("analyze", 0, None)
    assert (task.spec, task.design, task.fresh) == (None, None, True)
    assert task.created_at == task.updated_at == START
    assert task.created_at.utcoffset() == timedelta(0)
    assert store.timeline(task.id) == [
        Event(
            at=START,
            kind="queue",
            step="analyze",
            cause="added",
            note=None,
            retry_at=None,
        )
    ]


@pytest.mark.parametrize(
    ("title", "text"),
    [("", "text"), (" ", "text"), ("a\nb", "text"), ("a\n", "text"), ("a", " \n")],
)
def test_bad_task_is_refused(store: SqliteStore, title: str, text: str) -> None:
    with pytest.raises(ValueError):
        store.add(title, text)
    assert store.tasks() == []


@pytest.mark.parametrize("issue", [0, -1, 2**63])
def test_bad_issue_is_refused(store: SqliteStore, issue: int) -> None:
    with pytest.raises(ValueError, match="an issue number must be from 1 to"):
        store.add("Title", "Text", issue=issue)
    assert store.tasks() == []


def test_update_changes_only_given_columns(store: SqliteStore, clock: Clock) -> None:
    task = store.get(store.add("a", "a"))
    clock.time += timedelta(hours=1)
    local = datetime(2026, 12, 14, 15, 0, tzinfo=timezone(timedelta(hours=3)))
    assert store.update(task, note="limit", not_before=local)
    assert store.get(task.id) == task.model_copy(
        update={"note": "limit", "not_before": local, "updated_at": clock.time}
    )
    assert store.update(task, note=None, not_before=None)
    assert store.get(task.id).fresh


def test_send_back_does_not_queue_a_pull_closed_meanwhile(store: SqliteStore) -> None:
    id = store.add("Title", "Text")
    assert store.update(store.get(id), cause="blocked", state="needs_owner", pull=1)
    task = store.get(id)
    assert store.update(task, cause="pull_closed", pull=None, note="PR #1 was closed.")
    closed = store.get(id)
    history = store.timeline(id)
    assert not store.send_back(
        task,
        OwnerFeedback(text="Revise.", pull=1),
        cause="send_back",
        state="implement",
    )
    assert not store.update(
        task, cause="pull_closed", pull=None, note="PR #1 was closed."
    )
    assert store.get(id) == closed
    assert store.timeline(id) == history


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"stat": "check"}, TypeError),
        ({"id": 5}, TypeError),
        ({"issue": 9}, TypeError),
        ({"allow_protected": True}, TypeError),
        ({"updated_at": START}, TypeError),
        ({"state": "done"}, ValueError),
        ({"not_before": datetime(2026, 12, 14)}, ValueError),  # noqa: DTZ001
    ],
)
def test_wrong_update_is_an_error(
    store: SqliteStore, changes: dict[str, Any], error: type[Exception]
) -> None:
    task = store.get(store.add("a", "a"))
    with pytest.raises(error):
        store.update(task, add_feedback=None, **changes)
    assert store.get(task.id) == task


def test_format_five_queue_keeps_its_conflict(store: SqliteStore, clock: Clock) -> None:
    id = store.add("Saved task", "Text")
    assert store.update(
        store.get(id),
        state="implement",
        feedback="Resolve it.",
        branch="agent/sync-d",
        head_sha="d",
    )
    old = {
        "base": "main",
        "old_base": "a",
        "new_base": "b",
        "old_head": "c",
        "commit": "d",
        "conflicts": ["src/x.py"],
        "pull": None,
    }
    with closing(sqlite3.connect(store.path)) as connection:
        connection.execute("UPDATE tasks SET base_moves = ?", (json.dumps([old]),))
        connection.execute("PRAGMA user_version = 5")
        connection.commit()
    before = _snapshot(store.path)
    task = SqliteStore(store.path, clock).get(id)
    assert (task.title, task.text) == ("Saved task", "Text")
    assert (task.state, task.feedback) == ("implement", "Resolve it.")
    assert (task.branch, task.head_sha) == ("agent/sync-d", "d")
    (move,) = task.base_moves
    assert (move.commit, move.conflicts) == ("d", ("src/x.py",))
    assert (move.messages, move.resolution) == (None, None)
    [copy] = store.path.parent.glob("queue.format-5.*.db")
    assert _snapshot(copy) == before
    assert _snapshot(store.path)[1] == [(FORMAT,)]


@pytest.mark.parametrize("version", [0, 2])
def test_format_two_queue_gets_resume(store: SqliteStore, version: int) -> None:
    id = store.add("Saved task", "Text")
    assert store.update(store.get(id), state="needs_owner", note="Waiting.")
    with closing(sqlite3.connect(store.path)) as connection:
        connection.executescript(
            "DROP TABLE timeline;"
            "ALTER TABLE tasks DROP COLUMN resume;"
            "ALTER TABLE runs DROP COLUMN discarded;"
            f"PRAGMA user_version = {version};"
        )
    before = _snapshot(store.path)
    task = SqliteStore(store.path).get(id)
    assert (task.state, task.resume, task.note) == ("needs_owner", None, "Waiting.")
    [copy] = store.path.parent.glob("queue.format-2.*.db")
    assert _snapshot(copy) == before
    assert _snapshot(store.path)[1] == [(FORMAT,)]


@pytest.mark.parametrize("version", [0, 1])
def test_format_one_queue_gets_base_moves(store: SqliteStore, version: int) -> None:
    id = store.add("Saved task", "Text")
    assert store.update(store.get(id), state="waits_merge", pull=1, base_sha="a")
    with closing(sqlite3.connect(store.path)) as connection:
        connection.executescript(
            "DROP TABLE timeline;"
            "ALTER TABLE tasks DROP COLUMN base_moves;"
            "ALTER TABLE tasks DROP COLUMN manual_merge;"
            "ALTER TABLE tasks DROP COLUMN resume;"
            "ALTER TABLE runs DROP COLUMN discarded;"
            f"PRAGMA user_version = {version};"
        )
    task = SqliteStore(store.path).get(id)
    assert (task.state, task.pull, task.base_sha, task.base_moves) == (
        "waits_merge",
        1,
        "a",
        (),
    )
    [copy] = store.path.parent.glob("queue.format-1.*.db")
    with closing(sqlite3.connect(copy)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (version,)


def test_no_lock_stays_after_a_call(store: SqliteStore) -> None:
    store.add("a", "a")
    store.current()
    other = sqlite3.connect(store.path, timeout=0, autocommit=True)
    other.execute("BEGIN EXCLUSIVE")
    other.close()


def test_window_of_runs_has_no_end_point(store: SqliteStore) -> None:
    """The window is in a local zone. One run starts with no microseconds."""
    task = store.get(store.add("a", "a"))
    end = START + timedelta(days=7)
    tick = timedelta(microseconds=1)
    for run_id, moment in {
        "before": START - tick,
        "first": START,
        "second": START + tick,
        "last": end - tick,
        "after": end,
    }.items():
        assert store.update_with_run(task, artifact(run_id, moment))
    zone = timezone(timedelta(hours=-5))
    runs = store.runs(START.astimezone(zone), end.astimezone(zone))
    assert [run.artifact.task_id for run in runs] == ["first", "second", "last"]


def test_runs_of_a_task_keep_the_order_of_saving(store: SqliteStore) -> None:
    """The clock goes back, and one run is only history."""
    task, other = store.get(store.add("a", "a")), store.get(store.add("b", "b"))
    assert store.update_with_run(task, artifact("run-2"))
    assert store.update_with_run(other, artifact("run-3"))
    early = START - timedelta(days=1)
    assert store.update_with_run(task, artifact("run-1", early), state="design")
    refused = artifact("run-0", early)
    assert store.update_with_run(store.get(task.id), refused, discard_run=True)

    def ids(*steps: State, current_only: bool = False) -> list[str]:
        runs = store.task_runs(task.id, *steps, current_only=current_only)
        return [run.artifact.task_id for run in runs]

    assert ids("analyze", "design") == ["run-2", "run-1", "run-0"]
    assert ids("analyze", "design", current_only=True) == ["run-2", "run-1"]
    assert ids("design") == ["run-0"]


# The schema of the queue at commit 5df703b, before head_sha.
OLD_SCHEMA = """
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'analyze',
    attempt INTEGER NOT NULL DEFAULT 0,
    spec TEXT,
    design TEXT,
    branch TEXT,
    base_sha TEXT,
    feedback TEXT,
    pull INTEGER,
    note TEXT,
    not_before TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    task_id INTEGER NOT NULL,
    step TEXT NOT NULL,
    started_at TEXT NOT NULL,
    artifact TEXT NOT NULL
);
"""


@pytest.fixture
def old_queue(tmp_path: Path) -> Path:
    path = tmp_path / "queue.db"
    now = time_text(START)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.executescript(OLD_SCHEMA)
        for state, branch, pull in [
            ("analyze", None, None),
            ("implement", None, None),
            ("implement", "agent/1", None),
            ("publish", "agent/2", 7),
            ("waits_merge", "agent/3", 8),
        ]:
            connection.execute(
                "INSERT INTO tasks (title, text, state, branch, pull, created_at,"
                " updated_at) VALUES ('a', 'a', ?, ?, ?, ?, ?)",
                (state, branch, pull, now, now),
            )
        connection.execute(
            "INSERT INTO runs VALUES ('run-1', 1, 'analyze', ?, ?)",
            (now, artifact("run-1").model_dump_json()),
        )
    return path


def _snapshot(path: Path) -> tuple[list[tuple[object, ...]], ...]:
    with closing(sqlite3.connect(path)) as connection:
        return tuple(
            connection.execute(sql).fetchall()
            for sql in (
                "SELECT * FROM sqlite_master ORDER BY name",
                "PRAGMA user_version",
                "SELECT * FROM tasks ORDER BY id",
                "SELECT * FROM runs ORDER BY run_id",
            )
        )


@pytest.mark.parametrize("version", [0, 4])
def test_format_four_queue_gets_the_permission(
    store: SqliteStore, clock: Clock, version: int
) -> None:
    for state in ("analyze", "implement", "waits_merge"):
        assert store.update(store.get(store.add("Title", "Text")), state=state)
    tasks = store.tasks()
    timelines = [store.timeline(task.id) for task in tasks]
    with closing(sqlite3.connect(store.path)) as connection:
        connection.executescript(
            "ALTER TABLE tasks DROP COLUMN allow_protected;"
            f"PRAGMA user_version = {version};"
        )
    before = _snapshot(store.path)
    for _ in range(2):
        reopened = SqliteStore(store.path, clock)
        assert reopened.tasks() == tasks
        assert not any(task.allow_protected for task in tasks)
        # The known history stays, and no unknown event joins it.
        assert [reopened.timeline(task.id) for task in tasks] == timelines
    [copy] = store.path.parent.glob("queue.format-4.*.db")
    assert _snapshot(copy) == before
    assert _snapshot(store.path)[1] == [(FORMAT,)]
    new = reopened.add("New", "Text", allow_protected=True)
    assert reopened.get(new).allow_protected


@pytest.mark.parametrize("version", [0, 3])
def test_format_three_queue_gets_a_timeline(
    store: SqliteStore, clock: Clock, version: int
) -> None:
    store.add("Queued", "Text")
    waiting = store.add("Waiting", "Text")
    assert store.update(
        store.get(waiting), state="needs_owner", resume="analyze", note="Waiting."
    )
    finished = store.add("Finished", "Text")
    assert store.update_with_run(store.get(finished), artifact("run-1"), state="merged")
    tasks = store.tasks()
    until = START + timedelta(days=1)
    runs = store.runs(START, until)
    with closing(sqlite3.connect(store.path)) as connection:
        connection.executescript(
            f"DROP TABLE timeline; PRAGMA user_version = {version};"
        )
    before = _snapshot(store.path)

    reopened = SqliteStore(store.path, clock)
    assert reopened.tasks() == tasks
    assert reopened.runs(START, until) == runs
    [copy] = store.path.parent.glob("queue.format-3.*.db")
    assert _snapshot(copy) == before
    for task in tasks:
        assert reopened.timeline(task.id) == [
            Event(
                at=None,
                kind="unknown",
                step=task.state,
                cause="unrecorded",
                note=None,
                retry_at=None,
            )
        ]
    (unknown,) = reopened.timeline(waiting)
    clock.time += timedelta(minutes=5)
    _retry(CONFIG, reopened, WORKFLOW, waiting)
    for _ in range(2):
        assert SqliteStore(store.path, clock).timeline(waiting) == [
            unknown,
            Event(
                at=clock.time,
                kind="queue",
                step="analyze",
                cause="retry",
                note=None,
                retry_at=None,
            ),
        ]


def test_old_queue_is_upgraded(
    old_queue: Path, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    assert "retry" in LEGACY_NOTE and LEGACY_NOTE.isascii()
    before = _snapshot(old_queue)
    assert before[1] == [(0,)]
    for _ in range(2):
        store = SqliteStore(old_queue, clock)
        tasks = store.tasks()
        assert [(task.state, task.pull) for task in tasks] == [
            ("analyze", None),
            ("implement", None),
            ("needs_owner", None),
            ("needs_owner", 7),
            ("waits_merge", 8),
        ]
        assert tasks[2].note == tasks[3].note == LEGACY_NOTE
        assert all(task.head_sha is None for task in tasks)
        assert all(task.issue is None for task in tasks)
        assert all(task.allow_protected is False for task in tasks)
        assert all(task.owner_history == () for task in tasks)
        assert all(
            (task.owner_feedback, task.pull_branch, task.pull_head)
            == (None, None, None)
            for task in tasks
        )
        assert len(store.runs(START, START + timedelta(days=1))) == 1
    [copy] = old_queue.parent.glob("queue.format-0.*.db")
    assert str(copy) in caplog.text
    assert _snapshot(copy) == before
    assert _snapshot(old_queue)[1] == [(FORMAT,)]
    assert not list(old_queue.parent.glob("*.part"))
    current = store.current()
    assert current is not None and current.id == 2
    store.add("new", "new")


def test_upgrade_records_the_state_after_it(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "queue.db"
    now = time_text(START)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.executescript(OLD_SCHEMA)
        connection.executemany(
            "INSERT INTO tasks (title, text, state, branch, pull, not_before,"
            " created_at, updated_at) VALUES ('a', 'a', ?, ?, 7, ?, ?, ?)",
            [
                (state, branch, now, now, now)
                for state, branch in [
                    ("check", None),
                    ("review", None),
                    ("publish", None),
                    ("implement", "agent/1"),
                    ("implement", None),
                ]
            ],
        )
    stopped = ("needs_owner", LEGACY_NOTE, None, 7)
    for _ in range(2):
        store = SqliteStore(path, clock)
        tasks = store.tasks()
        assert [(t.state, t.note, t.not_before, t.pull) for t in tasks] == [
            *[stopped] * 4,
            ("implement", None, START, 7),
        ]
        for task in tasks:
            [event] = store.timeline(task.id)
            assert (event.kind, event.cause, event.step) == (
                "unknown",
                "unrecorded",
                task.state,
            )
    with closing(sqlite3.connect(path)) as connection:
        ids = connection.execute("SELECT task_id FROM timeline ORDER BY seq")
        assert [id for (id,) in ids] == [1, 2, 3, 4, 5]


# What the upgrade makes of OLD_SCHEMA. Added columns keep their places for good.
UPGRADED_SCHEMA = {
    "runs": """CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    task_id INTEGER NOT NULL,
    step TEXT NOT NULL,
    started_at TEXT NOT NULL,
    artifact TEXT NOT NULL
, discarded INTEGER NOT NULL DEFAULT 0)""",
    "sqlite_autoindex_runs_1": None,
    "tasks": """CREATE TABLE tasks (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'analyze',
    attempt INTEGER NOT NULL DEFAULT 0,
    spec TEXT,
    design TEXT,
    branch TEXT,
    base_sha TEXT,
    feedback TEXT,
    pull INTEGER,
    note TEXT,
    not_before TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
, head_sha TEXT, owner_feedback TEXT, pull_branch TEXT, pull_head TEXT, """
    """base_warning TEXT, resume TEXT, issue INTEGER, return_order INTEGER, """
    """owner_history TEXT NOT NULL DEFAULT '[]', """
    """base_moves TEXT NOT NULL DEFAULT '[]', """
    """manual_merge INTEGER NOT NULL DEFAULT 0, """
    """allow_protected INTEGER NOT NULL DEFAULT 0, waits_for INTEGER, """
    """platform_commits TEXT NOT NULL DEFAULT '[]', """
    """plan_ready INTEGER NOT NULL DEFAULT 0, """
    """spec_rounds INTEGER NOT NULL DEFAULT 0, """
    """design_rounds INTEGER NOT NULL DEFAULT 0)""",
    "timeline": """CREATE TABLE timeline (
    seq INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL,
    at TEXT,
    kind TEXT NOT NULL,
    step TEXT NOT NULL,
    cause TEXT NOT NULL,
    note TEXT,
    retry_at TEXT
)""",
    "timeline_task": "CREATE INDEX timeline_task ON timeline (task_id, seq)",
}


def test_upgraded_queue_has_the_same_schema(old_queue: Path) -> None:
    SqliteStore(old_queue)
    with closing(sqlite3.connect(old_queue)) as connection:
        found = connection.execute("SELECT name, sql FROM sqlite_schema")
        assert dict(found) == UPGRADED_SCHEMA


def test_copy_failure_leaves_old_queue_unchanged(
    old_queue: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _snapshot(old_queue)
    lock = old_queue.with_name(LOOP_LOCK)
    lock.touch()

    def no_space(source: Path, target: Path) -> None:
        raise OSError(errno.ENOSPC, "no space left")

    with monkeypatch.context() as patch:
        patch.setattr("commiteam.orchestrator.store.os.link", no_space)
        with pytest.raises(QueueError, match=r"could not save a copy.*unchanged"):
            SqliteStore(old_queue)

    assert _snapshot(old_queue) == before
    assert set(old_queue.parent.iterdir()) == {old_queue, lock}
    assert SqliteStore(old_queue).get(3).state == "needs_owner"


def test_failed_upgrade_leaves_old_queue_and_copy_usable(
    old_queue: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _snapshot(old_queue)
    upgrade = queue._upgrade

    def fail_after_upgrade(connection: sqlite3.Connection) -> None:
        upgrade(connection)
        task = connection.execute("SELECT state FROM tasks WHERE id = 3").fetchone()
        assert task["state"] == "needs_owner"
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(queue, "_upgrade", fail_after_upgrade)
        with pytest.raises(QueueError, match=r"could not upgrade.*unchanged") as error:
            SqliteStore(old_queue)

    [copy] = old_queue.parent.glob("queue.format-0.*.db")
    assert str(copy) in str(error.value)
    assert _snapshot(old_queue) == _snapshot(copy) == before
    assert SqliteStore(old_queue).get(3).state == "needs_owner"
    assert len(list(old_queue.parent.glob("queue.format-0.*.db"))) == 2
    assert _snapshot(copy) == before
    assert not list(old_queue.parent.glob("*.part"))


def test_unversioned_queue_missing_runs_is_upgraded(store: SqliteStore) -> None:
    id = store.add("Title", "Text")
    with closing(sqlite3.connect(store.path, autocommit=True)) as connection:
        connection.executescript(
            "DROP TABLE timeline; DROP TABLE runs; PRAGMA user_version = 0;"
        )

    reopened = SqliteStore(store.path)
    assert reopened.get(id) == store.get(id)
    assert reopened.runs(START, START + timedelta(days=1)) == []
    [copy] = store.path.parent.glob("queue.format-0.*.db")
    with closing(sqlite3.connect(copy)) as connection:
        assert connection.execute("SELECT name FROM sqlite_master").fetchall() == [
            ("tasks",)
        ]


def test_queue_with_saved_heads_is_upgraded(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "queue.db"
    now = time_text(START)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.executescript(OLD_SCHEMA)
        connection.execute("ALTER TABLE tasks ADD COLUMN head_sha TEXT")
        connection.execute(
            "INSERT INTO tasks (title, text, state, branch, head_sha, pull, created_at,"
            " updated_at) VALUES ('a', 'a', 'waits_merge', 'agent/1', 'abc', 7, ?, ?)",
            (now, now),
        )
    store = SqliteStore(path, clock)
    task = store.get(1)
    assert (task.state, task.branch, task.head_sha, task.pull) == (
        "waits_merge",
        "agent/1",
        "abc",
        7,
    )
    assert (task.owner_feedback, task.pull_branch, task.pull_head) == (None, None, None)
    assert store.update(
        task, owner_feedback="Please revise.", pull_branch="agent/1", pull_head="abc"
    )
    saved = store.get(1)
    assert SqliteStore(path, clock).get(1) == saved


def test_previous_queue_gets_the_issue_column(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "queue.db"
    now = time_text(START)
    review = artifact("run-1")
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.executescript(OLD_SCHEMA)
        for column in ("head_sha", "owner_feedback", "pull_branch", "pull_head"):
            connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT")
        connection.execute(
            "INSERT INTO tasks (title, text, state, branch, head_sha, pull,"
            " owner_feedback, pull_branch, pull_head, created_at, updated_at)"
            " VALUES ('Title', 'Text', 'waits_merge', 'agent/2', 'def', 7,"
            " 'Please revise.', 'agent/1', 'abc', ?, ?)",
            (now, now),
        )
        connection.execute(
            "INSERT INTO runs VALUES ('run-1', 1, 'review', ?, ?)",
            (now, review.model_dump_json()),
        )

    for _ in range(2):
        store = SqliteStore(path, clock)
        [task] = store.tasks()
        assert task.issue is None
        assert task.base_warning is None
        assert (task.id, task.title, task.text) == (1, "Title", "Text")
        assert (task.state, task.branch, task.head_sha, task.pull) == (
            "waits_merge",
            "agent/2",
            "def",
            7,
        )
        assert (task.owner_feedback, task.pull_branch, task.pull_head) == (
            "Please revise.",
            "agent/1",
            "abc",
        )
        assert task.owner_history == (OwnerFeedback(text="Please revise.", pull=7),)
        assert task.created_at == task.updated_at == START
        [run] = store.runs(START, START + timedelta(days=1))
        assert (run.task_id, run.step, run.artifact) == (1, "review", review)
    with closing(sqlite3.connect(path)) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(tasks)")]
        assert columns.count("issue") == 1
        assert columns.count("base_warning") == 1
    assert store.get(store.add("New", "Text", issue=9)).issue == 9


def test_previous_queue_keeps_started_revisions(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "queue.db"
    now = time_text(START)
    reset = START + timedelta(hours=1)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.executescript(OLD_SCHEMA)
        for column in ("head_sha", "owner_feedback", "pull_branch", "pull_head"):
            connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT")
        connection.execute("ALTER TABLE tasks ADD COLUMN issue INTEGER")
        connection.executemany(
            "INSERT INTO tasks (title, text, state, pull, owner_feedback, not_before,"
            " branch, head_sha, pull_branch, pull_head, created_at, updated_at)"
            " VALUES ('Title', 'Text', ?, ?, ?, ?, ?, 'abc', ?, 'abc', ?, ?)",
            [
                (
                    "implement",
                    7,
                    "Revise.",
                    time_text(reset),
                    "agent/1",
                    "agent/1",
                    now,
                    now,
                ),
                ("implement", 8, "Revise.", None, "agent/2", "agent/2", now, now),
                ("waits_merge", 9, None, None, "agent/3", None, now, now),
            ],
        )

    for _ in range(2):
        store = SqliteStore(path, clock)
        first, second, third = store.tasks()
        assert [
            (task.state, task.pull, task.not_before) for task in (first, second, third)
        ] == [
            ("implement", 7, reset),
            ("implement", 8, None),
            ("waits_merge", 9, None),
        ]
        assert (first.pull_branch, first.pull_head) == ("agent/1", "abc")
        assert (second.pull_branch, second.pull_head) == ("agent/2", "abc")
        assert first.owner_history == (OwnerFeedback(text="Revise.", pull=7),)
        assert second.owner_history == (OwnerFeedback(text="Revise.", pull=8),)
        assert third.owner_history == ()
        assert all(task.return_order is None for task in (first, second, third))
        assert store.current() == first
    with closing(sqlite3.connect(path)) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(tasks)")]
        assert columns.count("return_order") == 1


def test_old_queue_feedback_becomes_the_first_round(
    tmp_path: Path, clock: Clock
) -> None:
    path = tmp_path / "queue.db"
    now = time_text(START)
    review = artifact("run-1")
    legacy_text = (
        "Task text.\n\n> Which zero?\n\nAnswer of the maintainer:\n\nAll zeroes."
    )
    feedback = "Revise.\nKeep it."
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.executescript(OLD_SCHEMA)
        for column in ("head_sha", "owner_feedback", "pull_branch", "pull_head"):
            connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT")
        for column in ("issue", "return_order"):
            connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} INTEGER")
        connection.executemany(
            "INSERT INTO tasks (title, text, state, pull, owner_feedback, return_order,"
            " branch, head_sha, pull_branch, pull_head, issue, created_at, updated_at)"
            " VALUES ('Title', ?, ?, ?, ?, ?,"
            " 'agent/1', 'def', 'agent/pr', 'abc', 9, ?, ?)",
            [
                (legacy_text, "implement", 7, feedback, 2, now, now),
                ("Text", "needs_owner", None, "Keep going.", None, now, now),
                ("Text", "waits_merge", 8, None, None, now, now),
            ],
        )
        connection.execute(
            "INSERT INTO runs VALUES ('run-1', 1, 'review', ?, ?)",
            (now, review.model_dump_json()),
        )
        old_columns = [row[1] for row in connection.execute("PRAGMA table_info(tasks)")]
        before = connection.execute("SELECT * FROM tasks ORDER BY id").fetchall()

    for _ in range(2):
        store = SqliteStore(path, clock)
        first, closed, other = store.tasks()
        assert first.owner_history == (OwnerFeedback(text=feedback, pull=7),)
        assert closed.owner_history == (OwnerFeedback(text="Keep going."),)
        assert other.owner_history == ()
        assert first.text == legacy_text and store.current() == first
        assert store.runs(START, START + timedelta(days=1)) == [
            Run(task_id=1, step="review", artifact=review)
        ]
    with closing(sqlite3.connect(path)) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(tasks)")]
        assert columns.count("owner_history") == 1
        assert (
            connection.execute(
                f"SELECT {', '.join(old_columns)} FROM tasks ORDER BY id"
            ).fetchall()
            == before
        )


def test_cancel_moves_the_waiting_tasks_to_the_owner(store: SqliteStore) -> None:
    first = store.add("First", "Text")
    later = store.add("Later", "Text", after=first)
    also = store.add("Also", "Text", after=first)
    further = store.add("Further", "Text", after=later)
    ended = store.add("Ended", "Text", after=first)
    assert store.update(store.get(ended), cause="cancelled", state="cancelled")
    ended_task = store.get(ended)

    assert store.update(store.get(first), cause="cancelled", state="cancelled")

    for id in (later, also):
        task = store.get(id)
        assert (task.state, task.resume, task.waits_for) == (
            "needs_owner",
            "analyze",
            None,
        )
        assert task.note is not None and f"Task {first} was cancelled" in task.note
        blocked = store.timeline(id)[-1]
        assert len(store.timeline(id)) == 2
        assert (blocked.kind, blocked.cause, blocked.note) == (
            "blocked",
            "blocked",
            task.note,
        )
    assert (store.get(further).state, store.get(further).waits_for) == (
        "analyze",
        later,
    )
    assert store.get(ended) == ended_task

    # A second look at the end of the first task changes nothing.
    tasks = store.tasks()
    timeline = store.timeline(later)
    assert store.update(store.get(first), cause="pull_closed", state="cancelled")
    assert store.tasks()[1:] == tasks[1:]
    assert store.timeline(later) == timeline


@pytest.mark.parametrize("state", ["merged", "cancelled"])
def test_failure_keeps_both_tasks_unchanged(store: SqliteStore, state: State) -> None:
    first = store.add("First", "Text")
    store.add("Later", "Text", after=first)
    tasks = store.tasks()
    with closing(sqlite3.connect(store.path, autocommit=True)) as connection:
        connection.execute(
            "CREATE TRIGGER crash BEFORE UPDATE ON tasks WHEN OLD.waits_for = 1 "
            "BEGIN SELECT RAISE(ABORT, 'crash'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="crash"):
        store.update(tasks[0], state=state)
    assert store.tasks() == tasks


@pytest.mark.parametrize("version", [0, 6])
def test_format_six_queue_gets_the_order(
    store: SqliteStore, clock: Clock, version: int
) -> None:
    for state in ("analyze", "implement", "waits_merge"):
        assert store.update(store.get(store.add("Title", "Text")), state=state)
    tasks = store.tasks()
    timelines = [store.timeline(task.id) for task in tasks]
    with closing(sqlite3.connect(store.path)) as connection:
        connection.executescript(
            f"ALTER TABLE tasks DROP COLUMN waits_for;PRAGMA user_version = {version};"
        )
    before = _snapshot(store.path)
    for _ in range(2):
        reopened = SqliteStore(store.path, clock)
        assert reopened.tasks() == tasks
        assert [reopened.timeline(task.id) for task in tasks] == timelines
    [copy] = store.path.parent.glob("queue.format-6.*.db")
    assert _snapshot(copy) == before
    assert _snapshot(store.path)[1] == [(FORMAT,)]
    new = reopened.add("New", "Text", after=3)
    assert reopened.get(new).waits_for == 3


@pytest.mark.parametrize("version", [0, 7])
def test_format_seven_queue_gets_the_platform_commits(
    store: SqliteStore, clock: Clock, version: int
) -> None:
    for state in ("analyze", "implement", "waits_merge"):
        assert store.update(store.get(store.add("Title", "Text")), state=state)
    tasks = store.tasks()
    with closing(sqlite3.connect(store.path)) as connection:
        connection.executescript(
            "ALTER TABLE tasks DROP COLUMN platform_commits;"
            f"PRAGMA user_version = {version};"
        )
    before = _snapshot(store.path)
    for _ in range(2):
        reopened = SqliteStore(store.path, clock)
        assert reopened.tasks() == tasks
    assert all(task.platform_commits == () for task in tasks)
    [copy] = store.path.parent.glob("queue.format-7.*.db")
    assert _snapshot(copy) == before
    assert _snapshot(store.path)[1] == [(FORMAT,)]


def test_format_eight_queue_keeps_its_runs(store: SqliteStore, clock: Clock) -> None:
    for state in ("analyze", "implement", "waits_merge"):
        assert store.update(store.get(store.add("Title", "Text")), state=state)
    used = Usage(
        cost_usd=0.5,
        input_tokens=1,
        output_tokens=2,
        limits={"five_hour": 0.48},
    )
    for number, discard in ((1, True), (2, False)):
        run = artifact(f"run-{number}").model_copy(update={"usage": used})
        assert store.update_with_run(store.get(number), run, discard_run=discard)
    tasks, runs = store.tasks(), store.all_runs()
    timelines = [store.timeline(task.id) for task in tasks]
    with closing(sqlite3.connect(store.path)) as connection:
        # As the old version wrote the records, without the new field.
        connection.executescript(
            "UPDATE runs SET artifact ="
            " json_remove(artifact, '$.usage.limit_resets');"
            "PRAGMA user_version = 8;"
        )
    before = _snapshot(store.path)

    for _ in range(2):
        reopened = SqliteStore(store.path, clock)
        assert reopened.tasks() == tasks
        assert [reopened.timeline(task.id) for task in tasks] == timelines
        assert reopened.all_runs() == runs

    [copy] = store.path.parent.glob("queue.format-8.*.db")
    assert _snapshot(copy) == before
    schema, version, *rows = _snapshot(store.path)
    assert version == [(FORMAT,)]
    assert [schema, *rows] == [before[0], *before[2:]]


def test_queue_from_before_the_corrections_keeps_its_feedback(
    store: SqliteStore, clock: Clock
) -> None:
    store.add("Title", "Text")
    assert store.update(store.get(1), state="needs_owner")
    assert store.send_back(store.get(1), OwnerFeedback(text="Do it again."))
    tasks = store.tasks()
    with closing(sqlite3.connect(store.path, autocommit=True)) as connection:
        # As the old version wrote the feedback, without the new field.
        connection.executescript(
            "UPDATE tasks SET owner_history ="
            " json_remove(owner_history, '$[0].corrects');"
            "PRAGMA user_version = 11;"
        )
    before = _snapshot(store.path)

    for _ in range(2):
        reopened = SqliteStore(store.path, clock)
        assert reopened.tasks() == tasks

    # An old version cannot read the new field, so the format tells it to stop.
    [copy] = store.path.parent.glob("queue.format-11.*.db")
    assert _snapshot(copy) == before
    assert _snapshot(store.path)[1] == [(FORMAT,)]
    assert FORMAT > 11


def test_stop_of_a_queue_from_before_the_approval_cannot_be_approved(
    store: SqliteStore, clock: Clock
) -> None:
    store.add("Title", "Text")
    # Saved like a failed correction: a design at a stop of its own step.
    assert store.update_with_run(
        store.get(1),
        artifact("run-1"),
        state="needs_owner",
        resume="design",
        design="Change a.py.",
    )
    tasks, runs, timeline = store.tasks(), store.all_runs(), store.timeline(1)
    with closing(sqlite3.connect(store.path, autocommit=True)) as connection:
        connection.executescript(
            "ALTER TABLE tasks DROP COLUMN plan_ready; PRAGMA user_version = 12;"
        )
    before = _snapshot(store.path)

    reopened = SqliteStore(store.path, clock)

    assert (reopened.tasks(), reopened.all_runs()) == (tasks, runs)
    assert reopened.timeline(1) == timeline
    assert not reopened.get(1).waits_approval
    [copy] = store.path.parent.glob("queue.format-12.*.db")
    assert _snapshot(copy) == before
    assert _snapshot(store.path)[1] == [(FORMAT,)]


def test_queue_from_before_the_done_rounds_keeps_tasks_and_runs(
    store: SqliteStore, clock: Clock
) -> None:
    store.add("Title", "Text")
    assert store.update(store.get(1), state="needs_owner")
    comment = OwnerFeedback(text="Use b.py.", corrects="design")
    assert store.send_back(store.get(1), comment, state="design")
    assert store.update_with_run(
        store.get(1), artifact("run-1"), state="implement", design="Change b.py."
    )
    tasks, runs, timeline = store.tasks(), store.all_runs(), store.timeline(1)
    with closing(sqlite3.connect(store.path, autocommit=True)) as connection:
        connection.executescript(
            "ALTER TABLE tasks DROP COLUMN design_rounds;"
            "ALTER TABLE tasks DROP COLUMN spec_rounds;"
            "PRAGMA user_version = 13;"
        )
    before = _snapshot(store.path)

    reopened = SqliteStore(store.path, clock)

    assert (reopened.tasks(), reopened.all_runs()) == (tasks, runs)
    assert reopened.timeline(1) == timeline
    assert (reopened.get(1).spec_rounds, reopened.get(1).design_rounds) == (0, 0)
    [copy] = store.path.parent.glob("queue.format-13.*.db")
    assert _snapshot(copy) == before
    assert _snapshot(store.path)[1] == [(FORMAT,)]


@pytest.mark.parametrize(
    ("dropped", "found"),
    [(("platform_commits",), 7), (("platform_commits", "waits_for"), 6)],
)
def test_unversioned_queue_without_the_plan_mark_is_recognized(
    store: SqliteStore, clock: Clock, dropped: tuple[str, ...], found: int
) -> None:
    store.add("Title", "Text")
    with closing(sqlite3.connect(store.path, autocommit=True)) as connection:
        for column in ("design_rounds", "spec_rounds", "plan_ready", *dropped):
            connection.execute(f"ALTER TABLE tasks DROP COLUMN {column}")
        connection.execute("PRAGMA user_version = 0")

    SqliteStore(store.path, clock)

    assert len(list(store.path.parent.glob(f"queue.format-{found}.*.db"))) == 1


def test_queue_from_before_the_cpu_times_keeps_its_runs(
    store: SqliteStore, clock: Clock
) -> None:
    for state in ("analyze", "implement", "waits_merge"):
        assert store.update(store.get(store.add("Title", "Text")), state=state)
    assert store.send_back(store.get(2), OwnerFeedback(text="Do it again."))
    for number, discard in ((1, True), (2, False)):
        run = artifact(f"run-{number}").model_copy(update={"peak_memory_mb": 600})
        assert store.update_with_run(store.get(number), run, discard_run=discard)
    tasks, runs = store.tasks(), store.all_runs()
    timelines = [store.timeline(task.id) for task in tasks]
    with closing(sqlite3.connect(store.path, autocommit=True)) as connection:
        # As the old version wrote the records, without the new fields.
        connection.executescript(
            "UPDATE runs SET artifact ="
            " json_remove(artifact, '$.cpu_time_us', '$.cpu_wait_us');"
            "PRAGMA user_version = 9;"
        )
    before = _snapshot(store.path)

    for _ in range(2):
        reopened = SqliteStore(store.path, clock)
        assert reopened.tasks() == tasks
        assert [reopened.timeline(task.id) for task in tasks] == timelines
        assert reopened.all_runs() == runs

    [copy] = store.path.parent.glob("queue.format-9.*.db")
    assert _snapshot(copy) == before
    _, found, _, run_rows = _snapshot(store.path)
    assert found == [(FORMAT,)]
    assert run_rows == before[3]

    new = artifact("run-3").model_copy(
        update={"peak_memory_mb": 800, "cpu_time_us": 3_000_000, "cpu_wait_us": 0}
    )
    assert reopened.update_with_run(reopened.get(3), new)
    assert reopened.all_runs()[-1].artifact == new
    (line,) = row_lines(stat_rows(reopened.all_runs(), None))
    assert (
        "memory peak: median 600 MB, highest 800 MB (known for 3 of 3 runs); "
        "average CPUs: median 2.00, highest 2.00 (known for 1 of 3 runs); "
        "time with a wait for a CPU: median 0.0%, highest 0.0% (known for 1 of 3 runs)"
    ) in line
