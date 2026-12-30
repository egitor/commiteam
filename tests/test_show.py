"""The command `show`. The queue is real, there is no git, sandbox or GitHub."""

import io
import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from commiteam.orchestrator import git
from commiteam.orchestrator.__main__ import main
from commiteam.orchestrator.answers import Finding
from commiteam.orchestrator.base_move import rules_refusal
from commiteam.orchestrator.git_host import GitHost, Pull
from commiteam.orchestrator.open_pull import OpenPull
from commiteam.orchestrator.reason import (
    MARKERS_FEEDBACK,
    bad_spec_reason,
    check_reason,
    failure_reason,
    limit_reason,
    markers_reason,
    no_result_feedback,
    no_result_reason,
    plan_waits_note,
    questions_reason,
    review_reason,
)
from commiteam.orchestrator.show import _start_can_be_missing, task_text
from commiteam.orchestrator.step_result import StepEnd
from commiteam.orchestrator.store import (
    ORDER,
    BaseMove,
    Resolution,
    SqliteStore,
    State,
    Task,
    loop_lock,
    read_saved_task,
)
from commiteam.orchestrator.text import _list, _quote
from commiteam.runner.agents import AGENTS, read_result
from commiteam.runner.artifact import Artifact, Usage
from commiteam.runner.config import load_config
from commiteam.runner.run import _after_failed_exec
from commiteam.runner.sandbox import ExecFailed
from commiteam.runner.sbx import Sbx

FIXTURE = Path(__file__).parent / "fixtures/config"
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
BASE, HEAD = "b" * 40, "c" * 40
# Longer than the platform keeps in a note.
LONG = "the zero is lost in this place. " * 20 + "END"
CUT = "The platform cut this text. The full text was not saved."
NEXT = "## What you can do next"
ROLES_FIRST = "The roles must be corrected first"
NO_NEW_STEP = "No new step that needs roles starts before the roles are correct."


def artifact(
    run_id: str,
    role: str = "engineer",
    status: str = "ok",
    summary: str = "",
    **changes: Any,
) -> Artifact:
    values: dict[str, Any] = {
        "task_id": run_id,
        "role": role,
        "base_ref": "main",
        "status": status,
        "branch": None,
        "commits": [],
        "changed_paths": [],
        "summary": summary,
        "started_at": NOW,
        "duration_s": 61,
        "peak_memory_mb": None,
        "agent": "codex",
        "model": "gpt",
        "effort": "high",
        "usage": Usage(
            cost_usd=0.5,
            input_tokens=12000,
            output_tokens=2,
            limits={"five_hour": 0.12},
        ),
        "input_sha": HEAD,
    }
    return Artifact(**(values | changes))


def check_run(run_id: str, status: str = "ok", summary: str = "") -> Artifact:
    return artifact(
        run_id,
        "check",
        status,
        summary,
        agent="shell",
        model=None,
        effort=None,
        usage=None,
        command="make check",
    )


def verdict(*findings: tuple[str, str]) -> str:
    listed = [{"file": file, "problem": problem} for file, problem in findings]
    answer = "request_changes" if listed else "approve"
    return json.dumps({"verdict": answer, "findings": listed, "summary": "s"})


def review(run_id: str, *findings: tuple[str, str]) -> tuple[str, Artifact]:
    """The reason that the loop saves and the run of the reviewer behind it."""
    reason = review_reason([Finding(file=f, problem=p) for f, p in findings])
    return reason, artifact(run_id, "reviewer", summary=verdict(*findings))


