"""The decisions of the publish step, without input and output."""

from datetime import UTC, datetime
from typing import Any, Literal

import pytest

from commiteam.orchestrator.git_host import Pull
from commiteam.orchestrator.open_pull import can_lag, identity_refusal, lag_pause
from commiteam.orchestrator.publish import (
    Proof,
    carries_forward,
    commit_on_pull,
    confirms,
    describes,
    expected_commit,
    has_kept_merge,
    has_unsaved_commit,
    merge_or_wait,
    merged_text,
    merged_title,
    missing_step,
    nothing_to_publish,
    pull_problem,
    pull_title,
    step_after_check,
    still_shows_earlier,
    takes_update,
    update_action,
    update_refusal,
    waiting_note,
)
from commiteam.orchestrator.store import BaseMove, Resolution, Task
from commiteam.runner.artifact import Artifact

BASE, HEAD, OTHER = "a" * 40, "b" * 40, "c" * 40
EARLIER = "d" * 40
NOW = datetime(2026, 1, 1, tzinfo=UTC)
BODY = "First line.\nSecond line."
PROVEN = Proof(checked=True, approved=True, reviewer=True)
NO_CHECK = Proof(checked=False, approved=True, reviewer=True)
NO_APPROVAL = Proof(checked=True, approved=False, reviewer=True)
NO_REVIEWER = Proof(checked=True, approved=False, reviewer=False)
NO_REVIEWER_OLD_APPROVAL = Proof(checked=True, approved=True, reviewer=False)
NOTHING = Proof(checked=False, approved=False, reviewer=True)
NO_PROOF_NOTE = "This commit has no check or review. The PR waits for the maintainer."
PROTECTED_NOTE = (
    "Protected or closed files changed: 1. "
    "The PR waits for the maintainer, only the maintainer merges it."
)


def task(**values: Any) -> Task:
    fields: dict[str, Any] = {
        "id": 7,
        "title": "Title",
        "text": "Text",
        "issue": None,
        "allow_protected": False,
        "waits_for": None,
        "state": "publish",
        "resume": None,
        "attempt": 1,
        "spec": None,
        "design": None,
        "branch": "agent/work",
        "head_sha": HEAD,
        "base_sha": BASE,
        "base_moves": (),
        "platform_commits": (),
        "plan_ready": False,
        "feedback": None,
        "pull": None,
        "owner_feedback": None,
        "owner_history": (),
        "pull_branch": None,
        "pull_head": None,
        "manual_merge": False,
        "return_order": None,
        "note": None,
        "base_warning": None,
        "not_before": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    return Task(**fields | values)


def pull(
    state: Literal["open", "merged", "closed"] = "open",
    head: str = HEAD,
    base: str = "main",
    body: str = BODY,
) -> Pull:
    return Pull(state=state, head=head, base=base, mergeable=True, body=body)


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, False),
        ({"owner_feedback": "Change it."}, True),
        ({"pull_head": HEAD}, True),
        ({"owner_feedback": "Change it.", "pull_head": HEAD}, True),
    ],
)
def test_takes_update(values: dict[str, Any], expected: bool) -> None:
    assert takes_update(task(pull=1, **values)) is expected


@pytest.mark.parametrize(
    ("proof", "step"),
    [
        (NO_CHECK, "check"),
        (NOTHING, "check"),
        (NO_APPROVAL, "review"),
        (PROVEN, None),
        (NO_REVIEWER, None),
        (NO_REVIEWER_OLD_APPROVAL, None),
    ],
)
def test_a_task_without_a_pull_goes_back_for_a_missing_proof(
    proof: Proof, step: str | None
) -> None:
    assert missing_step(task(), proof) == step


@pytest.mark.parametrize("proof", [NO_CHECK, NOTHING, NO_APPROVAL, PROVEN])
def test_an_open_pull_goes_back_to_no_step(proof: Proof) -> None:
    assert missing_step(task(pull=1), proof) is None


@pytest.mark.parametrize(
    ("proof", "moved", "expected"),
    [
        (PROVEN, True, True),
        (NO_REVIEWER, True, True),
        (NO_CHECK, True, False),
        (NO_APPROVAL, True, False),
        (PROVEN, False, False),
        (NO_REVIEWER, False, False),
    ],
)
def test_carries_forward(proof: Proof, moved: bool, expected: bool) -> None:
    assert carries_forward(proof, moved) is expected


def test_a_proven_commit_is_merged_automatically() -> None:
    assert merge_or_wait(task(pull=1), PROVEN, [], "auto") == "merge"


