"""The conflicts after a merge of the base: what is open, what the engineer decided
and the text about both."""

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from commiteam.orchestrator import git
from commiteam.orchestrator.answers import EMPTY_COMMIT, _kept_reasons
from commiteam.orchestrator.evidence import _who, task_runs, work_commit
from commiteam.orchestrator.store import BaseMove, Resolution, Store, Task, _head
from commiteam.orchestrator.text import (
    FEEDBACK_LENGTH,
    PART_LENGTHS,
    _block,
    _list,
    _numbered,
    _one_line,
    _quote,
    _short,
    _visible,
)
from commiteam.runner.artifact import Artifact

NO_MESSAGES = "The message of git about these conflicts is unavailable."
NO_REASON = "The engineer gave no reason."


def open_conflict(root: Path, task: Task) -> BaseMove | None:
    """The last merge of the host, if its conflicts still wait for the engineer."""
    if task.branch is None or not task.base_moves:
        return None
    move = task.base_moves[-1]
    if not move.conflicts:
        return None
    waits = move.resolution is None and task.head_sha == move.commit
    return move if waits or _conflict_markers(root, task) else None


def conflict_closed(task: Task, checks: Sequence[Artifact]) -> bool:
    """Does the queue alone prove that open_conflict() finds nothing? False means
    that only the repository can say. checks: all runs of the check of this task."""
    if task.branch is None or not task.base_moves or not task.base_moves[-1].conflicts:
        return True
    move = task.base_moves[-1]
    if move.resolution is None and task.head_sha == move.commit:
        return False
    if move.resolution and move.resolution.commit == task.head_sha:
        return True
    # The loop looks for markers in a commit before it starts the check of it.
    return any(run.input_sha == task.head_sha for run in checks)


def _conflict_markers(root: Path, task: Task) -> list[str]:
    """The files that still have a marker of the last merge of the host.

    A marker with a name from the merge is found in every file, also after an
    edit of its line. A bare one can be the line under a title, so it counts only
    in a conflicting path, with the length that git used there, and only if
    neither side of the merge has it.
    """
    if not task.base_moves or not task.base_moves[-1].conflicts:
        return []
    move = task.base_moves[-1]
    sizes, common = _made_markers(
        git.new_lines(
            root, move.commit, (move.old_head, move.new_base), move.conflicts
        ),
        (move.old_head, move.new_base),
    )
    short = any(size < 3 for found in sizes.values() for size in found)
    named = _named_marker((move.old_head, move.new_base), common, short)
    signs = "<=>|" if common else "<=>"

    def is_marker(path: str, line: str) -> bool:
        if named.search(line):
            return True
        bare = line.strip()
        return (
            len(bare) in sizes.get(path, ())
            and bare[0] in signs
            and bare == bare[0] * len(bare)
        )

    return [
        path
        for path, lines in git.new_lines(
            root, _head(task), (move.old_head, move.new_base)
        ).items()
        if any(is_marker(path, line) for line in lines)
    ]


def _made_markers(
    made: dict[str, set[str]], commits: tuple[str, str]
) -> tuple[dict[str, set[int]], set[str]]:
    """The lengths of the markers that git made in each file, and its names for the
    common base. Only older versions of the platform merged in a style with such a
    name, but the queue can still have their conflicts."""
    heads = {path: [line.partition(" ") for line in made[path]] for path in made}
    sizes = {
        path: {
            len(run)
            for run, _, name in lines
            if run and run.strip("<") == "" and name.startswith(commits)
        }
        for path, lines in heads.items()
    }
    common = {
        name.partition(":")[0].strip()
        for path, lines in heads.items()
        for run, _, name in lines
        if len(run) in sizes[path] and run.strip("|") == ""
    }
    return sizes, common - {""}