class Queue:
    def __init__(
        self,
        tmp: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self.monkeypatch, self.capsys = monkeypatch, capsys
        self.state = tmp / "state"
        self.state.mkdir()
        self.root = tmp / "root"
        self.config_file = tmp / "config.yaml"
        self.config = yaml.safe_load((FIXTURE / "config.yaml").read_text())
        self.config |= {"repo": str(self.root), "state_dir": str(self.state)}
        # Any use of GitHub fails.
        self.config["github"]["token_command"] = ["false"]
        self.save_config()
        shutil.copytree(FIXTURE / "roles", tmp / "roles")
        self.path = self.state / "queue.db"
        self.store = SqliteStore(self.path, lambda: NOW)
        self.end = StepEnd(self.store, lambda: 3)

    def save_config(self, **workflow: Any) -> None:
        self.config["workflow"] |= workflow
        self.config_file.write_text(yaml.safe_dump(self.config))

    def add(self, title: str = "Add zero", text: str = "Support zero.") -> Task:
        return self.task(self.store.add(title, text))

    def task(self, id: int = 1) -> Task:
        return self.store.get(id)

    def set(self, **changes: Any) -> Task:
        assert self.store.update(self.task(), **changes)
        return self.task()

    def run_of(self, step: State, run: Artifact) -> None:
        """Save a run of this step and leave the task where it is."""
        task = self.task()
        self.set(state=step)
        assert self.store.update_with_run(self.task(), run, state=step)
        self.set(state=task.state)

    def fail(
        self,
        step: State,
        reason: str,
        run: Artifact | None,
        attempt: int = 0,
        **changes: Any,
    ) -> None:
        self.set(state=step, attempt=attempt)
        self.end.fail(self.task(), reason, "no_result", run=run, **changes)

    def ask(self, step: State, note: str, run: Artifact | None = None) -> None:
        self.set(state=step)
        self.end.move(
            self.task(), run=run, cause="blocked", state="needs_owner", note=note
        )

    def close_pull(self, how: str) -> None:
        opened = OpenPull(
            cast(GitHost, None),
            self.store,
            self.root,
            self.end,
            lambda: load_config(self.config_file),
        )
        assert how in ("closed", "merged")
        pull = Pull(cast(Any, how), self.task().head_sha or HEAD, "main", None, "")
        opened.closed(self.task(), pull)

    def command(self, *args: str, stdin: str = "") -> tuple[int, str, str]:
        self.capsys.readouterr()
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        code = main(["--config", str(self.config_file), *args])
        captured = self.capsys.readouterr()
        return code, captured.out, captured.err

    def show(self, *args: str, id: int = 1) -> str:
        code, out, err = self.command("show", str(id), *args)
        assert (code, err) == (0, "")
        return out


@pytest.fixture
def queue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Queue:
    return Queue(tmp_path, monkeypatch, capsys)


def commands(text: str) -> list[str]:
    last = text.split(f"\n{NEXT}\n")[1]
    return [
        line.strip().split("  # ")[0]
        for line in last.splitlines()
        if line.startswith("  ")
    ]


def waiting(text: str) -> str:
    return text.split("## What waits for the maintainer\n")[1].split(f"\n\n{NEXT}")[0]


def quoted(text: str) -> str:
    """The text without the marks of the quotes."""
    return "\n".join(line.removeprefix("> ") for line in text.splitlines())


def test_two_questions(queue: Queue) -> None:
    queue.add()
    questions = ["Which zero?", "For whom?"]
    answer = {"status": "questions", "spec": "", "questions": questions}
    run = artifact("run-1", "analyst", summary=json.dumps(answer))
    queue.ask("analyze", questions_reason(questions), run)

    assert queue.show() == (
        "Task 1: Add zero\n"
        "State: needs_owner\n"
        "\n"
        "## Text of the task\n"
        "> Support zero.\n"
        "\n"
        "## Specification and design\n"
        "Specification (analyst): none\n"
        "Design (architect): none\n"
        "\n"
        "## History\n"
        "analyze | analyst | model gpt, effort high | ok | time 0:01:01 | "
        "input tokens 12 000, output tokens 2 | cost 0.50 USD | "
        "limits 5-hour window 12%\n"
        "The cost is an estimate at API prices.\n"
        "\n"
        "## What waits for the maintainer\n"
        "Questions of the analyst (agent):\n"
        "> - Which zero?\n"
        "> - For whom?\n"
        "\n"
        "## What you can do next\n"
        "  retry 1  # goes on from the step analyze\n"
        "  answer 1  # goes on from the step analyze with your answer from stdin\n"
        "  retry 1 --from analyze  # starts again from analyze, drops its results "
        "and all later ones\n"
        "  answer 1 --from analyze  # starts again from analyze, drops its results "
        "and all later ones, with your answer from stdin\n"
        "  cancel 1  # stops the task\n"
    )


FINDINGS = (("a.py", LONG), ("b.py", f"{LONG}\nand a second line"))


def refused_review(queue: Queue, **task: Any) -> None:
    queue.add()
    queue.set(branch="agent/x", head_sha=HEAD, base_sha=BASE, **task)
    reason, run = review("run-1", *FINDINGS)
    queue.fail("review", reason, run, attempt=2, state="implement")


@pytest.mark.parametrize("end", ["none", "closed", "merged"])
def test_all_findings_of_the_last_review(queue: Queue, end: str) -> None:
    refused_review(queue, pull=None if end == "none" else 4)
    if end != "none":
        queue.close_pull(end)

    text = queue.show()

    part = waiting(text)
    for file, problem in FINDINGS:
        assert f"- {file}: {problem}" in quoted(part)
    assert "No attempts left (3 of 3). The last reason:" in part
    assert "Findings of the reviewer (agent):" in part
    assert CUT not in text
    assert ("PR #4 was closed without a merge." in part) == (end == "closed")
    assert ("Before the merge, it waited for a decision:" in part) == (end == "merged")


def test_merged_task(queue: Queue) -> None:
    queue.store.add("Add zero", "Support zero.", issue=9)
    queue.run_of("check", check_run("run-1"))
    queue.set(state="merged", branch="agent/x", head_sha=HEAD, pull=4)

    text = queue.show()

    assert text.startswith(
        "Task 1: Add zero\nState: merged\nIssue: #9\n"
        f"Branch: agent/x at {HEAD[:12]}\nPR: #4\n\n"
    )
    assert "check | check | no model | ok | time 0:01:01\n" in text
    assert waiting(text) == "Nothing waits for the maintainer."
    assert text.endswith(f"{NEXT}\nNo command: the task is finished.\n")


def test_cancelled_task_with_a_pull(queue: Queue) -> None:
    queue.add()
    queue.set(pull=4, note="An old note.")
    queue.set(state="cancelled")

    text = queue.show()

    assert "The last saved reason or note:" in waiting(text)
    assert "> An old note." in waiting(text)
    assert text.endswith(
        "PR #4 may still be open.\nNo command: the task is finished.\n"
    )


def test_old_note_keeps_its_words(queue: Queue) -> None:
    queue.add()
    queue.set(state="waits_merge", pull=4, note="Merge PR #4 on GitHub.")

    text = queue.show()

    assert "> Merge PR #4 on GitHub." in waiting(text)
    assert f"{NEXT}\nMerge or close PR #4.\n" in text


def test_new_task(queue: Queue) -> None:
    queue.add()

    text = queue.show()

    assert "> Support zero." in text
    assert "## History\nNo runs are saved." in text
    assert "Specification (analyst): none\nDesign (architect): none\n" in text
    assert "--full" not in text
    assert commands(text) == ["cancel 1"]


def test_task_that_waits_for_another_one(queue: Queue) -> None:
    queue.add()
    queue.store.add("Then one", "Support one.", after=1)

    text = queue.show(id=2)

    assert "Queue: waits for task 1\n" in text
    assert "The task waits for task 1." in text
    assert commands(text) == ["cancel 2"]


def test_paused_task(queue: Queue, monkeypatch: pytest.MonkeyPatch) -> None:
    later = datetime.now(UTC) + timedelta(days=1)
    queue.add()
    queue.set(not_before=later, note="Failure: no network")

    text = queue.show()

    until = f"paused until {later.astimezone():%d.%m %H:%M}"
    assert f"Queue: {until}\n" in text
    assert f"The task is {until}." in text
    assert commands(text) == ["cancel 1"]


def test_cancelled_task_that_was_paused(queue: Queue) -> None:
    queue.add()
    later = datetime.now(UTC) + timedelta(days=3)
    run = artifact("run-1", status="limit", summary=LONG)
    queue.end.pause(queue.task(), limit_reason(LONG), later, run)
    assert queue.command("cancel", "1")[0] == 0

    text = queue.show()

    assert "State: cancelled\n\n## Text of the task" in text
    assert "paused until" not in text


SENT_BACK_LINES = (
    "Queue: sent back by the maintainer\nPermission: may change protected files"
)


@pytest.mark.parametrize(
    "state, shown", [("needs_owner", True), ("merged", False), ("cancelled", False)]
)
def test_marks_of_a_sent_back_task(queue: Queue, state: State, shown: bool) -> None:
    queue.store.add("Add zero", "Support zero.", allow_protected=True)
    queue.set(state=state, owner_feedback="Also one.")

    text = queue.show()

    assert (f"State: {state}\n{SENT_BACK_LINES}\n\n" in text) == shown
    assert (f"State: {state}\n\n" in text) != shown


def test_specification_and_design(queue: Queue) -> None:
    queue.add()
    # Only a step after the design holds both texts without a correction.
    queue.set(spec="Zero is valid.\nAlso one.", design="Change a.py.")
    queue.set(state="implement")

    short = queue.show()
    full = queue.show("--full")

    assert "Specification (analyst): 24 characters" in short
    assert "Design (architect): 12 characters" in short
    assert "`show 1 --full` prints them." in short
    assert "Zero is valid." not in short and "Change a.py." not in short
    assert "## Specification (analyst)\n> Zero is valid.\n> Also one.\n" in full
    assert "## Design (architect)\n> Change a.py.\n" in full
    assert commands(full) == commands(short) == ["cancel 1"]
    assert full.endswith("  cancel 1  # stops the task\n")


@pytest.mark.parametrize(
    ("step", "earlier", "kept", "effect"),
    [
        (
            "analyze",
            "Specification (analyst)",
            "Design (architect)",
            "starts again from analyze, the analyst corrects its saved specification "
            "with your answer from stdin, drops the design and all later results",
        ),
        (
            "design",
            "Design (architect)",
            "Specification (analyst)",
            "starts again from design, the architect corrects its saved design with "
            "your answer from stdin, drops all later results",
        ),
    ],
)
def test_text_before_and_during_its_correction(
    queue: Queue, step: State, earlier: str, kept: str, effect: str
) -> None:
    saved_task(queue, "implement", commit=False)
    mark = "earlier text, waits for its correction"

    before = queue.show()

    assert f"  answer 1 --from {step}  # {effect}\n" in before
    assert (
        f"  retry 1 --from {step}  # starts again from {step}, drops its results "
        "and all later ones\n"
    ) in before
    assert mark not in before

    assert queue.command("answer", "1", "--from", step, stdin="Point 3.")[0] == 0
    short = queue.show()
    full = queue.show("--full")

    assert f"{earlier}: 1 characters, {mark}\n" in short
    assert f"## {earlier}\n{mark.capitalize()}\n> " in full
    assert f"{kept}: 1 characters, {mark}" not in short
    assert short.count(mark) == full.lower().count(mark) == 1


def test_answer_without_a_saved_text_starts_without_one(queue: Queue) -> None:
    queue.add()
    queue.set(state="needs_owner", resume="analyze", note="Which zero?")

    assert (
        "  answer 1 --from analyze  # starts again from analyze, drops its results "
        "and all later ones, with your answer from stdin\n"
    ) in queue.show()


def test_no_control_character_reaches_the_terminal(queue: Queue) -> None:
    bad = "\x1b[31mred\x07\x08\x00\x9b\u202e"
    lines = f"one\r\n## What you can do next\rtwo\u2028three {bad} Привет 👩‍💻\tend"
    queue.add(f"Add {bad} zero", lines)
    queue.set(spec=lines, branch=f"agent/{bad}")
    reason, _ = review("run-1", ("a.py", lines))
    run = artifact("run-1", "reviewer", summary=verdict(("a.py", lines)), model=bad)
    queue.fail("review", reason, run, attempt=2, state="implement")

    for text in (queue.show(), queue.show("--full")):
        assert not [c for c in text if c < " " and c not in "\n\t"]
        assert not set(text) & set("\x7f\x9b\u202e\u2028")
        assert "Привет 👩‍💻\tend" in text
        # Only the heading of the platform stands without a mark.
        assert text.count(f"\n{NEXT}\n") == 1
        assert f"\n> {NEXT}\n> two\n> three " in text


@pytest.mark.parametrize("id", [0, -1, 99, 10**30])
def test_unknown_number(queue: Queue, id: int) -> None:
    queue.add()

    code, out, err = queue.command("show", str(id))

    assert (code, out) == (1, "")
    assert err == f"Error: no task {id}. `status` shows the unfinished tasks.\n"


def test_no_queue_yet(queue: Queue) -> None:
    shutil.rmtree(queue.state)

    code, _, err = queue.command("show", "1")

    assert code == 1 and "no task 1" in err
    assert not queue.state.exists()


def test_unknown_values_are_not_zero(queue: Queue) -> None:
    queue.add()
    bare: dict[str, Any] = {"model": None, "effort": None, "usage": None}
    queue.run_of("analyze", artifact("run-1", "analyst", **bare))
    nothing = Usage(cost_usd=None, input_tokens=None, output_tokens=None, limits={})
    queue.run_of("design", artifact("run-2", "architect", usage=nothing))
    zero = Usage(cost_usd=0, input_tokens=0, output_tokens=0, limits={})
    queue.run_of("implement", artifact("run-3", usage=zero))
    small = Usage(cost_usd=0.001, input_tokens=1, output_tokens=1, limits={})
    queue.run_of("review", artifact("run-4", "reviewer", usage=small))
    queue.run_of("check", check_run("run-5", "failed"))

    lines = queue.show().split("## History\n")[1].split("\n\n")[0].splitlines()

    unknown = "input tokens unknown, output tokens unknown | cost unknown"
    assert lines[0] == (
        "analyze | analyst | model unknown, effort unknown | ok | time 0:01:01 | "
        f"{unknown}"
    )
    assert lines[1].endswith(unknown)
    assert lines[2].endswith("input tokens 0, output tokens 0 | cost 0.00 USD")
    assert lines[3].endswith("cost less than 0.01 USD")
    assert lines[4] == "check | check | no model | failed | time 0:01:01"


def test_failed_check(queue: Queue) -> None:
    queue.add()
    output = "exit code 2\n" + "a line of the output\n" * 80 + "test_zero failed"
    run = check_run("run-7", "failed", output)
    queue.fail("check", check_reason("failed", output), run, 2, state="implement")

    part = waiting(queue.show())

    assert output in quoted(part)
    assert "No attempts left (3 of 3)" in part
    assert "The check failed (role check, status failed)" in part
    assert "the queue keeps at most 2000 characters of it." in part
    log = queue.state / "tasks/run-7/agent.log"
    assert f"The full log: {log}" in part
    assert not log.exists()


@pytest.mark.parametrize(
    ("reason", "cut"),
    [
        (failure_reason(f"GitHub says: {LONG}"), True),
        (str(rules_refusal("main moved", [LONG])), True),
        ("A short text of an agent that ends with…", False),
        (f"Two lines\n{'x' * 480}…", False),
    ],
)
def test_cut_reason_without_a_run(queue: Queue, reason: str, cut: bool) -> None:
    queue.add()
    if reason.startswith("Failure"):
        queue.end.pause(queue.task(), reason, None)
    else:
        queue.ask("publish", reason)

    text = queue.show()

    note = queue.task().note
    assert note is not None
    assert _quote(note) in text
    assert (CUT in text) == cut


def test_old_findings_are_not_the_later_reason(queue: Queue) -> None:
    refused_review(queue)
    queue.ask("implement", "The branch agent/x changed outside the platform.")

    text = queue.show()

    assert "changed outside the platform" in waiting(text)
    assert "zero is lost" not in text


def test_run_saved_after_a_cancel(queue: Queue) -> None:
    queue.add()
    queue.set(note="An old note.")
    task = queue.set(state="review")
    queue.set(state="cancelled")
    _, run = review("run-1", ("a.py", "late"))
    assert not queue.store.update_with_run(task, run)

    text = queue.show()

    assert "review | reviewer | " in text
    assert "> An old note." in waiting(text) and "late" not in text


REFUSAL = "The branch has no change against the base commit.\n"


@pytest.mark.parametrize(
    ("status", "finding", "closed"),
    [
        ("failed", REFUSAL, False),
        ("failed", REFUSAL, True),
        ("timeout", "", False),
    ],
)
def test_engineer_without_a_result(
    queue: Queue, status: str, finding: str, closed: bool
) -> None:
    queue.add()
    queue.set(pull=4 if closed else None)
    # An accepted result with a finding is saved as failed, the run stays ok.
    run = artifact("run-1", status="ok" if finding else status, summary=LONG)
    feedback = f"{no_result_feedback(status, finding)}{_quote(LONG)}"
    reason = no_result_reason(status, finding, LONG)
    queue.fail("implement", reason, run, attempt=2, feedback=feedback)
    if closed:
        queue.close_pull("closed")

    part = waiting(queue.show())

    assert f"> {LONG}" in part and CUT not in part
    assert f"No clear result (role engineer, status {run.status})" in part
    assert (f"> {REFUSAL.strip()}\n" in part) == bool(finding)


def test_cut_list_of_files_of_the_engineer(queue: Queue) -> None:
    queue.add()
    finding = "These files still have conflict markers: a.md, b.md…\n"
    run = artifact("run-1", status="failed", summary="I kept it.")
    feedback = f"{no_result_feedback('failed', finding)}{_quote(run.summary)}"
    reason = no_result_reason("failed", finding, run.summary)
    queue.fail("implement", reason, run, feedback=feedback)

    part = waiting(queue.show())

    assert "> I kept it." in part
    assert "The platform cut this list. The full list was not saved." in part


@pytest.mark.parametrize(
    ("status", "reason", "lead"),
    [
        ("limit", limit_reason(LONG), "Subscription limit"),
        ("error", failure_reason(LONG), "Failure"),
    ],
)
def test_limit_and_failure_with_a_run(
    queue: Queue, status: str, reason: str, lead: str
) -> None:
    queue.add()
    run = artifact("run-1", "analyst", status, LONG)
    queue.end.pause(queue.task(), reason, None, run)

    part = waiting(queue.show())

    assert f"{lead} (role analyst, status {status})" in part
    assert f"> {LONG}" in part and CUT not in part


@pytest.mark.parametrize(
    ("step", "role", "who"),
    [
        ("analyze", "analyst", "the analyst"),
        ("design", "architect", "the architect"),
        ("review", "reviewer", "the reviewer"),
    ],
)
def test_unclear_answer(queue: Queue, step: State, role: str, who: str) -> None:
    queue.add()
    run = artifact("run-1", role, summary=LONG)
    reason = f"No clear answer from {who} (ok): {LONG}"
    queue.fail(step, reason, run, attempt=2)

    part = waiting(queue.show())

    assert f"No clear result (role {role}, status ok)" in part
    assert f"> {LONG}" in part and CUT not in part


@pytest.mark.parametrize("analyst", [True, False])
def test_all_problems_of_the_architect(queue: Queue, analyst: bool) -> None:
    queue.add()
    problems = [LONG, "No criteria."]
    answer = {"status": "bad_spec", "design": "", "problems": problems}
    run = artifact("run-1", "architect", summary=json.dumps(answer))
    if analyst:
        queue.fail("design", bad_spec_reason(problems), run, attempt=2)
    else:
        queue.ask("design", bad_spec_reason(problems), run)

    part = waiting(queue.show())

    assert _quote(_list(problems)) in part and CUT not in part
    assert "Problems that the architect (agent) found" in part


def test_all_files_with_conflict_markers(queue: Queue) -> None:
    queue.add()
    files = [f"packages/app/file_{number}.py" for number in range(40)]
    feedback = f"{MARKERS_FEEDBACK}{_list(files)}\n\n- not/a/file.py"
    queue.fail("check", markers_reason(files), None, 2, feedback=feedback)

    part = waiting(queue.show())

    assert _quote(_list(files)) in part
    assert "not/a/file.py" not in part and CUT not in part


def saved_task(
    queue: Queue, resume: State | None, *, commit: bool = True, passed: bool = False
) -> None:
    queue.add()
    queue.set(spec="s", design="d")
    if commit:
        queue.set(branch="agent/x", head_sha=HEAD, base_sha=BASE)
    if passed:
        queue.run_of("check", check_run("run-1"))
    queue.set(state="needs_owner", resume=resume, note="The maintainer must decide.")


@pytest.mark.parametrize("resume", [*ORDER, None])
@pytest.mark.parametrize(
    "case", ["all roles", "passed", "no reviewer", "no planners", "closed", "no commit"]
)
def test_the_listed_commands_are_the_accepted_ones(
    queue: Queue, resume: State | None, case: str
) -> None:
    saved_task(queue, resume, commit=case != "no commit", passed=case != "all roles")
    if case == "no reviewer":
        queue.save_config(reviewer=None)
    if case == "no planners":
        queue.save_config(analyst=None, architect=None)
    if case == "closed":
        queue.set(note="PR #4 was closed without a merge. The maintainer must decide.")
    before = queue.path.read_bytes()
    listed = commands(queue.show())
    possible = [
        f"{command} 1{start}"
        for command in ("retry", "answer")
        for start in ("", *(f" --from {step}" for step in ORDER))
    ]

    accepted = []
    for command in possible:
        queue.path.write_bytes(before)
        code, _, _ = queue.command(*command.split(), stdin="Zero.")
        if code == 0:
            accepted.append(command)

    assert sorted(listed) == sorted([*accepted, "cancel 1"])


def test_dropped_check_allows_no_review(queue: Queue) -> None:
    saved_task(queue, "review", passed=True)
    assert "retry 1 --from review" in commands(queue.show())

    assert queue.command("retry", "1", "--from", "check")[0] == 0
    queue.ask("check", "The maintainer must decide.")
    text = queue.show()

    assert "check | check | no model | ok" in text
    listed = commands(text)
    assert "retry 1 --from check" in listed and "answer 1 --from check" in listed
    assert not [command for command in listed if command.endswith("--from review")]
    assert queue.command("retry", "1", "--from", "review")[0] == 1


@pytest.mark.parametrize(
    ("state", "resume", "saved", "expected"),
    [
        ("needs_owner", "review", True, ["retry 1", "send-back 1", "cancel 1"]),
        ("needs_owner", "check", True, ["send-back 1", "cancel 1"]),
        ("needs_owner", "review", False, ["cancel 1"]),
        ("waits_merge", None, True, ["send-back 1", "cancel 1"]),
        ("waits_merge", None, False, ["cancel 1"]),
    ],
)
def test_commands_with_a_pull(
    queue: Queue,
    state: State,
    resume: State | None,
    saved: bool,
    expected: list[str],
) -> None:
    queue.add()
    if saved:
        queue.set(branch="agent/x", head_sha=HEAD, base_sha=BASE)
        queue.set(pull_branch="agent/x", pull_head=BASE)
    queue.set(state=state, resume=resume, pull=4, note="The PR waits.")
    task = queue.task()

    text = queue.show()

    assert commands(text) == expected
    assert f"{NEXT}\nMerge or close PR #4.\n" in text
    assert ("PR #4 waits for a merge." in text) == (state == "waits_merge")
    assert ROLES_FIRST not in text
    if "send-back 1" in expected:
        assert "send-back 1  # sends PR #4 back to the engineer, feedback from" in text

    sandbox = queue.config["sandboxes"].pop("shell")
    queue.save_config()
    wrong = queue.show()

    assert commands(wrong) == ["cancel 1"]
    assert wrong.split(f"{NEXT}\n")[1].splitlines() == [
        f"{ROLES_FIRST}: no command that needs them works now. `status` tells why "
        "they cannot be used. Then `show 1` lists what is possible.",
        "Merge or close PR #4.",
        "  cancel 1  # stops the task",
    ]
    # What `show` leaves out is what the platform refuses now, also with GitHub at hand.
    queue.monkeypatch.setattr(
        "commiteam.orchestrator.__main__._git_host", lambda _: cast(GitHost, None)
    )
    before = queue.path.read_bytes()
    for command in expected:
        if command != "cancel 1":
            code, _, err = queue.command(*command.split(), stdin="Zero.")
            assert code == 1 and "no sandbox for 'shell'" in err
    assert queue.path.read_bytes() == before

    queue.config["sandboxes"]["shell"] = sandbox
    queue.save_config()

    assert queue.show() == text
    assert queue.task() == task


def test_stopped_task_without_a_pull_with_wrong_roles(queue: Queue) -> None:
    queue.add()
    queue.ask("analyze", "Which zero?")
    usable = queue.show()
    del queue.config["sandboxes"]["shell"]
    queue.save_config()
    assert "no sandbox for 'shell'" in queue.command("status")[1]

    text = queue.show()

    assert ROLES_FIRST not in text
    assert {"retry 1", "answer 1"} <= set(commands(text))
    assert text == usable
    before = queue.path.read_bytes()
    for command in ("retry", "answer"):
        queue.path.write_bytes(before)
        assert queue.command(command, "1", stdin="Zero.")[0] == 0


def test_full_report_of_a_waiting_pull_with_wrong_roles(queue: Queue) -> None:
    saved_task(queue, "review")
    queue.set(pull=4, pull_branch="agent/x", pull_head=BASE)
    del queue.config["sandboxes"]["shell"]
    queue.save_config()

    text = queue.show("--full")

    assert ROLES_FIRST in text and commands(text) == ["cancel 1"]
    code, out, _ = queue.command("cancel", "1")
    assert code == 0 and "PR #4 stays open." in out


def test_base_warning_of_a_waiting_pull(queue: Queue) -> None:
    queue.add()
    queue.set(state="waits_merge", pull=4, base_warning="Warning: main moved.")

    part = waiting(queue.show())

    assert part.endswith("Warning of the platform:\n> Warning: main moved.")


def conflicted(queue: Queue, resolution: str | None = None) -> None:
    saved_task(queue, "implement")
    decision = Resolution(run_id="run-0", commit=resolution) if resolution else None
    move = BaseMove(
        base="main",
        old_base=BASE,
        new_base="d" * 40,
        old_head="e" * 40,
        commit="f" * 40,
        conflicts=("a.py",),
        pull=None,
        resolution=decision,
    )
    queue.set(base_moves=(move,))


@pytest.mark.parametrize(
    ("resolution", "checked", "proven"),
    [
        (None, False, False),
        (BASE, False, False),
        (HEAD, False, True),
        (BASE, True, True),
    ],
)
def test_conflict_that_the_queue_cannot_prove_closed(
    queue: Queue,
    monkeypatch: pytest.MonkeyPatch,
    resolution: str | None,
    checked: bool,
    proven: bool,
) -> None:
    def no_git(*args: object, **more: object) -> None:
        raise AssertionError("show must not read the repository")

    conflicted(queue, resolution)
    if checked:
        queue.run_of("check", check_run("run-1", "failed"))
    for name in ("new_lines", "tip", "tree"):
        monkeypatch.setattr(git, name, no_git)

    text = queue.show()

    assert ("retry 1 --from check" in commands(text)) == proven
    assert ("were not checked" in text) != proven
    assert {"retry 1", "retry 1 --from analyze", "cancel 1"} <= set(commands(text))


def test_works_while_the_loop_runs_and_changes_nothing(queue: Queue) -> None:
    saved_task(queue, "check")
    before = queue.path.read_bytes()

    with loop_lock(queue.state) as free:
        assert free
        files = sorted(queue.state.iterdir())
        first = queue.show()

    assert queue.show() == first
    assert queue.path.read_bytes() == before
    assert sorted(queue.state.iterdir()) == files


def test_older_queue_is_left_as_it_is(queue: Queue) -> None:
    queue.add()
    with closing(sqlite3.connect(queue.path, autocommit=True)) as connection:
        connection.execute("ALTER TABLE tasks DROP COLUMN platform_commits")
        connection.execute("PRAGMA user_version = 7")
    before = queue.path.read_bytes()

    code, _, err = queue.command("show", "1")

    assert code == 1
    assert "needs an upgrade" in err and "run `status`" in err
    assert queue.path.read_bytes() == before
    assert list(queue.state.iterdir()) == [queue.path]
    assert queue.command("status")[0] == 0
    assert "Task 1: Add zero" in queue.show()


def test_newer_queue(queue: Queue) -> None:
    queue.add()
    with closing(sqlite3.connect(queue.path, autocommit=True)) as connection:
        connection.execute("PRAGMA user_version = 99")

    code, _, err = queue.command("show", "1")

    assert code == 1 and "from a newer version of the platform" in err


# Writes so much that SQLite puts a part into the file, and ends without a commit.
CRASHED_WRITER = """
import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1], autocommit=True)
connection.execute("PRAGMA cache_size = 1")
connection.execute("BEGIN IMMEDIATE")
connection.execute("UPDATE tasks SET state = 'cancelled', text = ?", ("x" * 500_000,))
os._exit(0)
"""


def test_after_a_crash_of_a_writer(queue: Queue) -> None:
    queue.add()
    subprocess.run([sys.executable, "-c", CRASHED_WRITER, str(queue.path)], check=True)
    assert queue.path.with_name("queue.db-journal").exists()

    text = queue.show()

    assert "State: analyze\n" in text and "> Support zero." in text


# A part of a saved log that is missing

STARTED = '{"type":"thread.started"}'
REJECTED = '{"type":"rate_limit_event","rate_limit_info":{"status":"rejected"}}'
MISSING = "The start of the log can be missing"


def log_of(length: int, first: str = STARTED) -> str:
    """A log of this many characters that ends with a line break."""
    start = f"{first}\nthe first line\n"
    return start + ("ä line of the log\n" * length)[: length - len(start) - 1] + "\n"


def saved_summary(code: int, log: str, agent: str = "codex") -> tuple[str, str]:
    """The status and the summary as the runner saves them."""
    outcome = read_result(AGENTS[agent], code, log, NOW)
    return outcome.status, outcome.summary


def full_log(queue: Queue, run_id: str) -> str:
    return f"The full log: {queue.state / 'tasks' / run_id / 'agent.log'}"


def without_result(queue: Queue, run_id: str, status: str, summary: str) -> None:
    """Save the run of an engineer and the note that the loop saves for it."""
    run = artifact(run_id, status=status, summary=summary)
    feedback = f"{no_result_feedback(status, '')}{_quote(summary)}"
    reason = no_result_reason(status, "", summary)
    queue.fail("implement", reason, run, attempt=2, feedback=feedback)


def test_long_log_without_a_result(queue: Queue) -> None:
    queue.add()
    status, earlier = saved_summary(1, log_of(3000))
    queue.run_of("implement", artifact("run-0", status=status, summary=earlier))
    log = log_of(6642)
    status, summary = saved_summary(0, log)
    without_result(queue, "run-1", status, summary)

    part = waiting(queue.show())

    assert status == "failed" and len(log) == 6642
    assert _quote(summary) in part and "the first line" not in part
    assert f"\n{MISSING}: " in part
    assert full_log(queue, "run-1") in part and "run-0" not in part
    assert not (queue.state / "tasks").exists()


def test_short_log_without_a_result(queue: Queue) -> None:
    queue.add()
    without_result(queue, "run-1", *saved_summary(1, log_of(200)))

    text = queue.show()

    assert "the agent gave no result" in text
    assert MISSING not in text and "The full log:" not in text


@pytest.mark.parametrize(
    ("length", "missing"), [(1899, False), (1900, True), (2000, True)]
)
def test_length_of_a_saved_log(length: int, missing: bool) -> None:
    # Without a line break at the end, which the runner would remove.
    log = log_of(length + 1).removesuffix("\n")
    status, summary = saved_summary(1, log)
    start = "exit code 1\nthe agent gave no result\n"
    assert len(summary.removeprefix(start)) == length

    run = artifact("run-1", status=status, summary=summary)

    assert _start_can_be_missing(run) == missing


def test_long_message_of_an_agent_is_not_a_log() -> None:
    # The words of the runner, and more characters than it keeps of a log.
    message = "the agent gave no result\n" + "x" * 2001
    event = {"type": "turn.failed", "error": {"message": message}}
    status, summary = saved_summary(1, json.dumps(event))
    assert summary == f"exit code 1\n{message}"

    run = artifact("run-1", status=status, summary=summary)

    assert not _start_can_be_missing(run)


def test_message_that_quotes_the_words_of_the_runner_is_not_a_log() -> None:
    # After the quoted words, as many characters as a log that was cut.
    message = "The last run ended so:\nthe agent gave no result\n" + "x" * 1950
    event = {"type": "turn.failed", "error": {"message": message}}
    status, summary = saved_summary(1, json.dumps(event))
    assert summary == f"exit code 1\n{message}"

    run = artifact("run-1", status=status, summary=summary)

    assert not _start_can_be_missing(run)


@pytest.mark.parametrize("start", ["", "the agent gave no result\n"])
def test_long_answer_is_not_a_log(start: str) -> None:
    answer = start + "x" * 1950

    assert not _start_can_be_missing(artifact("run-1", "analyst", summary=answer))


def sbx_exec_failed(queue: Queue, log: str) -> tuple[str, str]:
    """The status and the summary that the runner saves if `sbx exec` fails."""

    def fail(*args: Any, stdout: Any, **more: Any) -> subprocess.CompletedProcess[str]:
        stdout.write(log.encode())
        return subprocess.CompletedProcess(args, 125)

    with queue.monkeypatch.context() as patched:
        patched.setattr(subprocess, "run", fail)
        end = Sbx(cast(Any, None)).run(
            "name", [], stdin="", minutes=1, log_file=queue.state / "sbx.log"
        )
    assert isinstance(end, ExecFailed)
    outcome, _ = _after_failed_exec(AGENTS["codex"], end, log, NOW)
    return outcome.status, outcome.summary


@pytest.mark.parametrize(
    ("form", "lead"),
    [
        ("no event", "Failure"),
        ("limit", "Subscription limit"),
        ("sbx", "Failure"),
    ],
)
def test_long_log_of_an_error_or_a_limit(queue: Queue, form: str, lead: str) -> None:
    queue.add()
    if form == "no event":
        status, summary = saved_summary(0, log_of(3000, "no login"))
    elif form == "limit":
        status, summary = saved_summary(1, log_of(3000, REJECTED), "claude")
    else:
        status, summary = sbx_exec_failed(queue, log_of(3000))
    run = artifact("run-1", "analyst", status, summary)
    reason = limit_reason if status == "limit" else failure_reason
    queue.end.pause(queue.task(), reason(summary), None, run)

    part = waiting(queue.show())

    assert f"{lead} (role analyst, status {status})" in part
    assert MISSING in part and full_log(queue, "run-1") in part


def test_long_log_without_a_run_names_no_file(queue: Queue) -> None:
    queue.add()
    _, summary = saved_summary(0, log_of(3000, "no login"))
    queue.end.pause(queue.task(), failure_reason(summary), None)

    text = queue.show()

    assert "the agent gave no result" in text
    assert MISSING not in text and "The full log:" not in text


# A check that did not end in the normal way

OUTPUT = "Output of the command"
END_ONLY = "This is only the end of the output"


def failed_check(queue: Queue, status: str, summary: str) -> str:
    queue.add()
    run = check_run("run-7", status, summary)
    reason = check_reason(status, summary)
    queue.fail("check", reason, run, 2, state="implement")
    return waiting(queue.show())


@pytest.mark.parametrize(
    "message",
    ["stopped after 5 min", "the sandbox did not answer after 5 min"],
)
def test_check_over_its_time_limit(queue: Queue, message: str) -> None:
    part = failed_check(queue, "timeout", message)

    assert (
        "The time limit ended the check (role check, status timeout). Message of "
        f"the platform:\n> {message}\n{full_log(queue, 'run-7')}"
    ) in part
    assert OUTPUT not in part and END_ONLY not in part


def test_output_that_speaks_of_a_time_limit(queue: Queue) -> None:
    part = failed_check(queue, "failed", "exit code 1\nstopped after 5 min")

    assert f"The check failed (role check, status failed). {OUTPUT}:" in part
    assert END_ONLY in part and full_log(queue, "run-7") in part
    assert "The time limit" not in part


# The pause of a PR that waits for the merge


def waiting_pull(queue: Queue, not_before: datetime | None) -> None:
    queue.add()
    queue.set(state="waits_merge", pull=4, note="The PR waits.", not_before=not_before)


def test_pause_of_a_waiting_pull_as_in_status(queue: Queue) -> None:
    later = datetime.now(UTC) + timedelta(days=1)
    waiting_pull(queue, later)
    queue.store.add("Then one", "Support one.")
    code, status, _ = queue.command("status")
    before = queue.path.read_bytes()

    text = queue.show()

    until = f"paused until {later.astimezone():%d.%m %H:%M}"
    assert code == 0 and f"| PR #4 | {until} |" in status
    assert f"PR: #4\nQueue: {until}\n\n" in text
    assert "PR #4 waits for a merge." in text and "> The PR waits." in text
    assert commands(text) == ["cancel 1"]
    assert "paused until" not in queue.show(id=2)
    assert queue.path.read_bytes() == before


@pytest.mark.parametrize("ago", [None, timedelta(0), timedelta(days=1)])
def test_waiting_pull_without_a_pause(queue: Queue, ago: timedelta | None) -> None:
    waiting_pull(queue, None if ago is None else NOW - ago)

    text = task_text(
        read_saved_task(queue.path, 1),
        load_config(queue.config_file).workflow,
        queue.state,
        NOW,
        full=False,
    )

    assert "PR #4 waits for a merge." in text
    assert "Queue:" not in text and "paused until" not in text


@pytest.mark.parametrize("issue", [None, 9])
def test_heading_of_the_text_names_no_author(queue: Queue, issue: int | None) -> None:
    queue.store.add("Add zero", "Support zero.", issue=issue)

    for text in (queue.show(), queue.show("--full")):
        assert "\n\n## Text of the task\n> Support zero.\n\n" in text
        assert ("Issue: #9\n" in text) == (issue is not None)


def test_help_lists_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])

    assert "show everything about one task" in capsys.readouterr().out


