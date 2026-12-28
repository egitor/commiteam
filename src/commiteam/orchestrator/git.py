"""The calls of git in a repository on the host."""

import os
import re
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from typing import IO

from commiteam.orchestrator import git_tree
from commiteam.orchestrator.git_tree import NotAFolderError as NotAFolderError
from commiteam.orchestrator.git_tree import Place
from commiteam.orchestrator.text import _visible
from commiteam.runner.config import Author
from commiteam.runner.process import RunError, call, call_bytes

# git takes a path as it is: no wildcards, and on a Mac no other form of its letters.
EXACT_PATHS = ("--literal-pathspecs", "-c", "core.precomposeUnicode=false")

# The time limit for one look at the trees that lead to a folder.
TREES_TIMEOUT_S = 300


class NameNotUtf8Error(Exception):
    """A conflict is in a file or place whose name is not UTF-8."""


def tip(root: Path, branch: str) -> str:
    try:
        return _git(root, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}")
    except RunError:
        return ""  # The branch was deleted.


def tree(root: Path, commit: str) -> str:
    return _git(root, "rev-parse", f"{commit}^{{tree}}")


def message(root: Path, commit: str) -> str:
    """The message as the commit saves it. `git log` can add to it, for example the
    check of a signature, by the settings of the host."""
    saved = call("git", "-C", str(root), "cat-file", "commit", commit)
    # The first empty line ends the header: in a signature, each line starts with a
    # space.
    return saved.partition("\n\n")[2]


def object_type(root: Path, commit: str) -> str:
    return _git(root, "cat-file", "-t", commit)


def rewritten(root: Path, old_base: str, live: str) -> bool:
    """The base branch does not have this commit any more, or the maintainer took
    another branch as the base."""
    return bool(_git(root, "rev-list", "-n", "1", old_base, f"^{live}"))


def merge_bases(root: Path, tip: str, head: str) -> list[str]:
    return _git(root, "merge-base", "--all", tip, head).split()


def merge_tree(
    root: Path, ours: str, theirs: str
) -> tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """The merged tree, the conflicting files, the places of other conflicts and
    what git says about all of them.

    Some conflicts are in no file. If the base splits a folder into several ones,
    git names only the old folder, and only in a message.
    """
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                # Other styles add lines of the old base between the markers.
                "-c",
                "merge.conflictStyle=merge",
                "merge-tree",
                "--write-tree",
                "--name-only",
                "-z",
                "--messages",
                ours,
                theirs,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=300,
            env=os.environ | {"LC_ALL": "C"},
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RunError(f"git merge-tree: {error}") from error
    # An empty field ends the paths. The messages come after it.
    head, end, rest = result.stdout.partition(b"\0\0")
    found = _merge_messages(rest) if end else None
    fields = head.split(b"\0")
    places = dict.fromkeys(
        about[0]
        for about, kind, _ in found or ()
        if kind.startswith(b"CONFLICT") and about and not {*about} & {*fields[1:]}
    )
    try:
        tree, *paths = (field.decode() for field in fields)
        others = tuple(place.decode() for place in places)
    except UnicodeDecodeError as error:
        raise NameNotUtf8Error from error
    conflict = bool(paths or others)
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree) or (
        (result.returncode, conflict) not in {(0, False), (1, True)}
    ):
        error_text = result.stderr.decode("utf-8", "replace").strip()
        raise RunError(f"git merge-tree exited with {result.returncode}: {error_text}")
    if found is None:
        raise RunError("git merge-tree: cannot read its output")
    messages = tuple(
        text.decode(errors="backslashreplace").rstrip("\n") for *_, text in found
    )
    return tree, tuple(paths), others, messages


def read_place(root: Path, commit: str, path: str) -> Place:
    """The trees of a commit or tree that lead to the folder at path.

    One git process reads them all. It is asked only for trees: a file at one of
    these places can be larger than the memory.
    """
    names = tuple(path.split("/"))
    with _tree_reader(root) as read:
        top = read(f"{commit}^{{tree}}")
        if top is None:
            raise RunError(f"git cat-file: the tree of {commit} is missing")
        tree_id, data = top
        id_bytes = len(tree_id) // 2
        levels: list[tuple[str | None, git_tree.Entries]]
        levels = [(tree_id, _parse_tree(data, id_bytes))]
        for name in names[:-1]:
            about = levels[-1][1].get(name.encode())
            if about is None or about.split()[1] != b"tree":
                levels.append((None, {}))
                continue
            below = about.split()[2].decode()
            found = read(below)
            if found is None:
                raise RunError(f"git cat-file: the tree {below} is missing")
            levels.append((below, _parse_tree(found[1], id_bytes)))
    return Place(tree_id, names, tuple(levels))


