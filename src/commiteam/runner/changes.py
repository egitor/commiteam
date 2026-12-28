"""Check on the host which files an agent changed. This does not trust the sandbox."""

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from commiteam.runner.process import call, call_bytes
from commiteam.runner.roles import Role
from commiteam.runner.zones import Zone, Zones

# A symlink or a submodule could lead out of the write zone, so only plain files pass.
# 000000 means that the file does not exist on this side of the change.
ABSENT = "000000"
PLAIN_MODES = {"100644", "100755", ABSENT}
# An append-only file is plain text, never a program.
APPEND_MODE = "100644"
# Names as git stores them, and both sides of a rename. Without the last option a
# line in .gitmodules hides a submodule.
DIFF_TREE = (
    *("diff-tree", "-r", "-z", "--no-renames", "--no-commit-id"),
    "--ignore-submodules=none",
)


@dataclass(frozen=True)
class Change:
    """One changed file of one diff."""

    path: str
    is_utf8: bool
    old_mode: str
    new_mode: str
    old_sha: str
    new_sha: str


def check_changes(
    repo: Path, commits: list[str], role: Role, zones: Zones, allow_protected: bool
) -> tuple[list[str], list[str]]:
    """Return all changed paths and the reasons to reject them.

    Every commit is checked, not only the final difference. A forbidden change that
    a later commit takes back is still a forbidden change. The same holds for the
    size: a file that a later commit deletes stays in the history.

    The size is counted before any file is read. After the run goes over its limit,
    no file is read: it is rejected anyway, and a file can have any size.
    """
    diffs = [("-m", "--root", commit) for commit in commits]
    return _check(repo, diffs, role, zones, allow_protected, set())


def check_carried(
    repo: Path,
    base: str,
    tree: str,
    conflicts: tuple[str, ...],
    role: Role,
    zones: Zones,
    allow_protected: bool,
    known: set[str],
) -> list[str]:
    """The reasons to reject the work of a role after a merge with a newer base.

    The base can move a file, and then git puts the work into the new path. So the
    result must follow the same rules as a commit of the role on the new base. Only
    the size does not count again: it is a limit for one run.

    The zones could change since the runs, so they do not count for the known paths.
    But in a conflicting path the role must be able to commit a resolution.
    """
    no_limit = role.model_copy(update={"max_added_kb": None})
    diff = [(base, tree)]
    problems = set(_check(repo, diff, no_limit, zones, allow_protected, known)[1])
    for path in conflicts:
        if problem := _path_problem(path, role, zones, allow_protected):
            problems.add(f"{path}: {problem}")
        elif _matches(path, role.append):
            # To take out a marker is to change an old line.
            problems.add(f"{path}: a conflict in an append-only file")
    return sorted(problems)


def _check(
    repo: Path,
    diffs: Sequence[tuple[str, ...]],
    role: Role,
    zones: Zones,
    allow_protected: bool,
    known: set[str],
) -> tuple[list[str], list[str]]:
    paths: set[str] = set()
    problems: set[str] = set()
    limit = role.max_added_kb
    added = 0
    # A merge shows again the versions that its parents brought. They count once.
    counted: set[tuple[str, str]] = set()
    for change in _changes(repo, diffs):
        path = change.path
        paths.add(path)
        problems.update(_name_problems(change, role, zones, allow_protected, known))
        append = _matches(path, role.append)
        if problem := _mode_problem(change, append):
            problems.add(f"{path}: {problem}")
            continue
        if change.new_mode == ABSENT or (limit is None and not append):
            continue
        size = _added_size(repo, change, append)
        if (path, change.new_sha) not in counted:
            counted.add((path, change.new_sha))
            added += size
        if append and _limit_problem(added, limit) is None:
            old = b"" if change.old_mode == ABSENT else _blob(repo, change.old_sha)
            if problem := _append_problem(old, _blob(repo, change.new_sha)):
                problems.add(f"{path}: {problem}")
    if problem := _limit_problem(added, limit):
        problems.add(problem)
    return sorted(paths), sorted(problems)


def _changes(repo: Path, diffs: Sequence[tuple[str, ...]]) -> Iterator[Change]:
    for diff in diffs:
        # Bytes: call() would change line ends and bad UTF-8, so two names could
        # become one.
        raw = call_bytes(
            *("git", "-C", str(repo), *DIFF_TREE),
            *("--raw", "--no-abbrev", *diff, "--"),
        )
        yield from _parse(raw)