def test_the_owner_merges_a_proven_commit_of_a_manual_project() -> None:
    assert merge_or_wait(task(pull=1), PROVEN, [], "manual") == "wait"


@pytest.mark.parametrize(
    ("values", "proof", "protected"),
    [
        ({}, NO_CHECK, []),
        ({}, NO_APPROVAL, []),
        ({}, NO_REVIEWER, []),
        ({}, NO_REVIEWER_OLD_APPROVAL, []),
        ({"manual_merge": True}, PROVEN, []),
        ({"owner_feedback": "Change it."}, PROVEN, []),
        ({}, PROVEN, ["Makefile"]),
    ],
    ids=[
        "no passed check",
        "no approval",
        "no reviewer",
        "no reviewer, earlier approval",
        "manual merge",
        "sent back",
        "protected files",
    ],
)
def test_the_owner_merges(
    values: dict[str, Any], proof: Proof, protected: list[str]
) -> None:
    assert merge_or_wait(task(pull=1, **values), proof, protected, "auto") == "wait"


@pytest.mark.parametrize(
    ("proof", "protected", "note"),
    [
        (NO_CHECK, [], NO_PROOF_NOTE),
        (NO_APPROVAL, [], NO_PROOF_NOTE),
        (NO_REVIEWER, [], None),
        (NO_REVIEWER_OLD_APPROVAL, [], None),
        (PROVEN, [], None),
        (PROVEN, ["Makefile"], PROTECTED_NOTE),
        (NO_REVIEWER, ["Makefile"], PROTECTED_NOTE),
        (NO_CHECK, ["Makefile"], f"{PROTECTED_NOTE} {NO_PROOF_NOTE}"),
    ],
)
def test_waiting_note(proof: Proof, protected: list[str], note: str | None) -> None:
    assert waiting_note(proof, protected) == note


@pytest.mark.parametrize(
    ("found", "problem"),
    [
        (pull(), None),
        (pull(state="merged"), "ended"),
        (pull(state="closed", base="other", head=OTHER), "ended"),
        (pull(base="other"), "other_base"),
        (pull(base="other", head=OTHER), "other_base"),
        (pull(head=OTHER), "other_head"),
    ],
)
def test_pull_problem(found: Pull, problem: str | None) -> None:
    assert pull_problem(found, "main", HEAD) == problem


@pytest.mark.parametrize(
    ("text", "expected"),
    [(BODY, True), (BODY.replace("\n", "\r\n"), True), ("Other text.", False)],
)
def test_describes(text: str, expected: bool) -> None:
    assert describes(pull(body=text), BODY) is expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (pull(), True),
        (pull(body=BODY.replace("\n", "\r\n")), True),
        (pull(body="Old text."), False),
        (pull(state="closed", body="Old text."), True),
        (pull(head=OTHER, body="Old text."), True),
        (pull(base="other", body="Old text."), True),
    ],
)
def test_confirms(answer: Pull, expected: bool) -> None:
    assert confirms(pull(body="Old text."), answer, BODY) is expected


def move(reasons: tuple[str, ...] | None = None, resolved: bool = True) -> BaseMove:
    resolution = Resolution(run_id="run", commit=HEAD, reasons=reasons)
    return BaseMove(
        base="main",
        old_base="1" * 40,
        new_base=BASE,
        old_head="2" * 40,
        commit=HEAD,
        conflicts=(),
        pull=None,
        resolution=resolution if resolved else None,
    )


@pytest.mark.parametrize(
    ("moves", "expected"),
    [
        ((), False),
        ((move(resolved=False),), False),
        ((move(reasons=None),), False),
        ((move(reasons=("It is right.",)),), True),
        ((move(reasons=()),), True),
        ((move(reasons=("It is right.",)), move(resolved=False)), False),
        ((move(resolved=False), move(reasons=("It is right.",))), True),
    ],
)
def test_has_kept_merge(moves: tuple[BaseMove, ...], expected: bool) -> None:
    assert has_kept_merge(task(base_moves=moves)) is expected


UNCHANGED = (
    f"The work has no change against main at {BASE[:12]}, so there is nothing to "
    "publish. The branch agent/work and the decisions about it are kept. "
)


