"""Calls of git with a real small repository."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from commiteam.orchestrator import git, git_tree
from commiteam.runner.process import RunError


def run_git(repo: Path, *args: str) -> str:
    command = ["git", "-C", str(repo), *args]
    done = subprocess.run(command, check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "owner")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "owner@example.invalid")
    run_git(tmp_path, "init", "-q")
    return tmp_path


def commit(repo: Path, message: str) -> str:
    options = ("--allow-empty", "--allow-empty-message", "--cleanup=verbatim")
    run_git(repo, "commit", "-q", *options, "-m", message)
    return run_git(repo, "rev-parse", "HEAD")


def signed(repo: Path, commit_id: str) -> str:
    """The same commit with a signature in its header, without a key."""
    saved = run_git(repo, "cat-file", "commit", commit_id) + "\n"
    header, message = saved.split("\n\n", 1)
    signature = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP"
    done = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"],
        input=f"{header}\n{signature}\n\n{message}",
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def test_message_is_the_saved_one(repo: Path) -> None:
    message = "Title\n\n# Body\n\nCo-Authored-By: A <a@x>\n"
    plain = commit(repo, message)
    run_git(repo, "config", "log.showSignature", "true")
    assert git.message(repo, plain) == message
    assert git.message(repo, signed(repo, plain)) == message


def test_empty_message(repo: Path) -> None:
    assert git.message(repo, commit(repo, "")) == ""


def git_bytes(repo: Path, *args: str, data: bytes = b"") -> bytes:
    command = ["git", "-C", str(repo), *args]
    done = subprocess.run(command, input=data, check=True, capture_output=True)
    return done.stdout


def tree_of(repo: Path, *entries: tuple[bytes, bytes]) -> str:
    """A tree with these entries: mode, type and id, then the name."""
    lines = b"".join(about + b"\t" + name + b"\0" for about, name in entries)
    made = git_bytes(repo, "mktree", "-z", "--missing", data=lines)
    return made.decode().strip()


def blob_of(repo: Path, data: bytes) -> bytes:
    return git_bytes(repo, "hash-object", "-w", "--stdin", data=data).strip()


def listed(repo: Path, tree: str) -> dict[bytes, bytes]:
    lines = git_bytes(repo, "ls-tree", "-r", "-z", tree).split(b"\0")[:-1]
    return {name: about for about, _, name in (x.partition(b"\t") for x in lines)}


def test_folder_is_added_replaced_and_removed(repo: Path) -> None:
    other = b"100644 blob " + blob_of(repo, b"x")
    submodule = b"160000 commit " + b"1" * 40
    start = tree_of(repo, (other, b"caf\xe9"), (submodule, b"sub"))
    data = b"one\r\ntwo with no line end"

    added = git.put_folder(repo, start, "docs/spec/a", {"spec.md": data})
    assert listed(repo, added) == {
        **listed(repo, start),
        b"docs/spec/a/spec.md": b"100644 blob " + blob_of(repo, data),
    }
    assert git_bytes(repo, "cat-file", "blob", f"{added}:docs/spec/a/spec.md") == data

    replaced = git.put_folder(repo, added, "docs/spec/a", {"design.md": b"d"})
    assert b"docs/spec/a/spec.md" not in listed(repo, replaced)
    assert b"docs/spec/a/design.md" in listed(repo, replaced)
    assert git.put_folder(repo, replaced, "docs/spec/a", {}) == start
    assert git.put_folder(repo, start, "docs/spec/a", {}) == start


def test_executable_file_next_to_the_folder_stays_executable(repo: Path) -> None:
    program = b"100755 blob " + blob_of(repo, b"run")
    start = tree_of(repo, (program, b"program"))
    assert listed(repo, start)[b"program"].startswith(b"100755 ")

    added = git.put_folder(repo, start, FOLDER, FILES)

    assert b"docs/spec/a/spec.md" in listed(repo, added)
    assert listed(repo, added)[b"program"] == listed(repo, start)[b"program"]


def tree_with(repo: Path, path: str, about: bytes) -> str:
    """A tree with only this entry at path."""
    for name in reversed(path.split("/")):
        made = tree_of(repo, (about, name.encode()))
        about = b"040000 tree " + made.encode()
    return made


@pytest.mark.parametrize(
    "entry",
    [b"100644 blob", b"120000 blob", b"160000 commit"],
    ids=["file", "link", "submodule"],
)
@pytest.mark.parametrize("path", ["docs", "docs/spec"])
def test_folder_has_no_place(repo: Path, entry: bytes, path: str) -> None:
    # The commit of a submodule is not in this repository.
    target = b"1" * 40 if entry.endswith(b"commit") else blob_of(repo, b"x")
    start = tree_with(repo, path, entry + b" " + target)

    with pytest.raises(git.NotAFolderError) as error:
        git.put_folder(repo, start, "docs/spec/a", {"spec.md": b"s"})
    assert error.value.path == path
    assert git.put_folder(repo, start, "docs/spec/a", {}) == start


FOLDER = "docs/spec/a"
FILES = {"spec.md": b"s", "design.md": b"d"}


def raw_tree(repo: Path, *entries: tuple[bytes, bytes, str]) -> str:
    """A tree with exactly these modes, names and ids, also one that git cannot
    write."""
    content = b"".join(
        mode + b" " + name + b"\0" + bytes.fromhex(object_id)
        for mode, name, object_id in entries
    )
    command = ("hash-object", "-t", "tree", "--literally", "-w", "--stdin")
    return git_bytes(repo, *command, data=content).decode().strip()


def blob_id(repo: Path, data: bytes) -> str:
    return blob_of(repo, data).decode()


@pytest.mark.parametrize("object_format", ["sha1", "sha256"])
def test_computed_id_is_the_id_of_git(repo: Path, object_format: str) -> None:
    run_git(repo, "init", "-q", f"--object-format={object_format}", "other")
    repo = repo / "other"
    file = b"100644 blob " + blob_of(repo, b"x")
    below = b"040000 tree " + tree_of(repo, (file, b"f")).encode()
    start = tree_of(
        repo,
        (file, b"docs-"),
        (file, b"docs.x"),
        (below, b"docs"),
        (file, b"caf\xe9"),
        (b"100755 blob " + blob_of(repo, b"run"), b"program"),
        (b"120000 blob " + blob_of(repo, b"docs-"), b"link"),
        (b"160000 commit " + b"1" * len(blob_of(repo, b"x")), b"sub"),
    )
    place = git.read_place(repo, start, FOLDER)

    computed = git_tree.folder_id(place, FILES)

    assert computed == git.put_folder(repo, start, FOLDER, FILES)
    assert git.read_place(repo, computed, FOLDER).tree == computed
    assert git_tree.folder_id(git.read_place(repo, computed, FOLDER), {}) == (
        git.put_folder(repo, computed, FOLDER, {})
    )


def test_old_file_mode_is_written_as_git_lists_it(repo: Path) -> None:
    start = raw_tree(repo, (b"100664", b"old", blob_id(repo, b"x")))
    listed_start = git_bytes(repo, "ls-tree", "-z", start)
    expected = git_bytes(repo, "mktree", "-z", data=listed_start).decode().strip()

    assert git.put_folder(repo, start, FOLDER, {}) == expected != start


@pytest.mark.parametrize("damage", ["twice", "mode", "extra", "missing", "docs twice"])
def test_damaged_folder_is_not_the_folder(repo: Path, damage: str) -> None:
    spec = (b"100644", b"spec.md", blob_id(repo, b"s"))
    design = (b"100644", b"design.md", blob_id(repo, b"d"))
    other = (b"100644", b"spec.md", blob_id(repo, b"mine"))
    entries = {
        "twice": (design, other, spec),
        "mode": (design, (b"100755", *spec[1:])),
        "extra": (design, (b"100644", b"notes.md", spec[2]), spec),
        "missing": (spec,),
        "docs twice": (design, spec),
    }[damage]
    folder = raw_tree(repo, *entries)
    above = raw_tree(repo, (b"40000", b"a", folder))
    docs = (b"40000", b"docs", raw_tree(repo, (b"40000", b"spec", above)))
    empty = (b"40000", b"docs", raw_tree(repo))
    start = raw_tree(repo, *((empty, docs) if damage == "docs twice" else (docs,)))

    place = git.read_place(repo, start, FOLDER)

    assert git_tree.folder_id(place, FILES) != place.tree


def test_folder_id_writes_nothing(repo: Path) -> None:
    start = tree_of(repo)

    made = git_tree.folder_id(git.read_place(repo, start, FOLDER), FILES)

    with pytest.raises(subprocess.CalledProcessError):
        run_git(repo, "cat-file", "-e", made)


def test_folder_is_written_again_after_git_removed_it(repo: Path) -> None:
    start = tree_of(repo)
    made = git.put_folder(repo, start, FOLDER, FILES)
    run_git(repo, "prune", "--expire=now")
    with pytest.raises(subprocess.CalledProcessError):
        run_git(repo, "cat-file", "-e", made)

    assert git.put_folder(repo, start, FOLDER, FILES) == made

    run_git(repo, "fsck", commit_of(repo, made))


def test_second_repository_gets_all_objects(repo: Path) -> None:
    made = []
    for name in ("one", "two"):
        run_git(repo, "init", "-q", name)
        start = tree_of(repo / name)
        made.append(git.put_folder(repo / name, start, FOLDER, FILES))

    assert made[0] == made[1]
    run_git(repo / "two", "fsck", commit_of(repo / "two", made[1]))


def commit_of(repo: Path, tree: str) -> str:
    return run_git(repo, "commit-tree", tree, "-m", "c")


@pytest.mark.parametrize("missing", ["root", "docs"])
def test_missing_tree_is_an_error(repo: Path, missing: str) -> None:
    start = "1" * 40
    if missing == "docs":
        start = tree_of(repo, (b"040000 tree " + start.encode(), b"docs"))

    with pytest.raises(RunError, match="is missing"):
        git.read_place(repo, start, FOLDER)


def test_name_with_a_slash_is_an_error(repo: Path) -> None:
    start = raw_tree(repo, (b"100644", b"a/b", blob_id(repo, b"x")))

    with pytest.raises(RunError, match="slash"):
        git.read_place(repo, start, FOLDER)


def put_git(monkeypatch: pytest.MonkeyPatch, folder: Path, script: str) -> None:
    """A script with the name git comes first in PATH."""
    command = folder / "bin" / "git"
    command.parent.mkdir()
    command.write_text(f"#!/bin/sh\n{script}\n")
    command.chmod(0o755)
    monkeypatch.setenv("PATH", str(command.parent), prepend=":")


def real_git() -> str:
    found = shutil.which("git")
    assert found is not None
    return found


def measured_look(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tree: str
) -> tuple[git_tree.Place, int, int]:
    """The place, how many bytes git gave and how many git processes started."""
    starts, output = repo / "starts", repo / "output"
    script = f'echo start >> "{starts}"\n"{real_git()}" "$@" | tee -a "{output}"'
    with monkeypatch.context() as patch:
        put_git(patch, repo, script)
        place = git.read_place(repo, tree, FOLDER)
    return place, output.stat().st_size, len(starts.read_text().splitlines())


@pytest.mark.parametrize("path", ["docs", "docs/spec"])
def test_large_file_in_the_place_of_a_folder_is_not_read(
    repo: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    file = b"100644 blob " + blob_of(repo, b"x" * 1_000_000)
    start = tree_with(repo, path, file)

    place, size, starts = measured_look(repo, monkeypatch, start)

    assert size < 10_000 and starts <= 2
    with pytest.raises(git.NotAFolderError) as error:
        git_tree.folder_id(place, FILES)
    assert error.value.path == path
    assert git_tree.folder_id(place, {}) == start


@pytest.mark.parametrize("case", ["folders", "no docs", "no spec", "docs twice"])
def test_one_look_starts_at_most_two_processes(
    repo: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    empty = raw_tree(repo)
    spec = raw_tree(repo, (b"100644", b"f", blob_id(repo, b"x")))
    docs = raw_tree(repo, (b"40000", b"spec", spec))
    cases: dict[str, tuple[list[str], list[str | None]]] = {
        "folders": ([docs], [docs, spec]),
        "no docs": ([], [None, None]),
        "no spec": ([empty], [empty, None]),
        # The platform takes the last entry of a name that comes twice.
        "docs twice": ([empty, docs], [docs, spec]),
    }
    entries, expected = cases[case]
    start = raw_tree(repo, *((b"40000", b"docs", entry) for entry in entries))

    place, _, starts = measured_look(repo, monkeypatch, start)

    assert [level for level, _ in place.levels] == [start, *expected]
    assert starts <= 2


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("exit 0", "the answer is cut off"),
        ("echo broken >&2; exit 3", "exited with 3: broken"),
        ("read name; printf 'abc tr'", "the answer is cut off"),
        ("read name; echo 'abcd tree 100'; echo short", "the answer is cut off"),
        ('"$GIT" "$@"; exit 4', "exited with 4"),
    ],
    ids=["no answer", "fails", "half header", "half tree", "fails at the end"],
)
def test_git_that_does_not_work_to_its_end_is_an_error(
    repo: Path, monkeypatch: pytest.MonkeyPatch, script: str, message: str
) -> None:
    start = tree_of(repo)
    monkeypatch.setenv("GIT", real_git())
    put_git(monkeypatch, repo, script)

    with pytest.raises(RunError, match=message):
        git.read_place(repo, start, FOLDER)


def test_git_that_cannot_start_is_an_error(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(repo / "nothing"))

    with pytest.raises(RunError, match=r"git cat-file: .*No such file"):
        git.read_place(repo, "1" * 40, FOLDER)


def assert_gone(pid_file: Path) -> None:
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


def test_git_that_does_not_answer_is_stopped(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = repo / "pid"
    monkeypatch.setattr(git, "TREES_TIMEOUT_S", 1)
    # With exec, no child keeps the pipes open after the kill.
    put_git(monkeypatch, repo, f'echo $$ > "{pid}"\nexec sleep 60')

    with pytest.raises(RunError, match="no answer in 1 s"):
        git.read_place(repo, "1" * 40, FOLDER)
    assert_gone(pid)


def test_error_in_the_middle_of_a_look_leaves_no_git(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = repo / "pid"
    start = raw_tree(repo, (b"100644", b"a/b", blob_id(repo, b"x")))
    put_git(monkeypatch, repo, f'echo $$ > "{pid}"\nexec "{real_git()}" "$@"')

    with pytest.raises(RunError, match="slash"):
        git.read_place(repo, start, FOLDER)
    assert_gone(pid)