def write_folder(root: Path, place: Place, files: Mapping[str, bytes]) -> str:
    """The tree with exactly these files in the folder of the place. Without files, it
    has nothing there.

    It is built from objects, without a checkout or an index, so no filter and no
    setting of git changes a byte. A tree that already is like this is not written.
    For another one, all new objects are written now: git can have removed the ones
    of an earlier call.
    """
    if git_tree.folder_id(place, files) == place.tree:
        return place.tree
    blob, tree = partial(_write_blob, root), partial(_write_tree, root)
    return git_tree.build(place, files, blob, tree)


def put_folder(root: Path, tree: str, path: str, files: Mapping[str, bytes]) -> str:
    """The tree with exactly these files in the folder at path."""
    return write_folder(root, read_place(root, tree, path), files)


def commit_tree(
    root: Path, tree: str, parents: tuple[str, ...], message: str, author: Author
) -> str:
    return call(
        "git",
        "-C",
        str(root),
        "commit-tree",
        "--no-gpg-sign",
        tree,
        *(part for parent in parents for part in ("-p", parent)),
        "-m",
        message,
        env={
            "GIT_AUTHOR_NAME": author.name,
            "GIT_AUTHOR_EMAIL": author.email,
            "GIT_COMMITTER_NAME": author.name,
            "GIT_COMMITTER_EMAIL": author.email,
        },
    ).strip()


def set_branch(root: Path, branch: str, commit: str, old: str | None = None) -> None:
    """With old, the branch moves only if it still has that commit."""
    guard = () if old is None else (old,)
    _git(root, "update-ref", f"refs/heads/{branch}", commit, *guard)


def new_lines(
    root: Path, commit: str, sides: tuple[str, str], paths: tuple[str, ...] = ()
) -> dict[str, set[str]]:
    """The lines of a commit that neither side of the merge has, by file."""
    # A diff of the commit against both sides at once. Bytes keep every name.
    diff = (
        *("git", "-C", str(root), *EXACT_PATHS, "diff", "-c"),
        *("--text", "--no-color", "--no-ext-diff", "--no-textconv"),
    )
    commits = (commit, *sides, "--")
    names = call_bytes(*diff, "--name-only", "-z", *commits, *paths).split(b"\0")[:-1]
    return {
        name.decode(errors="backslashreplace"): {
            line.removeprefix(b"++").decode(errors="replace")
            for line in call_bytes(*diff, *commits, os.fsdecode(name)).split(b"\n")
            if line.startswith(b"++")
        }
        for name in names
    }


def conflict_diff(root: Path, base: str, head: str, path: str) -> str:
    return _git(
        root,
        *EXACT_PATHS,
        "-c",
        "core.quotePath=false",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        base,
        head,
        "--",
        path,
    )


def file_changes(root: Path, old: str, new: str) -> str:
    """What happened to each file between two commits, in one line."""
    diff = ("diff", "--name-status", "--no-renames", "-z", old, new, "--")
    fields = call_bytes("git", "-C", str(root), *diff).split(b"\0")[:-1]
    words = {b"A": "added", b"D": "deleted"}
    return ", ".join(
        f"{words.get(kind, 'changed')} "
        f"{_visible(path.decode(errors='backslashreplace'))}"
        for kind, path in zip(fields[::2], fields[1::2], strict=True)
    )


def changed_files(root: Path, base: str, head: str) -> str:
    return call(
        "git",
        "-C",
        str(root),
        "-c",
        "core.quotePath=false",
        "diff",
        "--name-only",
        "--no-renames",
        base,
        head,
        "--",
    ).removesuffix("\n")


def _git(root: Path, *args: str) -> str:
    return call("git", "-C", str(root), *args).strip()


