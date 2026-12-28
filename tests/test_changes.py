"""The rules about one changed file, with plain values and without a repository."""

from pathlib import Path

import pytest

from commiteam.runner.changes import (
    Change,
    _append_problem,
    _limit_problem,
    _mode_problem,
    _name_problems,
    _parse,
    check_carried,
    check_changes,
)
from commiteam.runner.roles import Role
from commiteam.runner.zones import Zones

PLAIN = "100644"
ABSENT = "000000"
LOG = "log.txt"
REPO = Path("/no/repository")

ROLE = Role.model_validate(
    {
        "agent": "claude",
        "model": "some-model",
        "effort": "high",
        "prompt": "prompts/worker.md",
        "limits": {"memory": "4g", "cpus": 4, "timeout_minutes": 60},
        "network": {"allow": []},
        "write": "zones",
        "append": [LOG, "outside/log.txt"],
        "mounts": [],
        "write_mounts": [],
        "max_added_kb": 1,
    }
)
ZONES = Zones.model_validate(
    {"open": ["src/**", LOG], "protected": ["Makefile"], "guards": None}
)


def change(
    path: str = "src/a.py",
    old_mode: str = PLAIN,
    new_mode: str = PLAIN,
    is_utf8: bool = True,
) -> Change:
    return Change(path, is_utf8, old_mode, new_mode, "old", "new")


def diff_tree(*entries: tuple[str, str, str, str, bytes]) -> bytes:
    """The output of `git diff-tree --raw -z`: old mode, new mode, old sha, new sha
    and name of each file."""
    return b"".join(
        f":{old} {new} {old_sha} {new_sha} M".encode() + b"\0" + name + b"\0"
        for old, new, old_sha, new_sha, name in entries
    )


def fake_git(
    monkeypatch: pytest.MonkeyPatch, raw: bytes, blobs: dict[str, bytes], **sizes: int
) -> list[str]:
    """Answer for git. Return the list of the blobs that the check reads."""
    read: list[str] = []

    def blob(repo: Path, sha: str) -> bytes:
        read.append(sha)
        return blobs[sha]

    module = "commiteam.runner.changes"
    monkeypatch.setattr(f"{module}.call_bytes", lambda *command: raw)
    monkeypatch.setattr(f"{module}._size", lambda repo, sha: sizes[sha])
    monkeypatch.setattr(f"{module}._blob", blob)
    return read


@pytest.mark.parametrize("path", ["src/a.py", LOG])
def test_plain_file_in_the_write_zone(path: str) -> None:
    assert _name_problems(change(path), ROLE, ZONES, False, set()) == []
    assert _mode_problem(change(path), path == LOG) is None


def test_symlink_is_not_a_plain_file() -> None:
    problem = _mode_problem(change(new_mode="120000"), False)
    assert problem == "not a plain file (mode 120000)"


def test_deleted_append_only_file() -> None:
    problem = _mode_problem(change(LOG, new_mode=ABSENT), True)
    assert problem == "an append-only file cannot be deleted"


@pytest.mark.parametrize(
    ("old_mode", "new_mode"),
    [(PLAIN, "100755"), (ABSENT, "100755"), ("160000", PLAIN), ("120000", PLAIN)],
)
def test_wrong_mode_of_an_append_only_file(old_mode: str, new_mode: str) -> None:
    problem = _mode_problem(change(LOG, old_mode, new_mode), True)
    assert problem == "an append-only file has mode 100644"


@pytest.mark.parametrize(
    ("old_mode", "new_mode"), [(PLAIN, ABSENT), ("120000", PLAIN), (PLAIN, "100755")]
)
def test_modes_that_a_normal_file_may_have(old_mode: str, new_mode: str) -> None:
    assert _mode_problem(change(old_mode=old_mode, new_mode=new_mode), False) is None


@pytest.mark.parametrize(
    ("added", "limit", "problem"),
    [
        (1024, 1, None),
        (1025, 1, "the run adds 2 KB, the role allows 1 KB"),
        (10**9, None, None),
    ],
    ids=["at the limit", "over the limit", "no limit"],
)
def test_size_limit(added: int, limit: int | None, problem: str | None) -> None:
    assert _limit_problem(added, limit) == problem