def test_upgraded_queue_shows_new_runs_as_before(queue: Queue) -> None:
    saved_task(queue, "check")
    with closing(sqlite3.connect(queue.path, autocommit=True)) as connection:
        connection.execute("PRAGMA user_version = 8")
    assert queue.command("status")[0] == 0
    # The digest is about the week of this clock.
    queue.monkeypatch.setattr(
        "commiteam.orchestrator.__main__.SqliteStore",
        lambda path: SqliteStore(path, lambda: NOW + timedelta(hours=1)),
    )
    used = Usage(
        cost_usd=None,
        input_tokens=None,
        output_tokens=None,
        limits={"five_hour": 0.48, "seven_day": 0.61},
        limit_resets={"five_hour": NOW + timedelta(hours=5)},
    )
    run = artifact("run-reset", agent="claude", usage=used)
    queue.run_of("implement", run)

    code, status, _ = queue.command("status")
    assert code == 0 and "5-hour window: 48% used, resets at " in status
    assert "limits 5-hour window 48%, week 61%" in queue.show()
    code, digest, _ = queue.command("digest")
    assert code == 0
    expected = "Subscription limits of claude, weekly maximum: 5-hour window 48%"
    assert f"{expected}, week 61%" in digest


def test_each_codex_run_shows_only_its_own_shares(queue: Queue) -> None:
    saved_task(queue, "check")
    for run_id, limits in (
        ("run-week", {"seven_day": 0.19}),
        ("run-five", {"five_hour": 0.0}),
    ):
        used = Usage(cost_usd=None, input_tokens=1, output_tokens=1, limits=limits)
        queue.run_of("implement", artifact(run_id, agent="codex", usage=used))

    text = queue.show()

    assert "limits week 19%" in text and "limits 5-hour window 0%" in text
    assert text.count("limits ") == 2


