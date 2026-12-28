"""What the run records prove: who wrote, checked and approved a commit."""

from collections.abc import Collection
from typing import Literal, NamedTuple

from commiteam.orchestrator.answers import Analysis, Design, Verdict, _answer
from commiteam.orchestrator.step_result import Stop
from commiteam.orchestrator.store import BaseMove, State, Store, Task
from commiteam.orchestrator.text import _one_line
from commiteam.runner.artifact import Artifact
from commiteam.runner.config import Workflow
from commiteam.runner.roles import Role

# The analyst and the architect, or the engineer and the reviewer.
Pair = Literal["plan", "code"]


class Member(NamedTuple):
    """Who did one side of a pair. None means that it is unknown."""

    role: str
    agent: str | None
    model: str | None


class EarlierReview(NamedTuple):
    """A verdict about a commit of the branch. It is no approval."""

    commit: str
    verdict: Verdict


# What the run records say about the work. The configuration can change between two
# steps, so it is no proof.


def task_runs(
    store: Store, task: Task, step: State, *, current_only: bool = False
) -> list[Artifact]:
    runs = store.task_runs(task.id, step, current_only=current_only)
    return [run.artifact for run in runs]


def plan_authors(store: Store, task: Task) -> list[Member]:
    """Who wrote the specification of the task. Without one, nobody."""
    if not task.spec:
        return []
    # It is from the last run of the analyst: that run brought the task further.
    analysts = task_runs(store, task, "analyze")
    return [_member(analysts[-1]) if analysts else Member("analyst", None, None)]


def commit_authors(
    store: Store, task: Task, commit: str | None
) -> list[Artifact] | None:
    """The runs that made this commit of the branch, the last one first. A run that
    kept a merge result counts too, but it has no output commit.

    None if it is unknown who wrote a part of the branch, or if the commit is not in it.
    """
    return _authors_in(task, task_runs(store, task, "implement"), commit)


def _authors_in(
    task: Task, runs: list[Artifact], commit: str | None
) -> list[Artifact] | None:
    """commit_authors() with the runs of the engineer as a value."""
    if commit is None:
        return None
    made = {run.output_sha: run for run in runs if run.output_sha}
    by_id = {run.task_id: run for run in runs}
    syncs = {move.commit: move for move in task.base_moves}
    platform = _platform_parents(task)
    authors: list[Artifact] = []
    found = False
    at, base = task.head_sha, task.base_sha
    while at != base:
        found = found or at == commit
        if at in made:
            author = made.pop(at)
            if found:
                authors.append(author)
            at = author.input_sha
        elif at in syncs:
            move = syncs.pop(at)
            if found and move.resolution and move.resolution.reasons is not None:
                keeper = by_id.get(move.resolution.run_id)
                if keeper is None:
                    return None
                authors.append(keeper)
            at, base = move.old_head, move.old_base
        elif at in platform:
            at = platform[at]
        else:
            return None
    return authors if any(author.output_sha for author in authors) else None


def work_commit(task: Task, commit: str | None) -> str | None:
    """The newest commit of the branch up to this one that the platform did not make
    by itself. A merge of the base is such a commit too."""
    platform = _platform_parents(task)
    while commit in platform:
        commit = platform[commit]
    return commit


def _platform_parents(task: Task) -> dict[str | None, str]:
    return {made.commit: made.parent for made in task.platform_commits}


def earlier_reviews(
    task: Task, work: list[Artifact], reviews: list[Artifact]
) -> list[EarlierReview]:
    """The reviews of commits of this branch, the newest first. work: the runs of the
    engineer. reviews: the runs of the reviewer in the order in which they were saved.

    Old runs count here, so this proves no approval. The caller must know the authors
    of the whole branch: if one is unknown, no review is found.
    """
    found = []
    for run in reversed(reviews):
        verdict = _answer(Verdict, run)
        if verdict is None or run.input_sha is None:
            continue
        if _authors_in(task, work, run.input_sha) is not None:
            found.append(EarlierReview(run.input_sha, verdict))
    return found


def last_commit_run(authors: list[Artifact]) -> Artifact:
    """The last run whose commits are in the branch. A run that kept a merge result
    has none there. commit_authors() gives no list without a run that has one."""
    return next(run for run in authors if run.output_sha)


