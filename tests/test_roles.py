import copy
import re
import traceback
from pathlib import Path
from typing import Any

import pytest
import yaml

from commiteam.runner.config import load_config
from commiteam.runner.roles import RoleFileError, load_role, memory_mb

VALID: dict[str, Any] = {
    "agent": "claude",
    "model": "some-model",
    "effort": "high",
    "prompt": "prompts/worker.md",
    "limits": {"memory": "4g", "cpus": 4, "timeout_minutes": 60},
    "network": {"allow": ["example.com:443", "*.example.org"]},
    "write": "zones",
    "append": ["registry/trials.jsonl"],
    "mounts": ["/data/prices"],
    "write_mounts": [],
    "max_added_kb": 256,
}
SHELL = VALID | {"agent": "shell", "write": ["packages/domain/**"]}
del SHELL["model"], SHELL["effort"], SHELL["prompt"]
# A job: a command without an LLM that writes a host folder and the repository.
JOB = SHELL | {"write_mounts": ["/data/out"]}

SANDBOX = {"kit": "kit@sha256:" + "0" * 64, "image": "our:1", "deny_network": []}
WORKFLOW: dict[str, Any] = {
    "base": "main",
    "analyst": "analyst",
    "architect": "architect",
    "approve_plan": False,
    "author": "worker",
    "check": "check",
    "check_command": "make check",
    "reviewer": "reviewer",
    "max_attempts": 3,
}
GUARDS: dict[str, Any] = {
    "paths": ["packages/sandbox"],
    "host_tests": "pytest -m sandbox",
}
ZONES: dict[str, Any] = {
    "open": ["packages/domain/**"],
    "protected": ["Makefile"],
    "guards": GUARDS,
}
GITHUB: dict[str, Any] = {"repo": "owner/name", "token_command": ["print-token"]}
VALID_CONFIG: dict[str, Any] = {
    "repo": "/repo",
    "state_dir": "~/state",
    "author": {"name": "agent", "email": "agent@example.invalid"},
    "sandboxes": {"claude": SANDBOX, "codex": SANDBOX, "shell": SANDBOX},
    "workflow": WORKFLOW,
    "publish": {"merge": "auto"},
    "zones": ZONES,
    "github": GITHUB,
}


def save(roles_dir: Path, text: str, prompt: str = "Do the work.") -> Path:
    (roles_dir / "prompts").mkdir()
    (roles_dir / "prompts/worker.md").write_text(prompt)
    (roles_dir / "worker.yaml").write_text(text)
    return roles_dir


def test_valid_role(tmp_path: Path) -> None:
    role = load_role(save(tmp_path, yaml.safe_dump(VALID)), "worker")
    assert role.model_dump() == VALID


def test_codex_role(tmp_path: Path) -> None:
    text = yaml.safe_dump(VALID | {"agent": "codex"})
    assert load_role(save(tmp_path, text), "worker").agent == "codex"


def test_llm_role_without_write(tmp_path: Path) -> None:
    text = yaml.safe_dump(VALID | {"write": []})
    assert load_role(save(tmp_path, text), "worker").write == []


def test_shell_role_has_no_model_and_prompt(tmp_path: Path) -> None:
    role = load_role(save(tmp_path, yaml.safe_dump(SHELL)), "worker")
    assert (role.model, role.effort, role.prompt) == (None, None, None)


@pytest.mark.parametrize(("agent", "effort"), [("claude", "max"), ("codex", "minimal")])
def test_effort_of_the_vendor(tmp_path: Path, agent: str, effort: str) -> None:
    text = yaml.safe_dump(VALID | {"agent": agent, "effort": effort})
    assert load_role(save(tmp_path, text), "worker").effort == effort