# The wait for the part of the subscription that is kept for the maintainer

WAIT = "no new claude run starts before"


def reserved_queue(queue: Queue, *, roles: bool = True) -> None:
    """A task in design, whose architect is Claude. The share over the value is from
    a run of another task."""
    queue.config["reserve"] = {
        "seven_day": {"used_percent": 80, "hours_before_reset": 24}
    }
    queue.save_config()
    if not roles:
        shutil.rmtree(queue.config_file.parent / "roles")
    usage = Usage(
        cost_usd=None,
        input_tokens=None,
        output_tokens=None,
        limits={"seven_day": 0.85},
        limit_resets={"seven_day": datetime.now(UTC) + timedelta(days=3)},
    )
    queue.add()
    queue.run_of("design", artifact("old", "architect", agent="claude", usage=usage))
    queue.set(state="cancelled")
    queue.add("Next")
    assert queue.store.update(queue.task(2), state="design")


def test_wait_for_the_reserve(queue: Queue) -> None:
    reserved_queue(queue)
    before = queue.path.read_bytes()
    text = queue.show(id=2)
    assert f"Queue: {WAIT}" in text and "week 85% used" in text
    remark = text.split(NEXT)[1]
    assert (
        "goes on by itself while `run` runs" in remark and "at the earliest" in remark
    )
    assert queue.path.read_bytes() == before
    assert WAIT not in queue.show(id=1)