@contextmanager
def _tree_reader(root: Path) -> Iterator[Callable[[str], tuple[str, bytes] | None]]:
    """One git process that answers _read_tree() one name after the other.

    The end of the block raises RunError if git did not work to its end.
    """
    command = ["git", "-C", str(root), "cat-file", "--batch"]
    timed_out = threading.Event()
    try:
        # A file takes all that git says about errors: a full pipe would block git.
        with (
            tempfile.TemporaryFile() as errors,
            subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
            ) as process,
        ):
            assert process.stdin is not None and process.stdout is not None

            def stop() -> None:
                timed_out.set()
                process.kill()

            timer = threading.Timer(TREES_TIMEOUT_S, stop)
            timer.start()
            try:
                cut_off = False
                try:
                    yield partial(_read_tree, process.stdin, process.stdout)
                except EOFError, BrokenPipeError:
                    cut_off = True  # How git ended says more about the reason.
                _close(process.stdin)
                code = process.wait()
                if timed_out.is_set():
                    raise RunError(f"git cat-file: no answer in {TREES_TIMEOUT_S} s")
                if code != 0:
                    errors.seek(0)
                    error_text = errors.read().decode("utf-8", "replace").strip()
                    raise RunError(f"git cat-file exited with {code}: {error_text}")
                if cut_off:
                    raise RunError("git cat-file: the answer is cut off")
            finally:
                timer.cancel()
                process.kill()  # It does nothing if git has ended.
                _close(process.stdin)
    except OSError as error:
        raise RunError(f"git cat-file: {error}") from error


def _close(pipe: IO[bytes]) -> None:
    # A close writes what is left. If git has ended, this would hide the real error.
    with suppress(BrokenPipeError):
        pipe.close()


def _read_tree(
    asks: IO[bytes], answers: IO[bytes], name: str
) -> tuple[str, bytes] | None:
    """The id and the content of the tree. None if the name gives no tree.

    EOFError if the answer is not there in full.
    """
    asks.write(f"{name}\n".encode())
    asks.flush()
    header = answers.readline()
    if not header.endswith(b"\n"):
        raise EOFError
    # "<id> <type> <size>" and then the content. Other answers, such as "missing",
    # have no content. The content of another type stays unread.
    fields = header.split()
    if len(fields) != 3 or fields[1] != b"tree":
        return None
    size = int(fields[2]) + 1  # A line end follows the content.
    data = answers.read(size)
    if len(data) < size:
        raise EOFError
    return fields[0].decode(), data[:-1]


def _parse_tree(data: bytes, id_bytes: int) -> dict[bytes, bytes]:
    try:
        return git_tree.parse_tree(data, id_bytes)
    except ValueError as error:
        raise RunError(f"git cat-file: cannot read a tree: {error}") from error


def _write_tree(root: Path, entries: Mapping[bytes, bytes]) -> str:
    lines = b"".join(about + b"\t" + name + b"\0" for name, about in entries.items())
    # --missing: the commit of a submodule need not be in this repository.
    return _feed(root, lines, "mktree", "-z", "--missing")


def _write_blob(root: Path, data: bytes) -> str:
    return _feed(root, data, "hash-object", "-w", "--no-filters", "--stdin")


def _feed(root: Path, data: bytes, *args: str) -> str:
    """Give data to git on stdin and return what it prints."""
    return _feed_bytes(root, data, *args).decode().strip()


def _feed_bytes(root: Path, data: bytes, *args: str) -> bytes:
    """Like _feed(), but return the output as it is."""
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            input=data,
            capture_output=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RunError(f"git {args[0]}: {error}") from error
    if done.returncode != 0:
        error_text = done.stderr.decode("utf-8", "replace").strip()
        raise RunError(f"git {args[0]} exited with {done.returncode}: {error_text}")
    return done.stdout


def _merge_messages(output: bytes) -> list[tuple[list[bytes], bytes, bytes]] | None:
    """What git merge-tree -z says about the conflicts: the paths, the type and the
    text of each message. None if it is not readable."""
    messages = []
    # Each message is: the number of paths, the paths, the type and the text.
    *fields, last = output.split(b"\0")
    while fields:
        count = int(fields[0]) if fields[0].isdigit() else len(fields)
        if len(fields) < count + 3:
            return None
        paths, (kind, text) = fields[1 : count + 1], fields[count + 1 : count + 3]
        del fields[: count + 3]
        if kind != b"Auto-merging":
            messages.append((paths, kind, text))
    # Each field ends with a zero byte, so nothing can come after the last one.
    return None if last else messages