@pytest.mark.parametrize(
    ("values", "end"),
    [
        ({}, "Use `cancel 7` or `retry 7 --from implement`."),
        (
            {"pull": 3},
            "PR #3 stays as it is. Merge or close it, or use `send-back 7`.",
        ),
        (
            {"pull": 3, "pull_head": OTHER},
            f"PR #3 stays as it is with commit {OTHER[:12]}. Merge or close it, "
            "or use `send-back 7`.",
        ),
    ],
)
def test_nothing_to_publish(values: dict[str, Any], end: str) -> None:
    assert nothing_to_publish(task(**values), "main") == UNCHANGED + end


@pytest.mark.parametrize(
    ("head", "earlier", "on_pull", "expected"),
    [
        (HEAD, EARLIER, "new", HEAD),
        (EARLIER, EARLIER, "earlier", EARLIER),
        (OTHER, EARLIER, "other", EARLIER),
        (HEAD, HEAD, "new", HEAD),
        (OTHER, HEAD, "other", HEAD),
    ],
)
def test_the_commit_on_the_pull(
    head: str, earlier: str, on_pull: str, expected: str
) -> None:
    assert commit_on_pull(head, HEAD, earlier) == on_pull
    assert expected_commit(head, HEAD, earlier) == expected


@pytest.mark.parametrize(
    ("head", "saved", "unsaved"),
    [
        (HEAD, EARLIER, True),
        (HEAD, HEAD, False),
        (EARLIER, EARLIER, False),
        (OTHER, EARLIER, False),
    ],
)
def test_has_unsaved_commit(head: str, saved: str, unsaved: bool) -> None:
    updated = task(pull=3, pull_head=saved)
    assert has_unsaved_commit(updated, pull(head=head)) is unsaved


@pytest.mark.parametrize(
    ("on_pull", "unchanged", "action"),
    [
        ("new", False, "describe"),
        ("earlier", False, "push"),
        ("new", True, "nothing"),
        ("earlier", True, "nothing"),
    ],
)
def test_update_action(
    on_pull: Literal["new", "earlier"], unchanged: bool, action: str
) -> None:
    assert update_action(on_pull, unchanged) == action


def revision(**values: Any) -> Task:
    """A task with an open PR that has the earlier commit saved."""
    fields: dict[str, Any] = {
        "pull": 3,
        "pull_branch": "agent/work",
        "pull_head": EARLIER,
    }
    return task(**fields | values)


@pytest.mark.parametrize("head", [HEAD, EARLIER])
def test_a_pull_with_a_known_commit_takes_the_update(head: str) -> None:
    assert update_refusal(revision(), pull(head=head), "main") is None


@pytest.mark.parametrize("missing", ["pull_branch", "pull_head"])
def test_no_update_without_the_saved_branch_and_commit(missing: str) -> None:
    assert update_refusal(revision(**{missing: None}), pull(), "main") == (
        "PR #3 has no saved branch or starting commit. "
        "Merge or close the PR, then see `status`."
    )


def test_no_update_over_a_commit_of_somebody_else() -> None:
    assert update_refusal(revision(), pull(head=OTHER), "main") == (
        f"PR #3 has commit {OTHER[:12]}, expected {EARLIER[:12]}. Somebody else "
        "changed its branch. Merge or close the PR, or restore its branch "
        f"to {EARLIER[:12]} and run `send-back 7` again. See `status`."
    )


@pytest.mark.parametrize("head", [HEAD, EARLIER, OTHER])
def test_no_update_of_a_pull_with_another_target(head: str) -> None:
    found = pull(head=head, base="other")
    assert update_refusal(revision(), found, "main") == (
        "PR #3 targets other, expected main. Change the base back to main "
        "and run `send-back 7` again, or merge or close the PR. See `status`."
    )


@pytest.mark.parametrize("feedback", [None, "Change it."])
@pytest.mark.parametrize(
    ("proof", "step"),
    [
        (NO_CHECK, "check"),
        (NOTHING, "check"),
        (NO_APPROVAL, "review"),
        (PROVEN, None),
        (NO_REVIEWER, None),
    ],
)
def test_an_update_goes_back_for_a_missing_proof(
    feedback: str | None, proof: Proof, step: str | None
) -> None:
    assert missing_step(revision(owner_feedback=feedback), proof) == step


@pytest.mark.parametrize(("feedback", "who"), [(None, "merge"), ("Change it.", "wait")])
def test_who_merges_an_update(feedback: str | None, who: str) -> None:
    assert merge_or_wait(revision(owner_feedback=feedback), PROVEN, [], "auto") == who