def test_task_without_the_turn_does_not_wait(queue: Queue) -> None:
    reserved_queue(queue)
    queue.add("Later")
    assert WAIT not in queue.show(id=3)

    # With the same next agent, only the turn makes the difference.
    assert queue.store.update(queue.task(3), state="design")
    assert WAIT in queue.show(id=2)
    assert WAIT not in queue.show(id=3)
    assert queue.command("cancel", "2")[0] == 0
    assert WAIT in queue.show(id=3)


@pytest.mark.parametrize("roles", [True, False], ids=["usable", "unusable"])
def test_pause_with_a_reserve(queue: Queue, roles: bool) -> None:
    reserved_queue(queue, roles=roles)
    pause = datetime.now(UTC) + timedelta(hours=2)
    assert queue.store.update(queue.task(2), not_before=pause)
    text = queue.show(id=2)
    assert "paused until" in text and "Then the loop goes on" not in text
    assert (WAIT in text) == roles
    assert ("`status` tells why the roles cannot be used" in text) != roles

    code, status, _ = queue.command("status")
    assert code == 0 and (WAIT in status) == roles
    code, digest, _ = queue.command("digest")
    assert code == 0 and (WAIT in digest) == roles


@pytest.mark.parametrize("paused", [False, True])
@pytest.mark.parametrize("step", ["check", "publish"])
def test_step_while_run_would_refuse_the_roles(
    queue: Queue, step: State, paused: bool
) -> None:
    del queue.config["sandboxes"]["shell"]
    queue.save_config()
    queue.add()
    pause = datetime.now(UTC) + timedelta(hours=2) if paused else None
    queue.set(state=step, not_before=pause)
    before = queue.path.read_bytes()

    text = queue.show()
    assert queue.show() == text
    assert queue.path.read_bytes() == before
    remark = text.split(NEXT)[1]
    code, status, _ = queue.command("status")

    assert code == 0 and "no sandbox for 'shell'" in status
    assert "`status` tells why" in remark
    assert ("paused until" in remark) == paused
    # Publishing needs roles only if the base branch moved.
    goes_on = "goes on by itself while `run` runs" in remark
    assert goes_on == (step == "publish" or not paused)
    assert (NO_NEW_STEP in remark) == (step == "check" and not paused)
    assert ("If the base branch moved" in remark) == (step == "publish")


