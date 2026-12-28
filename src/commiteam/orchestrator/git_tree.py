"""The format of git trees, and a folder in them, without input and output.

The id of an object is a hash of its content. So the platform can see that a tree
already has a folder without a write to the repository.
"""

import hashlib
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial

from commiteam.runner.process import RunError

# The mode, type and id of each entry of a tree, by its name, as git mktree takes it.
Entries = Mapping[bytes, bytes]


class NotAFolderError(Exception):
    """A part of the path of a folder is a file, a link or a submodule."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


@dataclass(frozen=True)
class Place:
    """The part of a tree that leads to a folder."""

    tree: str  # The id of the root tree.
    names: tuple[str, ...]  # The parts of the path of the folder.
    # For each name, the tree that should hold it: its id and entries. Without that
    # tree, no id and no entries.
    levels: tuple[tuple[str | None, Entries], ...]


def parse_tree(data: bytes, id_bytes: int) -> dict[bytes, bytes]:
    """The entries of the content of a tree, with the modes that `git ls-tree` gives.
    A name that comes twice stays once, with the last entry."""
    entries = {}
    start = 0
    while start < len(data):
        end = data.index(b"\0", start)
        mode, _, name = data[start:end].partition(b" ")
        # git mktree refuses such a name, and the path would look like a file in a
        # folder.
        if b"/" in name:
            raise RunError(f"a git tree has a name with a slash: {name!r}")
        start = end + 1 + id_bytes
        entries[name] = _about(int(mode, 8), data[end + 1 : start].hex())
    return entries


def blob_id(data: bytes, id_length: int) -> str:
    return _object_id(b"blob", data, id_length)


def tree_id(entries: Entries, id_length: int) -> str:
    """The id that git gives to a tree with these entries."""

    def order(name: bytes) -> bytes:
        # git sorts the name of a tree as if it ends with a slash.
        return name + b"/" if entries[name].split()[1] == b"tree" else name

    content = []
    for name in sorted(entries, key=order):
        mode, _, object_id = entries[name].split()
        number = bytes.fromhex(object_id.decode())
        content.append(b"%o %s\0%s" % (int(mode, 8), name, number))
    return _object_id(b"tree", b"".join(content), id_length)


def build(
    place: Place,
    files: Mapping[str, bytes],
    blob: Callable[[bytes], str],
    tree: Callable[[Entries], str],
) -> str:
    """The id of the root tree with exactly these files in the folder. Without files,
    it has nothing there. blob and tree give the id of each object that this needs."""
    entry = None
    if files:
        blobs = {
            name.encode(): b"100644 blob " + blob(data).encode()
            for name, data in files.items()
        }
        entry = _folder_entry(tree(blobs))
    return _level(place, 0, entry, tree) or tree({})


def folder_id(place: Place, files: Mapping[str, bytes]) -> str:
    """Like build(), but it only computes the id."""
    length = len(place.tree)
    blob = partial(blob_id, id_length=length)
    return build(place, files, blob, partial(tree_id, id_length=length))


def _level(
    place: Place,
    depth: int,
    entry: bytes | None,
    tree: Callable[[Entries], str],
) -> str | None:
    """The tree at this depth of the path with the entry at the end of the path.
    Without an entry, the path is taken out. None stands for a tree without entries."""
    level, entries = place.levels[depth]
    key = place.names[depth].encode()
    new = entry
    if depth + 1 < len(place.names):
        found = entries.get(key)
        if found is not None and found.split()[1] != b"tree":
            if entry is None:
                return level  # There is no folder to take out.
            raise NotAFolderError("/".join(place.names[: depth + 1]))
        below = _level(place, depth + 1, entry, tree)
        new = None if below is None else _folder_entry(below)
    changed = dict(entries)
    if new is None:
        changed.pop(key, None)
    else:
        changed[key] = new
    return tree(changed) if changed else None


def _folder_entry(tree: str) -> bytes:
    return b"040000 tree " + tree.encode()


def _about(mode: int, object_id: str) -> bytes:
    if stat.S_ISREG(mode):
        about = "100755 blob" if mode & stat.S_IXUSR else "100644 blob"
    elif stat.S_ISLNK(mode):
        about = "120000 blob"
    elif stat.S_ISDIR(mode):
        about = "040000 tree"
    else:
        about = "160000 commit"
    return f"{about} {object_id}".encode()


def _object_id(kind: bytes, data: bytes, id_length: int) -> str:
    content = b"%s %d\0%s" % (kind, len(data), data)
    if id_length == 64:
        return hashlib.sha256(content).hexdigest()
    # git chooses the hash of a repository. It is not a choice of the platform.
    return hashlib.sha1(content, usedforsecurity=False).hexdigest()