@pytest.mark.parametrize(
    ("found", "earlier", "shows"),
    [
        (pull(head=EARLIER), EARLIER, True),
        (pull(head=EARLIER, base="other"), EARLIER, False),
        (pull(), EARLIER, False),
        (pull(head=OTHER), EARLIER, False),
        (pull(), HEAD, False),
    ],
)
def test_still_shows_earlier(found: Pull, earlier: str, shows: bool) -> None:
    assert still_shows_earlier(found, "main", HEAD, earlier) is shows


TRAILER = "Co-Authored-By: A <a@x>"
# The message of the real commit c7f47aa, word for word.
ONLY_A_TITLE = "Name the PR opened by hand with a copied warning as a known limit"
CLAUDE = "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
TWO_AUTHORS = "CO-AUTHORED-BY: A <a@x>\nCo-authored-by: B <b@x>"


@pytest.mark.parametrize(
    ("message", "text"),
    [
        (f"T\n\nOne\n\nTwo\n\n{TRAILER}\n", f"One\n\nTwo\n\n{TRAILER}"),
        ("T\n", "T"),
        (f"T\n\n{TRAILER}\n", f"T\n\n{TRAILER}"),
        (f"{ONLY_A_TITLE}\n\n{CLAUDE}\n", ONLY_A_TITLE),
        (f"T\n\n{TWO_AUTHORS}\n", f"T\n\n{TWO_AUTHORS}"),
        ("T\nco-authored-by: A <a@x>", "T\n\nco-authored-by: A <a@x>"),
        ("T\n\nSigned-off-by: A <a@x>\n", "Signed-off-by: A <a@x>"),
        (f"T\n\n{TRAILER}\nOther text\n", f"{TRAILER}\nOther text"),
        ("T\nsecond line\n", "second line"),
        ("\n \nT\n\n \n  indented\n\nlast\n \n\n", "  indented\n\nlast"),
        ("T\n\none\u2028still one\n", "one\u2028still one"),
        ("", "Title (#1)"),
        (" \n\t\n", "Title (#1)"),
    ],
    ids=[
        "body-and-trailer",
        "title-only",
        "trailer-only",
        "real-commit-c7f47aa",
        "two-co-authors",
        "co-author-without-empty-line",
        "other-trailer-only",
        "co-author-and-other-text",
        "no-empty-line",
        "outer-empty-lines",
        "other-line-break",
        "empty",
        "white-space",
    ],
)
def test_merged_text(message: str, text: str) -> None:
    assert merged_text(message, "Title (#1)", []) == text


OPUS = "Co-Authored-By: Claude (claude-opus-5-6) <noreply@anthropic.com>"
ASTRA = "Co-Authored-By: Codex (gpt-6.3-astra) <noreply@openai.com>"
BLOCK = f"{ASTRA}\n{OPUS}"


@pytest.mark.parametrize(
    ("message", "text"),
    [
        ("T\n", f"T\n\n{BLOCK}"),
        ("", f"Title (#1)\n\n{BLOCK}"),
        ("T\n\n  One\n\nTwo\n", f"  One\n\nTwo\n\n{BLOCK}"),
        (f"{ONLY_A_TITLE}\n\n{CLAUDE}\n", f"{ONLY_A_TITLE}\n\n{BLOCK}"),
        (f"T\n\nBody\n\n{CLAUDE}\n{TRAILER}\n", f"Body\n\n{TRAILER}\n{BLOCK}"),
        (
            "T\n\nBody\nco-AUTHORED-by: Codex <noreply@openai.com>  \n",
            f"Body\n\n{BLOCK}",
        ),
        (
            "T\n\nBody\n\nCO-AUTHORED-BY: A <a@x>\n\nCo-authored-by: B <b@x>\n",
            f"Body\n\n{TWO_AUTHORS}\n{BLOCK}",
        ),
    ],
    ids=[
        "title-only",
        "empty",
        "body",
        "title-and-own-line",
        "own-line-and-person",
        "other-case-and-spaces",
        "persons-with-empty-line",
    ],
)
def test_merged_text_ends_with_one_block(message: str, text: str) -> None:
    assert merged_text(message, "Title (#1)", [ASTRA, OPUS]) == text


def approval_of(commit: str) -> Artifact:
    return Artifact(
        task_id="run-1",
        role="reviewer",
        base_ref="agent/work",
        status="ok",
        branch=None,
        commits=[],
        changed_paths=[],
        summary="",
        started_at=NOW,
        duration_s=1,
        peak_memory_mb=None,
        resets_at=None,
        agent="codex",
        model="codex-model",
        effort="high",
        command=None,
        input_sha=commit,
        output_sha=None,
    )


