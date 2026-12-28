"""The example in demo/ must stay a configuration that the platform accepts."""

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