@pytest.mark.parametrize("field", list(VALID))
def test_missing_field_is_refused(tmp_path: Path, field: str) -> None:
    data = {k: v for k, v in VALID.items() if k != field}
    with pytest.raises(ValueError):
        load_role(save(tmp_path, yaml.safe_dump(data)), "worker")


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"agent": "unknown"},
        {"agent": "shell"},
        {"effort": "minimal"},
        {"effort": "High"},
        {"effort": ""},
        {"agent": "codex", "effort": "max"},
        {"write": "packages/domain/**"},
        {"write": ["packages/domain/**"]},
        {"write": ["zones"]},
        {"write": ""},
        {"write": None},
        {"prompt": "../../secret.md"},
        {"mounts": ["data"]},
        {"mounts": ["~/data"]},
        {"mounts": ["/data:rw"]},
        {"mounts": ["/data/../etc"]},
        {"append": ["/etc/passwd"]},
        {"append": ["registry/../../x"]},
        {"append": "registry/trials.jsonl"},
        {"write_mounts": ["/data/out"]},
        {"max_added_kb": 0},
        {"max_added_kb": "256"},
        {"max_added_kb": 1.5},
        {"network": {"allow": ["**"]}},
        {"network": {"allow": ["*"]}},
        {"network": {"allow": ["192.168.1.1"]}},
        {"network": {"allow": ["a.com,b.com"]}},
        {"limits": VALID["limits"] | {"memory": "7g"}},
        {"limits": VALID["limits"] | {"memory": "6145m"}},
        {"limits": VALID["limits"] | {"memory": "511m"}},
        {"limits": VALID["limits"] | {"memory": "lots"}},
        {"limits": VALID["limits"] | {"cpus": 0}},
        {"limits": VALID["limits"] | {"cpus": "4"}},
        {"limits": VALID["limits"] | {"cpus": True}},
        {"limits": VALID["limits"] | {"timeout_minutes": 0}},
    ],
    ids=str,
)
def test_bad_value_is_refused(tmp_path: Path, change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        load_role(save(tmp_path, yaml.safe_dump(VALID | change)), "worker")


def test_job_role(tmp_path: Path) -> None:
    role = load_role(save(tmp_path, yaml.safe_dump(JOB)), "worker")
    assert role.write_mounts == ["/data/out"]
    assert role.is_job


@pytest.mark.parametrize(
    "change",
    [
        {"write_mounts": ["data/out"]},
        {"write_mounts": ["/data/out:ro"]},
        {"write_mounts": ["/data/../out"]},
        {"mounts": ["/data/out"]},
        {"mounts": ["/data"]},
        {"mounts": ["/data/out/raw"]},
        {"max_added_kb": None},
        {"write": "zones"},
        {"write": "packages/domain/**"},
        {"write": ["/etc/**"]},
        {"write": ["packages/domain/../core/**"]},
        {"write": [""]},
    ],
    ids=str,
)
def test_bad_job_role_is_refused(tmp_path: Path, change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        load_role(save(tmp_path, yaml.safe_dump(JOB | change)), "worker")


def test_one_folder_with_two_cases_is_refused(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    if not (tmp_path / "DATA").exists():
        pytest.skip("this file system tells the case apart")
    change = {
        "write_mounts": [str(tmp_path / "data")],
        "mounts": [str(tmp_path / "DATA")],
    }
    roles = tmp_path / "roles"
    roles.mkdir()
    with pytest.raises(ValueError, match="two modes"):
        load_role(save(roles, yaml.safe_dump(JOB | change)), "worker")


@pytest.mark.parametrize("field", ["mounts", "write_mounts"])
def test_shell_without_write_gets_no_host_folder(tmp_path: Path, field: str) -> None:
    # Such a role can be the check, and the check runs code before any review.
    role = SHELL | {"write": [], "append": [], "mounts": [], field: ["/data"]}
    with pytest.raises(ValueError, match="no host folders"):
        load_role(save(tmp_path, yaml.safe_dump(role)), "worker")


def test_one_folder_with_two_names_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "alias").symlink_to(real)
    change = {"write_mounts": [str(tmp_path / "alias")], "mounts": [str(real / "sub")]}
    roles = tmp_path / "roles"
    roles.mkdir()
    with pytest.raises(ValueError, match="two modes"):
        load_role(save(roles, yaml.safe_dump(JOB | change)), "worker")


@pytest.mark.parametrize(
    ("role", "is_job"),
    [
        (JOB, True),
        (SHELL | {"write": []}, True),
        (SHELL | {"append": []}, True),
        (
            SHELL | {"write": [], "append": [], "mounts": [], "max_added_kb": None},
            False,
        ),
        (VALID, False),
    ],
    ids=["job", "append only", "write only", "check", "llm"],
)
def test_which_role_is_a_job(
    tmp_path: Path, role: dict[str, Any], is_job: bool
) -> None:
    assert load_role(save(tmp_path, yaml.safe_dump(role)), "worker").is_job == is_job


# The texts of the rules about the fields of one agent, in the order of the rules.
LLM_FIELDS = "an LLM agent needs model, effort and prompt, shell has none of them"
CLAUDE_EFFORTS = "claude accepts effort ['high', 'low', 'max', 'medium', 'xhigh']"
LLM_WRITE = "an LLM agent has write: zones or write: []"
SHELL_ZONES = "a shell role needs its own list of paths in write"
SHELL_MOUNT = "only shell can get a host folder with write access (write_mounts)"
TWO_MODES = "/data/out and /data/out: one folder, two modes (write_mounts, mounts)"
NO_FOLDERS = "a shell role without write gets no host folders (mounts, write_mounts)"
NO_LIMIT = "a shell role that changes the repository needs a limit (max_added_kb)"


@pytest.mark.parametrize(
    ("role", "text"),
    [
        (VALID | {"model": None}, LLM_FIELDS),
        (SHELL | {"prompt": "prompts/worker.md"}, LLM_FIELDS),
        (VALID | {"effort": "minimal"}, CLAUDE_EFFORTS),
        (VALID | {"write": ["packages/domain/**"]}, LLM_WRITE),
        (SHELL | {"write": "zones"}, SHELL_ZONES),
        (VALID | {"write_mounts": ["/data/out"]}, SHELL_MOUNT),
        # The named pair is the first one in the order of write_mounts.
        (
            JOB
            | {
                "write_mounts": ["/data/out", "/data/raw"],
                "mounts": ["/data/raw", "/data/out"],
            },
            TWO_MODES,
        ),
        (SHELL | {"write": [], "append": []}, NO_FOLDERS),
        (SHELL | {"max_added_kb": None}, NO_LIMIT),
    ],
    ids=[
        "llm fields",
        "shell with a prompt",
        "effort",
        "llm write",
        "shell zones",
        "llm write mount",
        "two modes",
        "no folders",
        "no limit",
    ],
)
def test_refusal_names_its_rule(
    tmp_path: Path, role: dict[str, Any], text: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(text)):
        load_role(save(tmp_path, yaml.safe_dump(role)), "worker")


@pytest.mark.parametrize(
    ("role", "named", "silent"),
    [
        (VALID | {"model": None, "write": ["a"]}, LLM_FIELDS, LLM_WRITE),
        (VALID | {"effort": "minimal", "write": ["a"]}, CLAUDE_EFFORTS, LLM_WRITE),
        (
            VALID | {"write": ["a"], "write_mounts": ["/data/out"]},
            LLM_WRITE,
            SHELL_MOUNT,
        ),
        (JOB | {"write": "zones", "mounts": ["/data/out"]}, SHELL_ZONES, TWO_MODES),
        (JOB | {"mounts": ["/data/out"], "max_added_kb": None}, TWO_MODES, NO_LIMIT),
    ],
    ids=["fields", "effort", "llm write", "shell zones", "two modes"],
)
def test_role_with_two_mistakes_names_the_first_rule(
    tmp_path: Path, role: dict[str, Any], named: str, silent: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(named)) as error:
        load_role(save(tmp_path, yaml.safe_dump(role)), "worker")
    assert silent not in str(error.value)


def refused(tmp_path: Path, data: object) -> str:
    """Load a wrong role. Check that no part of the refusal shows the input or the
    marker, and return its message."""
    with pytest.raises(RoleFileError) as error:
        load_role(save(tmp_path, yaml.safe_dump(data)), "worker")
    # The traceback of the direct runner shows the chain of errors too.
    shown = "".join(traceback.format_exception(error.value))
    # pydantic cuts the middle of a long input, so the marker alone proves nothing.
    assert "input_value=" not in shown and "MARKER" not in shown
    message = str(error.value)
    assert message.startswith("role 'worker': ")
    return message


@pytest.mark.parametrize(
    ("change", "field", "rule"),
    [
        (
            {"notify_command": ["curl", "MARKER"]},
            "notify_command",
            "Extra inputs are not permitted",
        ),
        (
            {"limits": VALID["limits"] | {"cpus": "MARKER"}},
            "limits.cpus",
            "valid integer",
        ),
        (
            {"limits": VALID["limits"] | {"memory": "MARKER"}},
            "limits.memory",
            "memory must look like 512m or 4g",
        ),
        (
            {"network": {"allow": ["example.com", "MARKER"]}},
            "network.allow.1",
            "must be a host name like example.com",
        ),
        (
            {"mounts": ["/MARKER:rw"]},
            "mounts.0",
            "must be an absolute path without '..' and ':'",
        ),
        (
            {"write_mounts": ["/MARKER:rw"]},
            "write_mounts.0",
            "must be an absolute path without '..' and ':'",
        ),
        ({"agent": "MARKER"}, "agent", "'claude', 'codex' or 'shell'"),
    ],
    ids=["unknown field", "type", "memory", "host", "mount", "write mount", "agent"],
)
def test_role_error_names_field_and_rule_without_the_value(
    tmp_path: Path, change: dict[str, Any], field: str, rule: str
) -> None:
    message = refused(tmp_path, VALID | change)
    assert f"\n{field}\n" in message and rule in message


@pytest.mark.parametrize(
    ("data", "words"),
    [
        (
            {k: v for k, v in VALID.items() if k != "append"} | {"model": "MARKER"},
            ["\nappend\n", "Field required"],
        ),
        (VALID | {"model": "MARKER", "write_mounts": ["/data/out"]}, [SHELL_MOUNT]),
        (["MARKER"], ["valid dictionary"]),
    ],
    ids=["missing field", "several fields", "not a mapping"],
)
def test_role_error_shows_no_other_value_of_the_file(
    tmp_path: Path, data: object, words: list[str]
) -> None:
    message = refused(tmp_path, data)
    assert all(word in message for word in words)


@pytest.mark.parametrize("text", ["", "agent: [", "- a\n- b"])
def test_broken_yaml_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises((ValueError, yaml.YAMLError)):
        load_role(save(tmp_path, text), "worker")


def test_empty_prompt_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty"):
        load_role(save(tmp_path, yaml.safe_dump(VALID), prompt="\n"), "worker")


def test_missing_prompt_is_refused(tmp_path: Path) -> None:
    (tmp_path / "worker.yaml").write_text(yaml.safe_dump(VALID))
    with pytest.raises(FileNotFoundError, match=re.escape("prompts/worker.md")):
        load_role(tmp_path, "worker")


@pytest.mark.parametrize("name", ["../worker", "Worker", "", "a/b", "worker\n"])
def test_bad_role_name_is_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="bad role name"):
        load_role(tmp_path, name)


def test_memory_mb() -> None:
    assert (memory_mb("512m"), memory_mb("6g")) == (512, 6144)


def save_config(folder: Path, data: dict[str, Any]) -> Path:
    path = folder / "config.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def test_valid_config(tmp_path: Path) -> None:
    loaded = load_config(save_config(tmp_path, VALID_CONFIG)).model_dump()
    absent = {"gitlab": None, "notify_command": None, "reserve": None}
    assert loaded == VALID_CONFIG | absent


@pytest.mark.parametrize("command", [None, ["notify", "--to", "phone"]])
def test_notify_command(tmp_path: Path, command: list[str] | None) -> None:
    data = VALID_CONFIG | {"notify_command": command}
    assert load_config(save_config(tmp_path, data)).notify_command == command


@pytest.mark.parametrize(
    ("change", "key"),
    [
        ({"notify_command": "notify MARKER"}, "notify_command"),
        ({"notify_comand": ["MARKER"]}, "notify_comand"),
        # In a YAML list without quotes, "Name: value" is a mapping.
        ({"notify_command": ["curl", {"Authorization": "MARKER"}]}, "notify_command"),
        ({"zones": ZONES | {"open": ["/MARKER"]}}, "zones"),
        ({"zones": ZONES | {"open": ["MARKER/AGENTS.md"]}}, "zones"),
        ({"zones": ZONES | {"open": ["MARKER**"]}}, "zones"),
        ({"zones": ZONES | {"open": ["MARKER" + "[" * 7]}}, "zones"),
    ],
    ids=str,
)
def test_config_error_shows_no_value(
    tmp_path: Path, change: dict[str, Any], key: str
) -> None:
    with pytest.raises(ValueError, match=key) as error:
        load_config(save_config(tmp_path, VALID_CONFIG | change))
    assert "MARKER" not in str(error.value)


@pytest.mark.parametrize("value", ["[!MARKER x]", "!!int MARKER", "!!bool MARKER"])
def test_yaml_error_shows_no_value(tmp_path: Path, value: str) -> None:
    path = save_config(tmp_path, VALID_CONFIG)
    path.write_text(f"{path.read_text()}notify_command: {value}\n")
    with pytest.raises(ValueError) as error:
        load_config(path)
    # The traceback of a bug would show the chain of errors too.
    shown = "".join(traceback.format_exception(error.value))
    assert "marker" not in shown.casefold()


def test_config_without_guards(tmp_path: Path) -> None:
    data = VALID_CONFIG | {"zones": ZONES | {"guards": None}}
    assert load_config(save_config(tmp_path, data)).zones.guards is None


@pytest.mark.parametrize(
    "entry",
    [
        "AGENTS.md",
        "docs/Claude.md",
        "**/AGENTS.md",
        ".github/**",
        "uv.lock",
        "a/UV.LOCK",
        ".gitlab-ci.yml",
        ".gitlab/**",
        "a/.GitLab-CI.yml",
    ],
)
@pytest.mark.parametrize("place", ["open", "protected", "guards"])
def test_zone_with_an_always_closed_file_is_refused(
    tmp_path: Path, place: str, entry: str
) -> None:
    value = GUARDS | {"paths": [entry]} if place == "guards" else ["a", entry]
    data = VALID_CONFIG | {"zones": ZONES | {place: value}}
    with pytest.raises(ValueError, match="always closed"):
        load_config(save_config(tmp_path, data))


@pytest.mark.parametrize("field", ["analyst", "architect", "reviewer"])
def test_config_without_an_optional_role(tmp_path: Path, field: str) -> None:
    data = VALID_CONFIG | {"workflow": WORKFLOW | {field: None}}
    config = load_config(save_config(tmp_path, data))
    assert config.workflow.model_dump()[field] is None


@pytest.mark.parametrize("analyst", ["analyst", None])
def test_config_that_asks_for_the_approval_of_a_plan(
    tmp_path: Path, analyst: str | None
) -> None:
    workflow = WORKFLOW | {"approve_plan": True, "analyst": analyst}
    config = load_config(save_config(tmp_path, VALID_CONFIG | {"workflow": workflow}))
    assert config.workflow.approve_plan is True


def test_approval_of_a_plan_without_an_architect_is_refused(tmp_path: Path) -> None:
    workflow = WORKFLOW | {"approve_plan": True, "architect": None}
    path = save_config(tmp_path, VALID_CONFIG | {"workflow": workflow})
    with pytest.raises(ValueError, match="approve_plan: true needs an architect"):
        load_config(path)


@pytest.mark.parametrize("value", ["secret-word", "true", 1, None])
def test_approve_plan_is_true_or_false(tmp_path: Path, value: object) -> None:
    workflow = WORKFLOW | {"approve_plan": value}
    path = save_config(tmp_path, VALID_CONFIG | {"workflow": workflow})
    with pytest.raises(ValueError, match="approve_plan") as refused:
        load_config(path)
    assert "secret-word" not in str(refused.value)


@pytest.mark.parametrize(
    ("merge", "reviewer"),
    [("auto", "reviewer"), ("manual", "reviewer"), ("manual", None)],
)
def test_config_says_who_merges(
    tmp_path: Path, merge: str, reviewer: str | None
) -> None:
    data = VALID_CONFIG | {
        "publish": {"merge": merge},
        "workflow": WORKFLOW | {"reviewer": reviewer},
    }
    assert load_config(save_config(tmp_path, data)).publish.merge == merge


@pytest.mark.parametrize(
    ("section", "field"),
    [
        *((None, field) for field in VALID_CONFIG),
        ("publish", "merge"),
        *(("workflow", field) for field in WORKFLOW),
        *(("zones", field) for field in ZONES),
        *(("github", field) for field in GITHUB),
    ],
)
def test_missing_config_field_is_refused(
    tmp_path: Path, section: str | None, field: str
) -> None:
    data = copy.deepcopy(VALID_CONFIG)
    del (data[section] if section else data)[field]
    with pytest.raises(ValueError, match=field):
        load_config(save_config(tmp_path, data))


@pytest.mark.parametrize("field", SANDBOX)
def test_missing_sandbox_field_is_refused(tmp_path: Path, field: str) -> None:
    sandbox = {key: value for key, value in SANDBOX.items() if key != field}
    data = VALID_CONFIG | {"sandboxes": {"claude": sandbox}}
    with pytest.raises(ValueError, match=field):
        load_config(save_config(tmp_path, data))


@pytest.mark.parametrize(
    "change",
    [
        {"sandbox": SANDBOX},
        {"sandboxes": {"unknown": SANDBOX}},
        {"sandboxes": {"claude": SANDBOX | {"kit": "kit:latest"}}},
        {"sandboxes": {"claude": SANDBOX | {"extra": 1}}},
        {"sandboxes": {"claude": SANDBOX | {"image": " "}}},
        {"sandboxes": {"claude": SANDBOX | {"deny_network": "example.com:443"}}},
        {"sandboxes": {"claude": SANDBOX | {"deny_network": [443]}}},
        {"workflow": WORKFLOW | {"extra": 1}},
        {"workflow": WORKFLOW | {"base": ""}},
        {"workflow": WORKFLOW | {"author": "../worker"}},
        {"workflow": WORKFLOW | {"author": None}},
        {"workflow": WORKFLOW | {"check_command": ""}},
        {"workflow": WORKFLOW | {"check_command": "  "}},
        {"workflow": WORKFLOW | {"check_command": " \t\n"}},
        {"workflow": WORKFLOW | {"analyst": ""}},
        {"workflow": WORKFLOW | {"architect": "../worker"}},
        {"workflow": WORKFLOW | {"reviewer": ""}},
        {"workflow": WORKFLOW | {"max_attempts": 0}},
        {"workflow": WORKFLOW | {"max_attempts": "3"}},
        {"zones": None},
        {"zones": ZONES | {"extra": 1}},
        {"zones": ZONES | {"open": "packages/domain"}},
        {"zones": ZONES | {"open": ["/etc"]}},
        {"zones": ZONES | {"protected": ["../x"]}},
        {"zones": ZONES | {"protected": [""]}},
        {"zones": ZONES | {"guards": {"paths": ["a"]}}},
        {"zones": ZONES | {"guards": {"host_tests": "a"}}},
        {"zones": ZONES | {"guards": GUARDS | {"paths": []}}},
        {"zones": ZONES | {"guards": GUARDS | {"host_tests": " "}}},
        {"github": GITHUB | {"extra": 1}},
        {"github": GITHUB | {"repo": "name"}},
        {"github": GITHUB | {"repo": "a/b/c"}},
        {"github": GITHUB | {"token_command": []}},
        {"github": GITHUB | {"token_command": [""]}},
        {"github": GITHUB | {"token_command": "print-token"}},
        {"notify_command": []},
        {"notify_command": [""]},
        {"notify_command": ["notify", "  "]},
        {"notify_command": "notify"},
        {"publish": None},
        {"publish": {"merge": "automatic"}},
        {"publish": {"merge": None}},
        {"publish": {"merge": True}},
        {"publish": {"merge": "auto", "extra": 1}},
    ],
    ids=str,
)
def test_bad_config_value_is_refused(tmp_path: Path, change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        load_config(save_config(tmp_path, VALID_CONFIG | change))


GITLAB: dict[str, Any] = {
    "url": "https://gitlab.com",
    "project": "group/name",
    "token_command": ["print-token"],
}


def gitlab_config(**change: Any) -> dict[str, Any]:
    data = {key: value for key, value in VALID_CONFIG.items() if key != "github"}
    return data | {"publish": {"merge": "manual"}, "gitlab": GITLAB | change}


@pytest.mark.parametrize(
    ("url", "saved"),
    [
        ("https://gitlab.com", "https://gitlab.com"),
        ("https://GitLab.example.com:8443/", "https://gitlab.example.com:8443"),
        ("https://[2001:db8::1]:65535", "https://[2001:db8::1]:65535"),
    ],
)
def test_gitlab_server(tmp_path: Path, url: str, saved: str) -> None:
    config = load_config(save_config(tmp_path, gitlab_config(url=url)))
    assert config.github is None and config.gitlab is not None
    assert (config.gitlab.url, config.gitlab.ca_file) == (saved, None)


def test_gitlab_project_with_subgroups_and_ca_file(tmp_path: Path) -> None:
    data = gitlab_config(project="group/sub.group/my_name-2", ca_file="~/ca.pem")
    config = load_config(save_config(tmp_path, data))
    assert config.gitlab is not None
    assert config.gitlab.project == "group/sub.group/my_name-2"
    assert config.gitlab.ca_file == "~/ca.pem"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("url", "http://gitlab.com"),
        ("url", "https://example.com/gitlab"),
        ("url", "https://user:secret@example.com"),
        ("url", "https://example.com?x=1"),
        ("url", "https://example.com:0"),
        ("url", "https://example.com:65536"),
        ("url", "gitlab.com"),
        ("url", "https://gitlab.com\n"),
        ("project", "name"),
        ("project", "/group/name"),
        ("project", "group/name/"),
        ("project", "group/name.git"),
        ("project", "group/../name"),
        ("project", "group/na me"),
        ("token_command", []),
        ("ca_file", "certs/ca.pem"),
        ("extra", 1),
    ],
)
def test_bad_gitlab_value_is_refused(tmp_path: Path, field: str, value: Any) -> None:
    with pytest.raises(ValueError, match=f"gitlab.{field}") as caught:
        load_config(save_config(tmp_path, gitlab_config(**{field: value})))
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("field", GITLAB)
def test_missing_gitlab_field_is_refused(tmp_path: Path, field: str) -> None:
    data = gitlab_config()
    data["gitlab"] = {key: value for key, value in GITLAB.items() if key != field}
    with pytest.raises(ValueError, match=f"gitlab.{field}"):
        load_config(save_config(tmp_path, data))


@pytest.mark.parametrize(
    "data",
    [
        VALID_CONFIG | {"gitlab": GITLAB, "publish": {"merge": "manual"}},
        gitlab_config() | {"github": None},
        {key: value for key, value in gitlab_config().items() if key != "gitlab"},
        gitlab_config() | {"gitlab": None},
    ],
    ids=["both", "both-one-empty", "none", "empty"],
)
def test_config_has_one_git_host(tmp_path: Path, data: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="exactly one of the keys github and gitlab"):
        load_config(save_config(tmp_path, data))


def test_gitlab_refuses_the_automatic_merge(tmp_path: Path) -> None:
    data = gitlab_config() | {"publish": {"merge": "auto"}}
    with pytest.raises(ValueError, match=r"only the maintainer merges.*manual"):
        load_config(save_config(tmp_path, data))