def reviewed_commit(
    task: Task, commit: str | None, reviewed: Collection[str]
) -> str | None:
    """The commit whose review counts for this commit: itself or an earlier one, if
    only clean merges of the base came after it. None if no review counts."""
    syncs: dict[str | None, BaseMove] = {move.commit: move for move in task.base_moves}
    platform = _platform_parents(task)
    while commit not in reviewed:
        # A kept merge result has conflicts too, also with the decision about them.
        move = syncs.pop(commit, None)
        if move is None or move.conflicts:
            return None
        commit = move.old_head
        # Before a merge, the platform takes out the folder in a commit of its own.
        if commit not in reviewed:
            commit = platform.get(commit, commit)
    return commit


def from_before_a_move(approval: Artifact, commit: str) -> bool:
    """Is this approval of the commit a review of an earlier one, made before the
    base moved?"""
    return approval.input_sha != commit


def commit_approval(store: Store, task: Task, commit: str | None) -> Artifact | None:
    """The approval of this commit by a reviewer that may review it. It can be from
    before clean merges of the base, see reviewed_commit()."""
    review = _approving_review(store, task, commit)
    if review is None:
        return None
    authors = commit_authors(store, task, commit)
    if authors is None:
        return None
    return review if may_review(_member(review), list(map(_member, authors))) else None


def _approving_review(store: Store, task: Task, commit: str | None) -> Artifact | None:
    reviews = task_runs(store, task, "review", current_only=True)
    # Also a run without a verdict: nothing older than it may count.
    reviewed = {run.input_sha for run in reviews if run.input_sha is not None}
    found = reviewed_commit(task, commit, reviewed)
    if found is None:
        return None
    last = [run for run in reviews if run.input_sha == found][-1]
    verdict = _answer(Verdict, last)
    return last if verdict and verdict.verdict == "approve" else None


def passed_check(
    store: Store, task: Task, command: str, *, current_only: bool = True
) -> Artifact | None:
    """The run of this check command that passed on exactly the saved commit.

    current_only=False also finds runs from before a new start. Such a run is no
    proof for publishing.
    """
    runs = task_runs(store, task, "check", current_only=current_only)
    return passed_run(runs, task, command)


def passed_run(runs: list[Artifact], task: Task, command: str) -> Artifact | None:
    """passed_check() with the runs of the check as a value."""
    checks = [
        run
        for run in runs
        if (run.status, run.input_sha, run.command) == ("ok", task.head_sha, command)
    ]
    return checks[-1] if checks else None


def may_review(reviewer: Member, authors: list[Member]) -> bool:
    """The reviewer has another model than every author. A model without a name counts
    only for an author of another vendor."""
    return reviewer.agent is not None and all(
        author.agent is not None
        and (
            author.agent != reviewer.agent
            or (
                None not in (author.model, reviewer.model)
                and author.model != reviewer.model
            )
        )
        for author in authors
    )


def pair_warning(
    kind: Pair, authors: list[Member], checker: Member, base: str | None
) -> str | None:
    """Warn if the checker has the vendor of an author.

    base: the target branch. Without it, the warning gives no name.
    """
    same = [
        author
        for author in dict.fromkeys(authors)
        if author.agent is not None and author.agent == checker.agent
    ]
    if not same:
        return None
    first, second = (
        ("analyst", "architect") if kind == "plan" else ("engineer", "reviewer")
    )
    names = ", ".join(f"the {first} {_who_is(author)}" for author in same)
    text = (
        f"{names} and the {second} {_who_is(checker)} have one vendor: "
        f"{checker.agent}. Models of one vendor more often miss the same error, "
        "and the checker must not be weaker than the author."
    )
    if kind == "code":
        target = f"`{base}`" if base else "the target branch"
        text += (
            f" Such work can go into {target} without a code review by another vendor."
        )
    elif checker.model is not None and checker.model == same[0].model:
        text += " Both roles have the same model."
    return _one_line(text[0].upper() + text[1:])


def configuration_warnings(
    roles: dict[str, Role], flow: Workflow, base: str | None = None
) -> list[str]:
    """The warnings about the roles that the next steps will use."""
    pairs: tuple[tuple[Pair, str | None, str | None], ...] = (
        ("plan", flow.analyst, flow.architect),
        ("code", flow.author, flow.reviewer),
    )
    members = {
        name: Member(name, role.agent, role.model) for name, role in roles.items()
    }
    warnings = [
        pair_warning(kind, [members[author]], members[checker], base)
        for kind, author, checker in pairs
        if author and checker
    ]
    return list(filter(None, warnings))


