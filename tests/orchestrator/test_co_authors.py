"""The co-author lines of the merged commit."""

from collections.abc import Callable
from datetime import timedelta

import pytest

from commiteam.orchestrator.co_authors import co_author_lines
from commiteam.runner.artifact import Artifact, Status

from .world import (
    APPROVE,
    CHANGES,
    CLAUDE_LINE,
    CO_AUTHORS,
    CODEX_LINE,
    DESIGN,
    SPEC,
    START,
    World,
    save_role,
)


def run(
    agent: str | None, model: str | None, status: Status = "ok", minute: int = 0
) -> Artifact:
    return Artifact(
        task_id="run",
        role="role",
        base_ref="main",
        status=status,
        branch=None,
        commits=[],
        changed_paths=[],
        summary="",
        started_at=START + timedelta(minutes=minute),
        duration_s=1,
        peak_memory_mb=None,
        agent=agent,
        model=model,
    )


def test_a_line_for_each_agent_and_model() -> None:
    runs = [
        run("codex", "gpt-6.3-astra"),
        run("claude", "claude-opus-5-6"),
        run("claude", "claude-sonnet-5-6"),
        run("shell", None),
        run("codex", "gpt-6.3-astra"),
    ]

    assert co_author_lines(runs) == [
        "Co-Authored-By: Codex (gpt-6.3-astra) <noreply@openai.com>",
        "Co-Authored-By: Claude (claude-opus-5-6) <noreply@anthropic.com>",
        "Co-Authored-By: Claude (claude-sonnet-5-6) <noreply@anthropic.com>",
    ]


def test_a_repeated_pair_stays_at_its_first_saved_run() -> None:
    runs = [
        run("claude", "claude-model", minute=9),
        run("codex", "codex-model", minute=5),
        run("claude", "claude-model", minute=10),
    ]

    assert co_author_lines(runs) == [CLAUDE_LINE, CODEX_LINE]


@pytest.mark.parametrize("status", ["failed", "timeout", "limit"])
def test_only_a_run_that_ended_well_gives_a_line(status: Status) -> None:
    runs = [
        run("claude", "claude-model", status),
        run("codex", "codex-model"),
    ]
    assert co_author_lines(runs) == [CODEX_LINE]
    # A later success gives the place, not the run before it.
    assert co_author_lines([*runs, run("claude", "claude-model")]) == [
        CODEX_LINE,
        CLAUDE_LINE,
    ]


def test_records_without_a_model_or_an_agent() -> None:
    runs = [
        run("codex", None),
        run(None, None),
        run("codex", "codex-model"),
        run("codex", None),
    ]

    assert co_author_lines(runs) == [
        "Co-Authored-By: Codex <noreply@openai.com>",
        CODEX_LINE,
    ]


def engineer_model(world: World, model: str) -> None:
    save_role(world.roles, "engineer", "claude", "zones", model=model)


def line(model: str) -> str:
    return f"Co-Authored-By: Claude ({model}) <noreply@anthropic.com>"


def test_a_model_that_changed_during_the_task(world: World) -> None:
    world.planned()
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(3)
    engineer_model(world, "claude-new")
    world.agents.good()
    world.steps(3)
    # No run uses this model.
    engineer_model(world, "claude-unused")
    world.steps(1)

    assert world.task().state == "merged"
    # The fake engineer writes its run id as the message of its commit.
    block = f"{CO_AUTHORS}\n{line('claude-new')}"
    assert world.github.merge_texts == [f"run-6\n\n{block}"]


def test_a_replaced_result_keeps_its_line(
    world: World, command: Callable[..., tuple[int, str]]
) -> None:
    world.save_config_with(max_attempts=1)
    world.planned()
    save_role(world.roles, "reviewer", "codex", [], model="codex-first")
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=CHANGES)
    world.steps(3)
    assert command("retry", "1", "--from", "implement")[0] == 0
    # The retry drops the review.
    assert world.store.task_runs(1, "review", current_only=True) == []
    save_role(world.roles, "reviewer", "codex", [], model="codex-second")
    world.agents.good()
    world.steps(4)

    assert world.task().state == "merged"
    first, second = (
        f"Co-Authored-By: Codex ({model}) <noreply@openai.com>"
        for model in ("codex-first", "codex-second")
    )
    assert world.github.merge_texts == [f"run-6\n\n{CO_AUTHORS}\n{first}\n{second}"]


def test_failed_runs_and_other_tasks_give_no_line(world: World) -> None:
    world.planned()
    engineer_model(world, "claude-broken")
    world.agents.add("engineer", "failed")
    world.steps(1)
    engineer_model(world, "claude-model")
    world.agents.good()
    # A second task, after the first one.
    world.add()
    world.steps(4)
    assert world.task().state == "merged"
    save_role(world.roles, "analyst", "codex", [], model="codex-second")
    world.agents.add("analyst", summary=SPEC)
    world.agents.add("architect", summary=DESIGN)
    world.agents.add("engineer")
    world.agents.add("check")
    world.agents.add("reviewer", summary=APPROVE)
    world.steps(6)

    assert world.task(2).state == "merged"
    second = "Co-Authored-By: Codex (codex-second) <noreply@openai.com>"
    assert world.github.merge_texts == [
        f"run-4\n\n{CO_AUTHORS}",
        f"run-9\n\n{second}\n{CLAUDE_LINE}\n{CODEX_LINE}",
    ]


def test_a_second_try_to_merge_adds_no_lines(world: World) -> None:
    world.planned()
    world.agents.good()
    world.github.fail = "merge"
    world.steps(4)
    assert world.task().state == "publish"
    world.github.fail = ""
    world.clock.time += timedelta(hours=1)
    world.steps(1)

    assert world.task().state == "merged"
    assert world.github.merge_texts == [f"run-3\n\n{CO_AUTHORS}"]
