"""Role permissions: load a role from YAML and refuse anything unclear.

Every field is required. A missing or unknown field stops the run.
There are no defaults.
"""

import os
import re
from itertools import product
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from commiteam.runner.agents import AGENTS
from commiteam.runner.zones import check_repo_path

# The host is a Mac with 16 GB. The ceiling is in code, so a role file cannot raise it.
MAX_MEMORY_MB = 6 * 1024
# The smallest sandbox that sbx accepts.
MIN_MEMORY_MB = 512

ROLE_NAME = re.compile(r"[a-z][a-z0-9-]*")
# Both kinds of role refuse the three fields with the same text.
LLM_FIELDS_PROBLEM = (
    "an LLM agent needs model, effort and prompt, shell has none of them"
)


class RoleFileError(ValueError):
    """The content of a role file is refused. The message names the role and shows no
    value."""


def memory_mb(value: str) -> int:
    """Convert "512m" or "4g" to megabytes."""
    match = re.fullmatch(r"([1-9][0-9]*)([mg])", value)
    if match is None:
        raise ValueError("memory must look like 512m or 4g")
    return int(match[1]) * (1024 if match[2] == "g" else 1)


def _check_memory(value: str) -> str:
    if not MIN_MEMORY_MB <= memory_mb(value) <= MAX_MEMORY_MB:
        raise ValueError(f"memory must be {MIN_MEMORY_MB}-{MAX_MEMORY_MB} MB")
    return value


def _check_host(value: str) -> str:
    """Allow example.com, *.example.com, example.com:443. Refuse IPs and "**"."""
    if not re.fullmatch(r"(\*\.)?([a-z0-9-]+\.)+[a-z]+(:[0-9]+)?", value):
        raise ValueError(
            "must be a host name like example.com, *.example.com or example.com:443"
        )
    return value


def _check_mount(value: str) -> str:
    # sbx reads ":" as a separator, so a mount like "/data:rw" must not get through.
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts or ":" in value:
        raise ValueError("must be an absolute path without '..' and ':'")
    return value


class _Strict(BaseModel):
    # An error must not show a value: a line in the wrong file can have a secret.
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, hide_input_in_errors=True
    )


class Limits(_Strict):
    memory: Annotated[str, AfterValidator(_check_memory)]
    cpus: Annotated[int, Field(ge=1)]
    timeout_minutes: Annotated[int, Field(ge=1)]


class Network(_Strict):
    # Extra hosts. The hosts that the agent itself needs belong to the sandbox adapter.
    allow: list[Annotated[str, AfterValidator(_check_host)]]


class Role(_Strict):
    agent: Literal["claude", "codex", "shell"]
    # Only an LLM agent has these three. The prompt is a path next to the role file.
    model: Annotated[str, Field(min_length=1)] | None = None
    effort: str | None = None
    prompt: Annotated[str, AfterValidator(check_repo_path)] | None = None
    limits: Limits
    network: Network
    # Where the role may change files. An empty list means nowhere. "zones" means the
    # zones of the configuration (commiteam.runner.zones).
    write: Literal["zones"] | list[Annotated[str, AfterValidator(check_repo_path)]]
    # Files where the role may only add whole lines at the end. For an LLM they must be
    # in the zones too.
    append: list[Annotated[str, AfterValidator(check_repo_path)]]
    # Extra host folders, read-only.
    mounts: list[Annotated[str, AfterValidator(_check_mount)]]
    # Host folders with write access. Only for shell: an LLM must not get one.
    write_mounts: list[Annotated[str, AfterValidator(_check_mount)]]
    # How much one run may add to the repository. null means no limit.
    max_added_kb: Annotated[int, Field(ge=1)] | None

    @property
    def writes_repo(self) -> bool:
        """The role can change the repository: by write or by append."""
        return bool(self.write or self.append)

    @property
    def is_job(self) -> bool:
        """A command without an LLM that changes the repository: the platform commits
        its working copy, and a run without a change is no failure."""
        return self.agent == "shell" and self.writes_repo

    @model_validator(mode="after")
    def _check_agent_fields(self) -> Self:
        check = _shell_problem if self.agent == "shell" else _llm_problem
        if problem := check(self):
            raise ValueError(problem)
        return self


def _llm_problem(role: Role) -> str | None:
    """Why a role with an LLM agent is refused, or None if it is allowed. A role
    with two mistakes names the first one."""
    if None in (role.model, role.effort, role.prompt):
        return LLM_FIELDS_PROBLEM
    efforts = AGENTS[role.agent].efforts
    if role.effort not in efforts:
        return f"{role.agent} accepts effort {sorted(efforts)}"
    if role.write not in ("zones", []):
        # A second list of the same paths could differ from the zones.
        return "an LLM agent has write: zones or write: []"
    if role.write_mounts:
        return "only shell can get a host folder with write access (write_mounts)"
    return None


def _shell_problem(role: Role) -> str | None:
    """Why a shell role is refused, or None if it is allowed. A role with two
    mistakes names the first one."""
    if (role.model, role.effort, role.prompt) != (None, None, None):
        return LLM_FIELDS_PROBLEM
    if role.write == "zones":
        return "a shell role needs its own list of paths in write"
    for folder, other in product(role.write_mounts, role.mounts):
        if overlaps(folder, other):
            return f"{folder} and {other}: one folder, two modes (write_mounts, mounts)"
    if not role.writes_repo and (role.mounts or role.write_mounts):
        # Such a role can be the check: it runs code that nobody has reviewed yet,
        # and its output goes back to the author.
        return "a shell role without write gets no host folders (mounts, write_mounts)"
    if role.is_job and role.max_added_kb is None:
        # Its command can read data that must not reach the repository in bulk.
        return "a shell role that changes the repository needs a limit (max_added_kb)"
    return None


def overlaps(a: str, b: str) -> bool:
    """One folder is the other or inside it. The check compares the folders, not only
    their names: a symlink (/tmp and /private/tmp) or a Mac file system that ignores
    the case (Data and data) gives one folder two names."""
    first, second = Path(a).resolve(), Path(b).resolve()
    return _inside(first, second) or _inside(second, first)


def _inside(path: Path, folder: Path) -> bool:
    if path.is_relative_to(folder):
        return True
    try:
        target = folder.stat()
    except OSError:
        return False
    for candidate in (path, *path.parents):
        try:
            if os.path.samestat(candidate.stat(), target):
                return True
        except OSError:
            pass
    return False


def load_role(roles_dir: Path, name: str) -> Role:
    """Load roles_dir/name.yaml. Any problem raises an exception."""
    if not ROLE_NAME.fullmatch(name):
        raise ValueError(f"bad role name: {name!r}")
    text = (roles_dir / f"{name}.yaml").read_text()
    data = yaml.load(text, Loader=yaml.CSafeLoader)
    try:
        role = Role.model_validate(data)
    except ValidationError as error:
        raise RoleFileError(f"role {name!r}: {error}") from error
    if role.prompt is not None and not (roles_dir / role.prompt).read_text().strip():
        raise ValueError(f"the prompt of role {name!r} is empty")
    return role
