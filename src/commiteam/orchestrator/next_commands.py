"""What the maintainer can do next with a task: only commands that the platform accepts
for its saved state and the present roles. No input and no output.

It is apart from restart.py, because revision.py imports that module.
"""

from datetime import datetime
from typing import NamedTuple

from commiteam.orchestrator.correction import can_correct
from commiteam.orchestrator.reserve import Hold, start_text
from commiteam.orchestrator.restart import (
    REVALIDATE,
    Command,
    Facts,
    can_review_again,
    choices,
    earlier_steps,
    reads_answer,
    validation_steps,
)
from commiteam.orchestrator.revision import command_refusal, saved_refusal
from commiteam.orchestrator.store import ACTIVE, FINISHED, State, Task
from commiteam.orchestrator.text import paused_until
from commiteam.runner.config import Workflow

NOT_CHECKED = (
    "`--from check` and `--from review` were not checked: that needs the repository, "
    "and `show` does not read it."
)


class NextStep(NamedTuple):
    # None for an action on GitHub.
    command: str | None
    effect: str


class NextSteps(NamedTuple):
    # What the maintainer reads before the list.
    remark: str | None
    steps: tuple[NextStep, ...]


def next_steps(
    task: Task,
    facts: Facts,
    workflow: Workflow,
    now: datetime,
    wait: Hold | None = None,
    roles_unusable: bool = False,
) -> NextSteps:
    """facts.open_conflict is True also if nobody can tell without the repository.
    wait: what holds back the agent of the next step. roles_unusable: the roles cannot
    be used now, so no command for a PR that needs them is listed."""
    if task.state in FINISHED:
        return NextSteps(_finished_remark(task), ())
    cancel = NextStep(f"cancel {task.id}", "stops the task")
    if task.state in ACTIVE:
        return NextSteps(_active_remark(task, now, wait, roles_unusable), (cancel,))
    if task.pull is not None:
        remark = _pull_roles_remark(task) if roles_unusable else None
        return NextSteps(remark, (*_pull_steps(task, roles_unusable), cancel))
    if task.waits_approval:
        remark = (
            f"Only `approve {task.id}` approves the plan. After the other commands, a "
            "new design waits for approval again while `approve_plan` is true."
        )
        return NextSteps(remark, (*_plan_steps(task, workflow), cancel))
    unproven = facts.open_conflict and validation_steps(
        task, facts._replace(open_conflict=False)
    )
    remark = NOT_CHECKED if unproven else None
    return NextSteps(remark, (*_restart_steps(task, facts, workflow), cancel))


def _finished_remark(task: Task) -> str:
    remark = "No command: the task is finished."
    if task.state == "cancelled" and task.pull is not None:
        remark = f"PR #{task.pull} may still be open on GitHub.\n{remark}"
    return remark


def _active_remark(
    task: Task, now: datetime, wait: Hold | None, roles_unusable: bool
) -> str:
    if task.waits_for is not None:
        return (
            f"The task waits for task {task.waits_for}. It starts by itself when that "
            "one is merged into the base branch and `run` runs."
        )
    pause = task.not_before if task.not_before and task.not_before > now else None
    if wait:
        return _wait_remark(wait, pause)
    # Publishing needs roles only to carry its work onto a moved base.
    if roles_unusable and task.state != "publish":
        return _roles_remark(pause)
    remark = _going_on_remark(pause)
    if not roles_unusable:
        return remark
    return (
        f"{remark} If the base branch moved, the loop first needs roles that can be "
        "used. `status` tells why they cannot be used now."
    )


def _roles_remark(pause: datetime | None) -> str:
    if pause is None:
        # The step can run at this moment, so this speaks only of new starts.
        return (
            "No new step that needs roles starts before the roles are correct. "
            "`status` tells why they cannot be used now. When they are correct, the "
            "loop goes on by itself while `run` runs."
        )
    until = paused_until(pause)
    return f"The task is {until}. `status` tells why the roles cannot be used."


def _going_on_remark(pause: datetime | None) -> str:
    if pause is None:
        return "The loop goes on by itself while `run` runs."
    return (
        f"The task is {paused_until(pause)}. Then the loop goes on by itself while "
        "`run` runs."
    )


