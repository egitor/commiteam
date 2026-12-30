"""The example in demo/ must stay a configuration that the platform accepts."""

import re
from pathlib import Path

from commiteam.orchestrator.configuration import load_roles
from commiteam.runner.config import load_config

CONFIG = Path(__file__).parents[1] / "demo/config.yaml"


def test_demo_is_accepted() -> None:
    config = load_config(CONFIG)
    assert config.publish.merge == "manual"
    assert set(load_roles(config, CONFIG)) == {
        *("analyst", "architect", "engineer", "check", "reviewer")
    }


def test_commented_gitlab_block_is_accepted(tmp_path: Path) -> None:
    text = CONFIG.read_text()
    block = re.search(r"^# gitlab:\n(#   .*\n)+", text, re.MULTILINE)
    assert block
    without_github = re.sub(r"^github:\n(  .*\n)+", "", text, flags=re.MULTILINE)
    uncommented = re.sub(r"^# ", "", block[0], flags=re.MULTILINE)
    config_file = tmp_path / "config.yaml"
    config_file.write_text(without_github.replace(block[0], uncommented))

    gitlab = load_config(config_file).gitlab

    assert gitlab is not None
    assert (gitlab.url, gitlab.ca_file) == (
        "https://gitlab.com",
        "~/certs/company.pem",
    )
