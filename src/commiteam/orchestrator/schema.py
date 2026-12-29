"""The tables of the queue, and the way from an older queue to them."""

import sqlite3
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    issue INTEGER,
    state TEXT NOT NULL DEFAULT 'analyze',
    resume TEXT,
    attempt INTEGER NOT NULL DEFAULT 0,
    spec TEXT,
    design TEXT,
    branch TEXT,
    head_sha TEXT,
    base_sha TEXT,
    base_moves TEXT NOT NULL DEFAULT '[]',
    feedback TEXT,
    pull INTEGER,
    owner_feedback TEXT,
    owner_history TEXT NOT NULL DEFAULT '[]',
    allow_protected INTEGER NOT NULL DEFAULT 0,
    pull_branch TEXT,
    pull_head TEXT,
    manual_merge INTEGER NOT NULL DEFAULT 0,
    return_order INTEGER,
    note TEXT,
    base_warning TEXT,
    not_before TEXT,
    waits_for INTEGER,
    platform_commits TEXT NOT NULL DEFAULT '[]',
    plan_ready INTEGER NOT NULL DEFAULT 0,
    spec_rounds INTEGER NOT NULL DEFAULT 0,
    design_rounds INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    task_id INTEGER NOT NULL,
    step TEXT NOT NULL,
    started_at TEXT NOT NULL,
    discarded INTEGER NOT NULL DEFAULT 0,
    artifact TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS timeline (
    seq INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL,
    at TEXT,
    kind TEXT NOT NULL,
    step TEXT NOT NULL,
    cause TEXT NOT NULL,
    note TEXT,
    retry_at TEXT
);
CREATE INDEX IF NOT EXISTS timeline_task ON timeline (task_id, seq);
"""

# Tasks of an older queue that were started without a saved commit.
LEGACY_NOTE = (
    "A task from an older version of the platform: "
    "it is unknown which commit was checked. Start it again with retry and --from."
)


@dataclass(frozen=True)
class AddedColumn:
    """A column that an older queue can miss."""

    table: str
    name: str
    definition: str
    # Runs with these values, only right after the column was added.
    fill: str | None = None
    values: tuple[str, ...] = ()


# The order sets the places of the columns in an upgraded queue, so add at the end.
ADDED_COLUMNS = (
    # Their checks and reviews cannot be tied to a commit. The PR number stays.
    AddedColumn(
        "tasks",
        "head_sha",
        "TEXT",
        fill=(
            "UPDATE tasks SET state = 'needs_owner', note = ?, not_before = NULL"
            " WHERE state IN ('check', 'review', 'publish')"
            " OR (state = 'implement' AND branch IS NOT NULL)"
        ),
        values=(LEGACY_NOTE,),
    ),
    AddedColumn("tasks", "owner_feedback", "TEXT"),
    AddedColumn("tasks", "pull_branch", "TEXT"),
    AddedColumn("tasks", "pull_head", "TEXT"),
    AddedColumn("tasks", "base_warning", "TEXT"),
    AddedColumn("tasks", "resume", "TEXT"),
    AddedColumn("runs", "discarded", "INTEGER NOT NULL DEFAULT 0"),
    AddedColumn("tasks", "issue", "INTEGER"),
    AddedColumn("tasks", "return_order", "INTEGER"),
    AddedColumn(
        "tasks",
        "owner_history",
        "TEXT NOT NULL DEFAULT '[]'",
        fill=(
            "UPDATE tasks SET owner_history ="
            " json_array(json_object('text', owner_feedback,"
            " 'pull', pull, 'note', NULL))"
            " WHERE owner_feedback IS NOT NULL"
        ),
    ),
    AddedColumn("tasks", "base_moves", "TEXT NOT NULL DEFAULT '[]'"),
    AddedColumn("tasks", "manual_merge", "INTEGER NOT NULL DEFAULT 0"),
    AddedColumn("tasks", "allow_protected", "INTEGER NOT NULL DEFAULT 0"),
    AddedColumn("tasks", "waits_for", "INTEGER"),
    AddedColumn("tasks", "platform_commits", "TEXT NOT NULL DEFAULT '[]'"),
    # 0: no stop of an older queue can be approved.
    AddedColumn("tasks", "plan_ready", "INTEGER NOT NULL DEFAULT 0"),
    # 0: the corrections of an older queue do not count as done.
    AddedColumn("tasks", "spec_rounds", "INTEGER NOT NULL DEFAULT 0"),
    AddedColumn("tasks", "design_rounds", "INTEGER NOT NULL DEFAULT 0"),
)


def upgrade(connection: sqlite3.Connection) -> None:
    """Bring an older queue to this schema inside the upgrade transaction."""
    # Only a queue without a timeline has tasks with an unknown past.
    timeline = _columns(connection, "timeline")
    connection.executescript(SCHEMA)
    for column in ADDED_COLUMNS:
        if column.name in _columns(connection, column.table):
            continue
        connection.execute(
            f"ALTER TABLE {column.table} ADD COLUMN {column.name} {column.definition}"
        )
        if column.fill is not None:
            connection.execute(column.fill, column.values)
    if not timeline:
        connection.execute(
            "INSERT INTO timeline (task_id, kind, step, cause)"
            " SELECT id, 'unknown', state, 'unrecorded' FROM tasks ORDER BY id"
        )


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    """The names of the columns. A table that does not exist has none."""
    return {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