def _named_marker(
    commits: tuple[str, str], common: set[str], short: bool
) -> re.Pattern[str]:
    """Each run of signs is read once and never again, so the time grows only with the
    length of the line. A run of one or two signs is normal text, like an arrow. Only
    if git made such short markers, one counts at the start of a line."""
    names = {"<": commits, ">": commits, r"\|": sorted(common)}
    signs = [r"(?<!{0}){0}{{3,}}+\s*+"]
    if short:
        signs.append(r"^\s*+{0}{{1,2}}+\s++")
    return re.compile(
        "|".join(
            f"{run.format(sign)}(?:{'|'.join(map(re.escape, found))})"
            for sign, found in names.items()
            if found
            for run in signs
        )
    )


def _only_empty_commit(artifact: Artifact) -> bool:
    """The engineer finished the run and left exactly one commit without a change."""
    return (
        artifact.status == "failed"
        and artifact.summary.startswith(EMPTY_COMMIT)
        and len(artifact.commits) == 1
        and not artifact.changed_paths
        and artifact.branch is None
        and artifact.output_sha is None
    )


def _kept_result(
    task: Task, move: BaseMove, artifact: Artifact, marked: list[str]
) -> tuple[str, dict[str, Any]]:
    """Read the decision to keep a merge result: why it does not count, or what to
    save with it. marked: the files that still have conflict markers."""
    if marked:
        return (
            "The merge result cannot be kept. These files still have "
            f"conflict markers: {_short(', '.join(marked))}\n"
        ), {}
    reasons = _kept_reasons(artifact, len(move.conflicts))
    if reasons is None:
        return (
            "The empty commit has no valid decision with a reason for "
            "every number of the conflict.\n"
        ), {}
    resolution = Resolution(
        run_id=artifact.task_id, commit=move.commit, reasons=reasons
    )
    return "", {
        "base_moves": _with_resolution(task, resolution),
        "note": f"The engineer kept the merge result in commit "
        f"{move.commit[:12]}:\n{_kept_text(move, reasons)}",
    }


def _with_resolution(task: Task, resolution: Resolution) -> tuple[BaseMove, ...]:
    *earlier, last = task.base_moves
    return (*earlier, last.model_copy(update={"resolution": resolution}))


def _conflict_changes(
    root: Path, task: Task, artifact: Artifact, commit: str
) -> dict[str, Any]:
    """What to save about a commit that comes after a merge with conflicts."""
    if not task.base_moves or not task.base_moves[-1].conflicts:
        return {}
    changes: dict[str, Any] = {}
    did = "changed files after a merge with conflicts"
    # With a marker left, the conflict is still open. The check step says so.
    if open_conflict(root, task) and not _conflict_markers(
        root, task.model_copy(update={"head_sha": commit})
    ):
        did = "resolved the conflicts"
        # A decision to keep the merge result stays, also if markers came later.
        if task.base_moves[-1].resolution is None:
            changes["base_moves"] = _with_resolution(
                task, Resolution(run_id=artifact.task_id, commit=commit)
            )
    reason = _one_line(artifact.summary) or NO_REASON
    files = git.file_changes(root, _head(task), commit)
    changes["note"] = f"The engineer {did} in commit {commit[:12]} ({files}): {reason}"
    return changes


def _kept_text(move: BaseMove, reasons: tuple[str, ...]) -> str:
    pairs = zip(move.conflicts, reasons, strict=True)
    return _numbered(f"{_visible(path)}: {_one_line(reason)}" for path, reason in pairs)


def _conflict_facts(move: BaseMove) -> str:
    """The paths and the words of git, in quotes."""
    facts = f"Conflicting paths:\n\n{_quote(_numbered(map(_visible, move.conflicts)))}"
    if move.messages is None:
        return f"{facts}\n\n{NO_MESSAGES}"
    messages = "\n".join(move.messages)
    return f"{facts}\n\nThe messages of git:\n\n{_quote(messages)}"


