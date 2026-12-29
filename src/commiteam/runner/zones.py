"""The zones of a project: which files a task may change, and who may merge that."""

from collections.abc import Iterable
from itertools import product
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

# Always closed, in any folder. The list is in code, so a configuration cannot open
# them: the rules and settings that the agent CLIs load from a repository, the CI, and
# the packages of the sandbox image.
CLOSED = (
    *("AGENTS.md", "AGENTS.override.md", "CLAUDE.md", "CLAUDE.local.md"),
    *(".agents", ".claude", ".codex", "uv.lock"),
    *(".github", ".gitlab", ".gitlab-ci.yml"),
)
_CLOSED_NAMES = {name.casefold() for name in CLOSED}

# Each bracket of an entry has two meanings, so this limits the work for one path.
MAX_BRACKETS = 6

Zone = Literal["closed", "protected", "open", "not listed"]


def check_repo_path(value: str) -> str:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts:
        # The text has no value, and the same for _check_entry: the errors of the
        # configuration and of the role files must not show one. pydantic names the
        # place.
        raise ValueError("must be a path inside the repository")
    return value


def _check_entry(value: str) -> str:
    if _is_closed(check_repo_path(value)):
        raise ValueError("is always closed, no zone can have it")
    if any("**" in part and part != "**" for part in PurePosixPath(value).parts):
        # It would match like *, so files in subfolders would not be in the zone.
        raise ValueError("** must be a whole part of the path")
    if value.count("[") > MAX_BRACKETS:
        raise ValueError(f"has more than {MAX_BRACKETS} opening brackets")
    return value


ZoneEntry = Annotated[str, AfterValidator(_check_entry)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Guards(_Strict):
    """The protected files that limit the agents."""

    paths: Annotated[list[ZoneEntry], Field(min_length=1)]
    # The maintainer runs this on the host before the merge.
    host_tests: Annotated[str, Field(pattern=r"\S")]


class Zones(_Strict):
    # The author may change these in every task.
    open: list[ZoneEntry]
    # Only in a task with the permission of the maintainer.
    protected: list[ZoneEntry]
    # Protected too. null means that there are none.
    guards: Guards | None

    def zone(self, path: str) -> Zone:
        """The first match wins, and the strictest zone is first."""
        if _is_closed(path):
            return "closed"
        if self.is_guard(path) or _covers(self.protected, path, protect=True):
            return "protected"
        if _covers(self.open, path, protect=False):
            return "open"
        return "not listed"

    def is_guard(self, path: str) -> bool:
        return self.guards is not None and _covers(
            self.guards.paths, path, protect=True
        )


def _is_closed(path: str) -> bool:
    # The file system of a Mac ignores the case: Claude.md is CLAUDE.md there.
    return any(part.casefold() in _CLOSED_NAMES for part in PurePosixPath(path).parts)


def _covers(entries: Iterable[str], path: str, *, protect: bool) -> bool:
    """A doubt must close a file and never open it. So an entry that protects matches
    more than the same entry that opens."""
    file = PurePosixPath(path)
    patterns = [
        PurePosixPath(reading)
        for entry in entries
        for reading in (_readings(entry) if protect else [entry])
    ]
    # An entry is a file or a whole folder. To open a folder with a wildcard in its
    # name, the entry must say it with /**.
    patterns += [
        folder / "**" for folder in patterns if protect or not _has_wildcard(folder)
    ]
    return any(
        file.full_match(pattern, case_sensitive=not protect) for pattern in patterns
    )


def _readings(entry: str) -> list[str]:
    """A name like [id] is one letter of the two, or it is itself. Nobody can know
    which one the maintainer means, so each bracket is read in both ways."""
    first, *rest = entry.split("[")
    return [
        first + "".join(b + text for b, text in zip(brackets, rest, strict=True))
        for brackets in product(("[", "[[]"), repeat=len(rest))
    ]


def _has_wildcard(entry: PurePosixPath) -> bool:
    return any(char in str(entry) for char in "*?[")


def zones_text(zones: Zones, allow_protected: bool) -> str:
    """Tell a role the zones of its task. The host enforces them, not this text."""
    protected = [*zones.protected, *(zones.guards.paths if zones.guards else [])]
    if allow_protected:
        state = (
            "open in this task, the maintainer gave the permission. "
            "If one of them changes, the maintainer merges the PR"
        )
    else:
        state = "closed in this task, the maintainer did not give the permission"
    return (
        "# Files that this task may change\n\n"
        "The host checks every commit. It rejects a run that changes a closed file, "
        "also if a later commit takes the change back. "
        "An entry without a wildcard is a file or a whole folder. "
        "A protected entry with a wildcard also covers whole folders. "
        "If a path is in two lists, the stricter list counts. "
        "A role without the right to write changes nothing.\n\n"
        f"Open:\n{_list(zones.open)}\n\n"
        f"Protected, {state}:\n{_list(protected)}\n\n"
        f"Always closed, in any folder:\n{_list(CLOSED)}\n\n"
        "Every other path is closed.\n\n"
        "If the task needs a change of a closed file, say so in your answer. "
        "Do not work around it."
    )


def _list(entries: Iterable[str]) -> str:
    return "\n".join(f"- {entry}" for entry in entries) or "- none"