@pytest.mark.parametrize(
    ("path", "problem"),
    [
        ("AGENTS.md", "always closed, no task may change it"),
        ("Makefile", "protected, the task has no permission for it"),
        ("other.txt", "outside the write zone of the role"),
    ],
)
def test_known_path_hides_only_the_path_rule(path: str, problem: str) -> None:
    assert _name_problems(change(path), ROLE, ZONES, False, set()) == [
        f"{path}: {problem}"
    ]
    assert _name_problems(change(path), ROLE, ZONES, False, {path}) == []
    bad_name = change(path, is_utf8=False)
    assert _name_problems(bad_name, ROLE, ZONES, False, {path}) == [
        f"{path}: the name is not UTF-8"
    ]


def test_known_path_keeps_the_other_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = diff_tree(
        (PLAIN, "120000", "a", "b", b"Makefile"),
        (PLAIN, ABSENT, "a", "0", b"log.txt"),
        (PLAIN, PLAIN, "old", "new", b"outside/log.txt"),
    )
    fake_git(monkeypatch, raw, {"old": b"a\n", "new": b"b\n"}, old=2, new=2)
    known = {"Makefile", LOG, "outside/log.txt"}
    problems = check_carried(REPO, "base", "tree", (), ROLE, ZONES, False, known)
    assert problems == [
        "Makefile: not a plain file (mode 120000)",
        "log.txt: an append-only file cannot be deleted",
        "outside/log.txt: old lines changed: only new lines at the end are allowed",
    ]


def test_names_stay_different() -> None:
    names = [b"a\xff", b"a\xfe", b"b\r", b"b\n"]
    changes = _parse(diff_tree(*((PLAIN, PLAIN, "a", "b", name) for name in names)))
    assert [(one.path, one.is_utf8) for one in changes] == [
        ("a\\xff", False),
        ("a\\xfe", False),
        ("b\r", True),
        ("b\n", True),
    ]


def test_parse_one_file() -> None:
    raw = diff_tree((ABSENT, PLAIN, "old", "new", b"src/a.py"))
    assert _parse(raw) == [change(old_mode=ABSENT)]


def test_parse_no_changes() -> None:
    assert _parse(b"") == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (b"a\n", b"a\nb\n", None),
        (b"", b"a\n", None),
        (
            b"a",
            b"a\nb\n",
            "the old content does not end with a line end, so nothing can be added",
        ),
        (b"a\n", b"b\n", "old lines changed: only new lines at the end are allowed"),
        (b"a\n", b"a\nb", "the new content does not end with a line end"),
    ],
)
def test_append_only_content(old: bytes, new: bytes, problem: str | None) -> None:
    assert _append_problem(old, new) == problem


def test_append_only_file_within_the_limit_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = diff_tree((PLAIN, PLAIN, "old", "new", b"log.txt"))
    blobs = {"old": b"a\n", "new": b"a\nb\n"}
    # Only the new bytes count, so the whole file can be larger than the limit.
    read = fake_git(monkeypatch, raw, blobs, old=2000, new=3024)
    assert check_changes(REPO, ["c1"], ROLE, ZONES, False) == ([LOG], [])
    assert read == ["old", "new"]


def test_append_that_is_over_the_limit_is_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = diff_tree((PLAIN, PLAIN, "old", "new", b"log.txt"))
    read = fake_git(monkeypatch, raw, {}, old=10, new=2000)
    problems = check_changes(REPO, ["c1"], ROLE, ZONES, False)[1]
    assert problems == ["the run adds 2 KB, the role allows 1 KB"]
    assert read == []


def test_nothing_is_read_after_the_run_is_over_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = diff_tree(
        (ABSENT, PLAIN, "0", "big", b"src/big"),
        (ABSENT, PLAIN, "0", "log", b"log.txt"),
        (ABSENT, PLAIN, "0", "late", b"src/late"),
    )
    read = fake_git(monkeypatch, raw, {}, big=2000, log=1000, late=1000)
    problems = check_changes(REPO, ["c1"], ROLE, ZONES, False)[1]
    # The number is the full total, also with the files after the limit.
    assert problems == ["the run adds 4 KB, the role allows 1 KB"]
    assert read == []