@pytest.mark.parametrize("roles", ["usable", "forbidden"])
def test_pause_that_another_model_ended(queue: Queue, roles: str) -> None:
    folder = queue.config_file.parent / "roles"
    queue.add()
    queue.set(state="review")
    pause = datetime.now(UTC) + timedelta(days=5)
    limit = artifact("old", "reviewer", "limit", agent="codex", model="old-model")
    queue.end.pause(queue.task(), "Subscription limit: later", pause, limit, "limit")
    if roles == "forbidden":
        shutil.copy(folder / "engineer.yaml", folder / "reviewer.yaml")
    before = queue.path.read_bytes()

    text = queue.show()

    assert "paused until" not in text
    remark = text.split(NEXT)[1]
    assert (NO_NEW_STEP in remark) == (roles == "forbidden")
    assert ("The loop goes on by itself" in remark) == (roles == "usable")
    assert queue.path.read_bytes() == before


def waiting_plan(queue: Queue, spec: str | None = "Zero is valid.") -> None:
    queue.save_config(approve_plan=True, analyst="analyst" if spec else None)
    queue.add()
    queue.set(
        spec=spec,
        design="Change a.py.",
        state="needs_owner",
        resume="design",
        plan_ready=True,
        note=plan_waits_note(spec),
    )


