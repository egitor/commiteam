"""The configuration: which repository the agents work in and how to start them.

It is a folder with config.yaml and roles/. It is not a part of that repository,
so an agent cannot see or change it. run() checks this.
"""

import re
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from commiteam.runner.roles import ROLE_NAME
from commiteam.runner.sbx import SandboxConfig
from commiteam.runner.zones import Zones

# Spaces alone are empty too: bash runs such a command with success.
Text = Annotated[str, Field(pattern=r"\S")]
RoleName = Annotated[str, Field(pattern=f"^{ROLE_NAME.pattern}$")]
HostPath = Annotated[str, Field(pattern=r"^(~/|/)")]
# A command on the host, with its arguments.
Command = Annotated[list[Text], Field(min_length=1)]
# Only a server and its port: a path would put the API somewhere else.
_SERVER = re.compile(
    r"(?i:https)://(?:[A-Za-z0-9][A-Za-z0-9._-]*|\[[0-9A-Fa-f:.]+\])(?::(\d{1,5}))?/?",
    re.ASCII,
)
_PART = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
# Who merges a PR that is ready. "auto" is no permission: the proof must be complete.
MergeRule = Literal["auto", "manual"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Author(_Strict):
    """The author of the commits that an agent makes."""

    name: Text
    email: Text

    @property
    def variables(self) -> dict[str, str]:
        """The variables that make git in a sandbox use this author."""
        return {
            "GIT_AUTHOR_NAME": self.name,
            "GIT_AUTHOR_EMAIL": self.email,
            "GIT_COMMITTER_NAME": self.name,
            "GIT_COMMITTER_EMAIL": self.email,
        }


class Workflow(_Strict):
    """The path of one task: first the plan, then the code and its checks."""

    # The branch that a task starts from.
    base: Text
    # They write the specification and the design. null means that the step is skipped.
    analyst: RoleName | None
    architect: RoleName | None
    # The key is required, so nobody loses the stop before the code by mistake.
    approve_plan: bool
    author: RoleName
    check: RoleName
    # The task of the check role.
    check_command: Text
    # null means no review. The key is required, so nobody skips the review by mistake.
    reviewer: RoleName | None
    max_attempts: Annotated[int, Field(ge=1)]

    @model_validator(mode="after")
    def _approval_needs_a_design(self) -> Self:
        if self.approve_plan and self.architect is None:
            raise ValueError(
                "approve_plan: true needs an architect, because without one there is "
                "no design to approve. Name an architect or set approve_plan: false"
            )
        return self


class Publish(_Strict):
    # The key is required, so nobody gets the automatic merge by mistake.
    merge: MergeRule


class GitHub(_Strict):
    repo: Annotated[str, Field(pattern=r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")]
    # A host command that prints the token. The token itself is never in a file here.
    token_command: Command


class GitLab(_Strict):
    # The address of the server.
    url: str
    # The path of the project with all its groups.
    project: str
    # As for GitHub.
    token_command: Command
    # The certificates to trust, for a server with a certificate of a company.
    ca_file: HostPath | None = None

    @field_validator("url")
    @classmethod
    def _server(cls, url: str) -> str:
        found = _SERVER.fullmatch(url)
        if not found or (found[1] and not 1 <= int(found[1]) <= 65535):
            raise ValueError(
                "give only https://SERVER or https://SERVER:PORT. A server under a "
                "path is not supported"
            )
        return url.lower().removesuffix("/")

    @field_validator("project")
    @classmethod
    def _project_path(cls, project: str) -> str:
        if not re.fullmatch(f"{_PART}(?:/{_PART})+", project) or project.endswith(
            ".git"
        ):
            raise ValueError(
                "give the path of the project with all its groups, for example "
                "group/subgroup/name, without .git"
            )
        return project


# The share of a window from which the platform keeps the rest for the maintainer.
UsedPercent = Annotated[float, Field(ge=1, le=100, allow_inf_nan=False)]
# The hours stay below the length of the window: a longer time would never hold.
FiveHours = Annotated[float, Field(ge=0, lt=5, allow_inf_nan=False)]
WeekHours = Annotated[float, Field(ge=0, lt=7 * 24, allow_inf_nan=False)]


class FiveHourReserve(_Strict):
    used_percent: UsedPercent
    hours_before_reset: FiveHours


class WeekReserve(_Strict):
    used_percent: UsedPercent
    hours_before_reset: WeekHours


class Reserve(_Strict):
    """What the platform leaves of the subscription for the maintainer. A window without
    values has no rule."""

    five_hour: FiveHourReserve | None = None
    seven_day: WeekReserve | None = None


class Config(_Strict):
    # An error must not show a value: a command can have a secret in its arguments.
    model_config = ConfigDict(hide_input_in_errors=True)

    # The repository the agents work in.
    repo: HostPath
    # Artifacts and logs of all runs.
    state_dir: HostPath
    author: Author
    # The key is the agent of the role.
    sandboxes: dict[Literal["claude", "codex", "shell"], SandboxConfig]
    workflow: Workflow
    publish: Publish
    zones: Zones
    # The git host of the project. Exactly one of the two keys is there.
    github: GitHub | None = None
    gitlab: GitLab | None = None
    # A host command that gets a short message for the maintainer on stdin. None: no
    # messages.
    notify_command: Command | None = None
    reserve: Reserve | None = None

    @model_validator(mode="after")
    def _one_git_host(self) -> Self:
        keys = self.model_fields_set & {"github", "gitlab"}
        if len(keys) != 1 or (self.github or self.gitlab) is None:
            raise ValueError("give exactly one of the keys github and gitlab")
        if self.gitlab and self.publish.merge == "auto":
            raise ValueError(
                "on GitLab only the maintainer merges, set publish.merge: manual"
            )
        return self


def load_config(path: Path) -> Config:
    return Config.model_validate(_parse(path.read_text()))


def _parse(text: str) -> object:
    """Read YAML. No error shows a value of the file, as for Config."""
    try:
        # The same rules as safe_load, but about nine times faster.
        return yaml.load(text, Loader=yaml.CSafeLoader)
    except yaml.constructor.ConstructorError as error:
        # Its text can have a tag: an argument like !secret without quotes is one.
        mark = error.problem_mark
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise ValueError(f"YAML cannot build a value or a tag{where}") from None
    except ValueError, KeyError:
        # For example !!int or !!bool before a word. The error has the word.
        raise ValueError("YAML cannot build a value of the type it names") from None