def _parse(raw: bytes) -> list[Change]:
    """Read the output of `diff-tree --raw -z`: for each file its modes and shas,
    then its name."""
    fields = raw.split(b"\0")[:-1]
    pairs = zip(fields[::2], fields[1::2], strict=True)
    return [_change(info, name) for info, name in pairs]


def _change(info: bytes, name: bytes) -> Change:
    old_mode, new_mode, old_sha, new_sha = info.decode().removeprefix(":").split()[:4]
    try:
        path, is_utf8 = name.decode(), True
    except UnicodeDecodeError:
        path, is_utf8 = name.decode(errors="backslashreplace"), False
    return Change(path, is_utf8, old_mode, new_mode, old_sha, new_sha)


def _name_problems(
    change: Change, role: Role, zones: Zones, allow_protected: bool, known: set[str]
) -> list[str]:
    """What is wrong with the path itself, whatever happened to the file."""
    path = change.path
    problems = [] if change.is_utf8 else [f"{path}: the name is not UTF-8"]
    problem = _path_problem(path, role, zones, allow_protected)
    if problem and path not in known:
        problems.append(f"{path}: {problem}")
    return problems


def _mode_problem(change: Change, append: bool) -> str | None:
    """Why this change of the file is refused, whatever its content is. None if the
    modes allow it."""
    if change.new_mode not in PLAIN_MODES:
        # A submodule points to a commit that the repository may not have.
        return f"not a plain file (mode {change.new_mode})"
    if not append:
        return None
    if change.new_mode == ABSENT:
        return "an append-only file cannot be deleted"
    if change.new_mode != APPEND_MODE or change.old_mode not in (ABSENT, APPEND_MODE):
        # The old side can be a submodule: its commit may be missing.
        return f"an append-only file has mode {APPEND_MODE}"
    return None


def _added_size(repo: Path, change: Change, append: bool) -> int:
    """The bytes that the change adds. An append-only file keeps its old lines, so
    only the new ones count."""
    old_size = 0
    if append and change.old_mode != ABSENT:
        old_size = _size(repo, change.old_sha)
    return max(0, _size(repo, change.new_sha) - old_size)


def _limit_problem(added: int, limit: int | None) -> str | None:
    """Why the run is over the limit of the role, or None if it is not."""
    if limit is None or added <= limit * 1024:
        return None
    return f"the run adds {math.ceil(added / 1024)} KB, the role allows {limit} KB"


def changed_paths(repo: Path, base: str, head: str) -> list[str]:
    """The files that differ between two commits or trees, also the deleted ones."""
    raw = call_bytes(
        *("git", "-C", str(repo), *DIFF_TREE, "--name-only", base, head, "--")
    )
    names = raw.split(b"\0")[:-1]
    return [name.decode(errors="backslashreplace") for name in names]


def _path_problem(
    path: str, role: Role, zones: Zones, allow_protected: bool
) -> str | None:
    """Why this role may not change the path in this task, or None if it may."""
    zone = zones.zone(path)
    # These two hold for every role, whatever its own lists say.
    if zone == "closed":
        return "always closed, no task may change it"
    if zone == "protected" and not allow_protected:
        return "protected, the task has no permission for it"
    if not _may_change(path, role, zone):
        return "outside the write zone of the role"
    return None


def _may_change(path: str, role: Role, zone: Zone) -> bool:
    append = _matches(path, role.append)
    if role.agent == "shell" and role.write != "zones":
        return append or _matches(path, role.write)
    # The append list of an LLM does not open a path that the zones leave closed.
    # The caller has already refused a protected file without the permission.
    return zone in ("open", "protected") and (append or role.write == "zones")


def _matches(path: str, patterns: list[str]) -> bool:
    return any(PurePosixPath(path).full_match(pattern) for pattern in patterns)


def _size(repo: Path, sha: str) -> int:
    return int(call("git", "-C", str(repo), "cat-file", "-s", sha))


def _blob(repo: Path, sha: str) -> bytes:
    return call_bytes("git", "-C", str(repo), "cat-file", "blob", sha)


def _append_problem(old: bytes, new: bytes) -> str | None:
    """A file of the append list is whole lines. Its old lines must stay as they are.
    Both versions are in memory. A role with a limit keeps them small: each is at
    most the version of the base branch plus the limit."""
    if old and not old.endswith(b"\n"):
        return "the old content does not end with a line end, so nothing can be added"
    if not new.startswith(old):
        return "old lines changed: only new lines at the end are allowed"
    if not new.endswith(b"\n"):
        return "the new content does not end with a line end"
    return None
