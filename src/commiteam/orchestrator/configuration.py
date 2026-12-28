"""The files of the maintainer, config.yaml and the role files: read them and say if
they can be used."""

from pathlib import Path

import yaml

from commiteam.runner.config import Config, load_config
from commiteam.runner.decisions import config_refusal
from commiteam.runner.roles import Role, RoleFileError, load_role

# The rules of run() for host folders must not exist a second time.
from commiteam.runner.run import PLATFORM, _overlapping

# For some tags, for example !!timestamp before a word, YAML fails with an error of
# Python that says nothing to the maintainer.
UNBUILDABLE = "YAML cannot build a value of the type it names"


class ConfigError(ValueError):
    """config.yaml cannot be read or is refused. The message is for the maintainer."""


class RolesError(ValueError):
    """The roles cannot be used. The message is for the maintainer."""

    def __init__(self, problem: str) -> None:
        self.problem = problem
        # Without the advice below, which is for a command and not for the loop.
        self.reason = f"the roles cannot be used: {problem}"
        super().__init__(
            f"{self.reason}. Correct the roles or config.yaml and run the command "
            "again. The saved work is unchanged."
        )


def read_config(file: Path) -> Config:
    try:
        return load_config(file)
    except (ValueError, OSError, yaml.YAMLError) as error:
        raise ConfigError(f"cannot read the configuration: {error}") from error
    except (LookupError, AttributeError) as error:
        raise ConfigError(f"cannot read the configuration: {UNBUILDABLE}") from error


def read_role(folder: Path, name: str) -> Role:
    """load_role() with one kind of error, which names the role."""
    try:
        return load_role(folder, name)
    except RoleFileError:
        raise  # It names the role already.
    except (ValueError, OSError, yaml.YAMLError) as error:
        raise ValueError(f"role {name!r}: {error}") from error
    except (LookupError, AttributeError) as error:
        raise ValueError(f"role {name!r}: {UNBUILDABLE}") from error


def load_roles(config: Config, config_file: Path) -> dict[str, Role]:
    """Load the roles of the workflow. Refuse roles that cannot check each other or
    that run() would refuse to start."""
    try:
        roles = _checked_roles(config, config_file.parent / "roles")
        _refuse_as_run(config, config_file, roles)
    except (ValueError, OSError) as error:
        raise RolesError(str(error)) from error
    return roles


def _checked_roles(config: Config, folder: Path) -> dict[str, Role]:
    flow = config.workflow
    readers = {
        "analyst": flow.analyst,
        "architect": flow.architect,
        "reviewer": flow.reviewer,
    }
    names = [flow.author, flow.check, *filter(None, readers.values())]
    roles = {name: read_role(folder, name) for name in names}
    author, check = roles[flow.author], roles[flow.check]
    if author.agent == "shell" or not author.writes_repo:
        raise ValueError(f"the author {flow.author!r} must be an LLM that can write")
    # A shell role without write gets no host folders (commiteam.runner.roles).
    if check.agent != "shell" or check.writes_repo:
        raise ValueError(f"the check {flow.check!r} must be a shell without write")
    for title, name in readers.items():
        if name and (roles[name].agent == "shell" or roles[name].writes_repo):
            raise ValueError(f"the {title} {name!r} must be an LLM without write")
    if flow.reviewer:
        reviewer = roles[flow.reviewer]
        if (reviewer.agent, reviewer.model) == (author.agent, author.model):
            raise ValueError(
                f"the engineer {flow.author!r} and the reviewer {flow.reviewer!r} "
                f"have the same model {author.model!r} ({author.agent}). Another "
                "effort is not enough: choose a different model for one of them"
            )
    return roles


def _refuse_as_run(config: Config, config_file: Path, roles: dict[str, Role]) -> None:
    """The refusals of run(), for every role of the workflow: a lasting mistake must
    stop a step before its dispatch."""
    root = Path(config.repo).expanduser()
    state_dir = Path(config.state_dir).expanduser()
    in_repo = config_file.resolve().is_relative_to(root.resolve())
    protected = (root, state_dir, config_file.parent, PLATFORM)
    for name, role in roles.items():
        refusal = config_refusal(
            role.agent, config.sandboxes, in_repo, _overlapping(role, protected)
        )
        if refusal:
            # The place of the configuration is not a mistake of one role.
            raise ValueError(refusal if in_repo else f"role {name!r}: {refusal}")