@pytest.mark.parametrize(
    ("approval", "reviewer", "step"),
    [
        (None, False, "publish"),
        (None, True, "review"),
        (approval_of(HEAD), True, "review"),
        (approval_of(EARLIER), True, "publish"),
    ],
    ids=["no reviewer", "no approval", "same commit", "earlier commit"],
)
def test_step_after_a_passed_check(
    approval: Artifact | None, reviewer: bool, step: str
) -> None:
    assert step_after_check(HEAD, approval, reviewer) == step


@pytest.mark.parametrize(
    ("title", "sent"),
    [
        ("close #42", "close (#42)"),
        ("closes #42", "closes (#42)"),
        ("closed #42", "closed (#42)"),
        ("fix #42", "fix (#42)"),
        ("fixes #42", "fixes (#42)"),
        ("fixed #42", "fixed (#42)"),
        ("resolve #42", "resolve (#42)"),
        ("resolves #42", "resolves (#42)"),
        ("resolved #42", "resolved (#42)"),
        ("FIXES: owner/repo#42", "FIXES: (owner/repo#42)"),
        ("Close my-org/a.b_c-d#42", "Close (my-org/a.b_c-d#42)"),
        (
            "Fix #42 and ReSoLvEs: owner/repo#43",
            "Fix (#42) and ReSoLvEs: (owner/repo#43)",
        ),
        ("Hot-fix #42", "Hot-fix (#42)"),
        ("(fixes #42)", "(fixes (#42))"),
        # A number that is no digit.
        ("½Fixes #42", "½Fixes (#42)"),
        ("Fix #42nd street", "Fix (#42)nd street"),
        # The second form is one only after the first one is changed.
        ("Fix #42fixes #43", "Fix (#42)fixes (#43)"),
    ],
)
def test_title_without_closing_forms(title: str, sent: str) -> None:
    assert pull_title(title) == sent
    assert merged_title(title, 50) == f"{sent} (#50)"
    # A second pass changes nothing.
    assert pull_title(sent) == sent


@pytest.mark.parametrize(
    "title",
    [
        "Prefix #42",
        "Fix the total of #42",
        "жfix #42",
        "٣fix #42",
        "_fix #42",
        "Fix  #42",
        "An ordinary title. " * 20,
    ],
    ids=[
        "prefix",
        "words-between",
        "other-alphabet",
        "other-digit",
        "underscore",
        "spaces",
        "long",
    ],
)
def test_title_without_a_closing_form_stays(title: str) -> None:
    assert pull_title(title) == title[:200]
    assert merged_title(title, 50) == f"{title[:200]} (#50)"


@pytest.mark.parametrize(
    ("digit_at", "end"), [(200, "fix (#4)"), (201, "fix #")], ids=["inside", "outside"]
)
def test_the_cut_of_a_title_comes_before_the_change(digit_at: int, end: str) -> None:
    start = "x" * (digit_at - len(" fix #") - 1)
    assert pull_title(f"{start} fix #42 and more") == f"{start} {end}"


def test_title_as_the_text_of_a_merged_commit() -> None:
    title = merged_title("Fixes #42", 50)
    assert merged_text("", title, []) == "Fixes (#42) (#50)"
    assert merged_text("T\n\nFixes #42\n", title, []) == "Fixes #42"


@pytest.mark.parametrize(
    ("branch", "ours"),
    [("agent/2", True), ("agent/1", False), ("", False), (None, True)],
    ids=["pull-branch", "another", "fork", "not-told"],
)
def test_identity_of_a_saved_pull(branch: str | None, ours: bool) -> None:
    saved = task(pull=3, branch="agent/1", pull_branch="agent/2")
    found = Pull("merged", HEAD, "main", None, "", branch)
    assert (identity_refusal(saved, found) is None) == ours


@pytest.mark.parametrize(
    ("base", "expected", "lags"),
    [
        ("main", OTHER, True),
        ("main", HEAD, False),
        ("main", None, False),
        ("other", OTHER, False),
    ],
)
def test_which_pull_can_only_lag(base: str, expected: str | None, lags: bool) -> None:
    found = Pull("open", HEAD, base, None, "")
    assert can_lag(found, "main", expected) == lags


@pytest.mark.parametrize(
    ("tip", "pause"), [(OTHER, True), (HEAD, False), (None, False)]
)
def test_pause_only_if_the_branch_has_the_commit(tip: str | None, pause: bool) -> None:
    assert (lag_pause(task(pull=3), OTHER, tip) is not None) == pause