def work_warnings(store: Store, task: Task, base: str | None = None) -> list[str]:
    """The warnings about the runs that made the plan and the last commit."""
    warnings = []
    if plan := _plan_runs(store, task):
        analyst, architect = map(_member, plan)
        warnings.append(pair_warning("plan", [analyst], architect, base))
    approval = commit_approval(store, task, task.head_sha)
    if approval and (authors := commit_authors(store, task, task.head_sha)):
        members = list(map(_member, authors))
        warnings.append(pair_warning("code", members, _member(approval), base))
    return list(filter(None, warnings))


def _plan_runs(store: Store, task: Task) -> tuple[Artifact, Artifact] | None:
    """The run that wrote the specification and the run that made the design from it."""
    if not (task.spec and task.design):
        return None
    architect = None
    runs = store.task_runs(task.id, "analyze", "design", current_only=True)
    for saved in reversed(runs):
        if architect is None:
            design = _answer(Design, saved.artifact) if saved.step == "design" else None
            if design and (design.status, design.design) == ("ready", task.design):
                architect = saved.artifact
        elif saved.step == "analyze":
            spec = _answer(Analysis, saved.artifact)
            if spec and (spec.status, spec.spec) == ("ready", task.spec):
                return saved.artifact, architect
    return None


def _member(run: Artifact) -> Member:
    return Member(run.role, run.agent, run.model)


def _who_is(member: Member) -> str:
    model = f"model `{member.model}`" if member.model is not None else "unknown model"
    return f"`{member.role}` ({model})"


def _unknown_author(task: Task) -> str:
    note = "It is unknown who wrote a part of the branch."
    if task.pull is None:
        return f"{note} Use `retry {task.id} --from implement` for a new branch."
    return (
        f"{note} Merge or close PR #{task.pull} on GitHub. "
        f"After a close, `retry {task.id}` starts from the analysis."
    )


def _pair_problem(
    task: Task, kind: Pair, authors: list[Member], checker: Member
) -> str | None:
    """Why the checker may not check this work. The text is for the maintainer."""
    if kind == "plan":
        if all(author.agent for author in authors):
            return None
        return (
            "It is unknown which vendor wrote the specification. "
            f"Use `retry {task.id} --from analyze` for a new one."
        )
    if may_review(checker, authors):
        return None
    if checker.agent is None or any(author.agent is None for author in authors):
        return _unknown_author(task)
    same = [author for author in authors if author.agent == checker.agent]
    if checker.model is not None:
        for author in same:
            if author.model == checker.model:
                return (
                    f"The reviewer {_who_is(checker)} has the same model as the "
                    f"engineer {_who_is(author)}, who worked on this branch. "
                    "A verdict of this reviewer does not count. The work is saved. "
                    "Choose another model for the reviewer and run "
                    f"`retry {task.id}`."
                )
    note = (
        f"The reviewer and an engineer of this branch have one vendor "
        f"({checker.agent}), and it is unknown if their models differ. "
        f"Choose a reviewer of another vendor and run `retry {task.id}`."
    )
    if task.pull is None:
        note += f" Or use `retry {task.id} --from implement` for a new branch."
    return note


def _who(run: Artifact) -> str:
    effort = f", effort `{run.effort}`" if run.effort else ""
    return f"Role `{run.role}`, model `{run.model}`{effort}"


def _check_result(
    checks: list[Artifact], commit: str
) -> Literal["passed", "failed"] | None:
    for check in reversed(checks):
        if check.input_sha == commit and check.status not in {"limit", "error"}:
            return "passed" if check.status == "ok" else "failed"
    return None


def _authors(store: Store, task: Task) -> list[Artifact]:
    """The runs that made the branch or kept a merge result, the last one first. A
    run without a vendor is an unknown author too."""
    authors = commit_authors(store, task, task.head_sha)
    if authors is None or any(author.agent is None for author in authors):
        raise Stop(_unknown_author(task))
    return authors


def _approval(store: Store, task: Task) -> Artifact | None:
    """The commit_approval() of the head. An unknown author stops the task, also
    without an approval: nothing of such a branch may go to GitHub."""
    _authors(store, task)
    return commit_approval(store, task, task.head_sha)


def _vendor_note(store: Store, task: Task, commit: str) -> str | None:
    """Tell the digest that nobody of another vendor reviewed a merged commit."""
    approval = commit_approval(store, task, commit)
    authors = commit_authors(store, task, commit)
    if approval is None or approval.agent not in {a.agent for a in authors or ()}:
        return None
    return f"Reviewed by a model of the same vendor ({approval.agent})."