def _conflict_text(root: Path, move: BaseMove, earlier: str | None) -> str:
    text = (
        f"{move.base} moved from {move.old_base} to {move.new_base}. "
        f"The platform merged it into the earlier work in commit {move.commit}, "
        "which this branch has. Resolve each conflict: keep the changes from "
        "both sides where possible, and remove conflict markers if there are any."
        f"\n\nConflicting paths:\n{_list(list(move.conflicts))}"
    )
    # The size does not count the marks of the sources: they push no diff out.
    size = len(text)
    if earlier:
        heading = "\n\nEarlier feedback:\n"
        text += heading + _quote(earlier)
        size += len(heading) + len(earlier)
    diffs = [
        (
            path,
            git.conflict_diff(root, move.old_base, move.old_head, path),
            git.conflict_diff(root, move.old_base, move.new_base, path),
        )
        for path in move.conflicts
    ]
    label = "File: "
    for limit in PART_LENGTHS:
        details = "".join(
            f"\n\n{label}{_one_line(path)}\n\nTask changes:\n{_block(ours, limit)}"
            f"\n\n{move.base} changes:\n{_block(theirs, limit)}"
            for path, ours, theirs in diffs
        )
        if size + len(details) - len(label) * len(diffs) <= FEEDBACK_LENGTH:
            return text + details
    return text


def _conflict_report(store: Store, task: Task) -> str:
    """The conflicts of all merges and their decisions, the newest first, so that
    a cut drops the oldest text."""
    runs = task_runs(store, task, "implement")
    made = {run.output_sha: run for run in runs if run.output_sha}
    head = work_commit(task, task.head_sha)
    reports, commit = [], head
    for move in reversed(task.base_moves):
        # The commits after this merge can be a part of the decision or change it.
        commits = []
        while commit != move.commit and (run := made.pop(commit or "", None)):
            commits.append(run)
            commit = work_commit(task, run.input_sha)
        if move.conflicts:
            keeper = next(
                (
                    run
                    for run in runs
                    if move.resolution and run.task_id == move.resolution.run_id
                ),
                None,
            )
            reports.append(_move_report(move, commits, keeper, head))
        commit = work_commit(task, move.old_head)
    return "\n\n".join(reports)


def _kept_report(root: Path, store: Store, task: Task) -> str:
    """The conflict report, if an engineer kept a merge result. A review can reject
    this decision, and then the next engineer must know it. A conflict without a
    decision comes first: no review rejected anything since then."""
    if open_conflict(root, task) and task.base_moves[-1].resolution is None:
        return ""
    if any(move.resolution and move.resolution.reasons for move in task.base_moves):
        return _conflict_report(store, task)
    return ""


def _move_report(
    move: BaseMove, commits: list[Artifact], keeper: Artifact | None, head: str | None
) -> str:
    """commits: the runs that changed files after the merge, the last one first."""
    parts = [
        f"{move.base} moved to {move.new_base}. The platform merged it in commit "
        f"{move.commit}.",
        _conflict_facts(move),
    ]
    if move.resolution is None:
        parts.append("No decision is recorded.")
    for author in commits:
        paths = "\n".join(map(_visible, author.changed_paths))
        parts += [
            f"{_who(author)}, changed files in commit {author.output_sha}.",
            *_earlier(author.output_sha, head),
            "Changed paths:",
            _quote(paths),
        ]
        if _one_line(author.summary):
            parts += ["The explanation of the engineer:", _quote(author.summary)]
        else:
            parts.append(NO_REASON)
    if move.resolution and move.resolution.reasons is not None:
        who = _who(keeper) if keeper else "An unknown run"
        parts += [
            f"{who}, kept the merge result as it is in commit {move.commit}.",
            *_earlier(move.commit, head),
        ]
        # A quote for each reason, so that none can look like the reason for another.
        for number, reason in enumerate(move.resolution.reasons, start=1):
            parts += [f"The reason for conflict {number}:", _quote(reason)]
    return "\n\n".join(parts)


def _earlier(commit: str | None, head: str | None) -> list[str]:
    if commit == head:
        return []
    return [
        f"This decision is for the earlier commit {commit}. "
        "The branch has later commits."
    ]