def _wait_remark(wait: Hold, pause: datetime | None) -> str:
    remark = (
        "The loop goes on by itself while `run` runs and starts the next "
        f"{wait.agent} run at {start_text(wait.until)} at the earliest. To go on "
        "earlier, change or remove `reserve` in the configuration."
    )
    if pause is None:
        return remark
    return (
        f"The task is {paused_until(pause)}, and an agent still starts only at the "
        f"later time. {remark} Such a change does not shorten the pause."
    )


def _pull_roles_remark(task: Task) -> str:
    return (
        "The roles must be corrected first: no command that needs them works now. "
        f"`status` tells why they cannot be used. Then `show {task.id}` lists what "
        "is possible."
    )


def _pull_steps(task: Task, roles_unusable: bool) -> list[NextStep]:
    number = task.pull
    steps = [NextStep(None, f"Merge or close PR #{number} on GitHub.")]
    # `retry` and `send-back` for a PR load the roles first, and refuse wrong ones.
    if roles_unusable:
        return steps
    if can_review_again(task):
        steps.append(
            NextStep(f"retry {task.id}", "goes on with the review of the new commit")
        )
    if command_refusal(task) is None and saved_refusal(task) is None:
        effect = f"sends PR #{number} back to the engineer, feedback from stdin"
        steps.append(NextStep(f"send-back {task.id}", effect))
    return steps


def _plan_steps(task: Task, workflow: Workflow) -> list[NextStep]:
    """The commands for a plan that waits for approval."""
    effect = "approves the plan, the engineer starts with this design, takes no text"
    steps = [NextStep(f"approve {task.id}", effect)]
    commands: tuple[Command, ...] = ("answer", "retry")
    for command in commands:
        design = _plan_step(task, command, "design", workflow)
        same = f"{design.effect}, the same as `{design.command}`"
        steps.append(NextStep(f"{command} {task.id}", same))
        # The design first: it is the usual text to correct.
        steps.append(design)
        steps.append(_plan_step(task, command, "analyze", workflow))
    return steps


def _plan_step(
    task: Task, command: Command, step: State, workflow: Workflow
) -> NextStep:
    """Like _from_step, but it names who reads an answer without an analyst."""
    # The loop skips analyze then, and the restart has dropped the design.
    skipped = workflow.analyst is None and workflow.architect is not None
    if (command, step) == ("answer", "analyze") and skipped:
        effect = (
            "no analyst is configured, so the architect writes a new design with "
            "your answer from stdin, without its earlier one"
        )
        return NextStep(f"answer {task.id} --from {step}", effect)
    return _from_step(task, command, step, workflow)


def _restart_steps(task: Task, facts: Facts, workflow: Workflow) -> list[NextStep]:
    """retry and answer for a task without a PR that needs the maintainer."""
    steps = []
    if task.resume is not None and task.resume in earlier_steps(task):
        effect = f"goes on from the step {task.resume}"
        steps.append(NextStep(f"retry {task.id}", effect))
        if reads_answer(workflow, task.resume):
            effect = f"{effect} with your answer from stdin"
            steps.append(NextStep(f"answer {task.id}", effect))
    allowed = choices(task, facts)
    steps += [_from_step(task, "retry", step, workflow) for step in allowed]
    steps += [
        _from_step(task, "answer", step, workflow)
        for step in allowed
        # `answer --from` checks and reviews need a reviewer, not a role of the step.
        if (
            workflow.reviewer is not None
            if step in REVALIDATE
            else reads_answer(workflow, step)
        )
    ]
    return steps


def _from_step(
    task: Task, command: Command, step: State, workflow: Workflow
) -> NextStep:
    if command == "answer" and can_correct(task, step, workflow):
        return NextStep(f"answer {task.id} --from {step}", _correction_effect(step))
    if step in REVALIDATE:
        effect = f"judges the saved commit again from {step}, one attempt is left"
    elif step == "publish":
        effect = "publishes the saved commit"
    else:
        effect = f"starts again from {step}, drops its results and all later ones"
    if command == "answer":
        effect += ", with your answer from stdin"
    return NextStep(f"{command} {task.id} --from {step}", effect)


def _correction_effect(step: State) -> str:
    if step == "analyze":
        return (
            "starts again from analyze, the analyst corrects its saved specification "
            "with your answer from stdin, drops the design and all later results"
        )
    return (
        "starts again from design, the architect corrects its saved design with your "
        "answer from stdin, drops all later results"
    )