def test_a_plan_that_waits_for_approval(queue: Queue) -> None:
    waiting_plan(queue)

    text = queue.show()

    assert (
        "Specification (analyst): 14 characters\n"
        "Design (architect): 12 characters\n"
        "`show 1 --full` prints them.\n"
    ) in text
    assert "> The plan waits for approval: the specification and the design." in text
    assert text.split(f"\n{NEXT}\n")[1].startswith(
        "Only `approve 1` approves the plan. After the other commands, a new design "
        "waits for approval again while `approve_plan` is true.\n"
        "  approve 1  # approves the plan, the engineer starts with this design, "
        "takes no text\n"
        "  answer 1  # starts again from design, the architect corrects its saved "
        "design with your answer from stdin, drops all later results, the same as "
        "`answer 1 --from design`\n"
    )
    full = queue.show("--full")
    assert "> Zero is valid." in full and "> Change a.py." in full
    assert "correction" not in full.split(f"\n{NEXT}\n")[0]
    code, status, _ = queue.command("status")
    assert code == 0
    assert "The plan waits for approval: the specification and the design." in status


@pytest.mark.parametrize("spec", ["Zero is valid.", None])
def test_the_listed_commands_for_a_plan_are_the_accepted_ones(
    queue: Queue, spec: str | None
) -> None:
    waiting_plan(queue, spec)
    before = queue.path.read_bytes()
    listed = commands(queue.show())
    possible = ["approve 1"] + [
        f"{command} 1{start}"
        for command in ("retry", "answer")
        for start in ("", *(f" --from {step}" for step in ORDER))
    ]

    accepted = []
    for command in possible:
        queue.path.write_bytes(before)
        code, _, _ = queue.command(*command.split(), stdin="Zero.")
        if code == 0:
            accepted.append(command)

    assert sorted(listed) == sorted([*accepted, "cancel 1"])


def test_a_plan_without_an_analyst_names_who_reads_the_answer(queue: Queue) -> None:
    waiting_plan(queue, None)

    text = queue.show()

    assert "Specification (analyst): none\n" in text
    assert "> The plan waits for approval: the design." in text
    assert (
        "answer 1 --from analyze  # no analyst is configured, so the architect writes "
        "a new design with your answer from stdin, without its earlier one\n"
    ) in text
