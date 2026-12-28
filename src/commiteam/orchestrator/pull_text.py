"""The description of a PR, without input and output."""

import re
from collections.abc import Iterator
from hashlib import sha256

from commiteam.orchestrator.answers import Verdict, _answer
from commiteam.orchestrator.evidence import _who, from_before_a_move
from commiteam.orchestrator.store import Task, _head
from commiteam.orchestrator.text import PART_LENGTHS, _block, _lf, _sections, _visible
from commiteam.runner.artifact import Artifact
from commiteam.runner.zones import Zones

# GitHub refuses a longer body.
GITHUB_BODY_LENGTH = 65_536
# A full description is cut to this length, so there is room to add the notice to a
# report that the previous version of the platform wrote. Only the sentence about a cut
# list of files comes on top, so that it cuts nothing else.
BODY_LENGTH = 65_000
# The list of files in the warning about protected files.
WARNING_FILES_LENGTH = 2_000
# A description always has this place, so that a warning can come later.
WARNING_LENGTH = 4_000
WARNING_START = "<!-- commiteam: protected files -->"
WARNING_END = "<!-- commiteam: end of protected files -->"
REPORT_BEGIN = "<!-- commiteam: the report of the platform starts here -->"
# PRs that are open can have the line of the previous version.
_OLD_REPORT_BEGIN = (
    "<!-- commiteam: the platform rewrites the text between these comments. "
    "Write your own text above or below them. -->"
)
REPORT_END = "<!-- commiteam: end of the platform text, sha256 {digest} -->"
_BEGIN_LINE = re.compile(
    rf"^(?:{re.escape(REPORT_BEGIN)}|{re.escape(_OLD_REPORT_BEGIN)})$", re.MULTILINE
)
_END_LINE = re.compile(
    r"^<!-- commiteam: end of the platform text, sha256 ([0-9a-f]{64}) -->$",
    re.MULTILINE,
)
NO_CHECK = (
    "No passed run of the current check command. The PR waits for the maintainer."
)
NO_REVIEW = "No qualifying review for this commit. The PR waits for the maintainer."
FILES_NOTE = (
    "The list is cut. All files are on the page of the PR. "
    "Files of a commit that is not pushed yet appear there after the push."
)
REPORT_LEFT_OUT = (
    "The report of the platform is left out: it did not fit into this description "
    "together with the warning about protected files."
)
REPORT_OTHER_COMMIT = (
    "The report of the platform is left out: it does not name the commit that "
    "this PR has now."
)


def closing_line(issue: int) -> str:
    """With it, GitHub closes the issue when the PR is merged."""
    return f"Closes #{issue}"


def commit_sentence(commit: str) -> str:
    return f"This text describes commit `{commit}`."


def names_commit(report: str, commit: str) -> bool:
    """Whether the report describes this commit. Only its own section counts: a quoted
    text, which comes later, can have the same words."""
    section = report.partition("\n## Commit\n\n")[2]
    return section.startswith(f"{commit_sentence(commit)}\n")


def command_left_out(command: str) -> str:
    """In place of the command for the tests on the host. A part of it could pass for
    the whole command."""
    return (
        f"The command does not fit into this description ({len(command)} characters). "
        "It is `zones.guards.host_tests` in the configuration of the platform."
    )


def check_text(command: str, limit: int | None = None) -> str:
    """The Check section for a command that passed."""
    # The same line ends as in a block, so that the sentence and the block agree.
    lines = command.replace("\r\n", "\n").replace("\r", "\n")
    if limit is not None and len(lines) > limit:
        return (
            "The check command passed on this commit in a new sandbox. It is too long "
            "for this description, so only its start is here:"
            f"\n\n{_block(lines, limit)}"
        )
    if not any(char in command for char in "`\r\n"):
        return f"The command `{command}` passed on this commit in a new sandbox."
    return (
        "The following command passed on this commit in a new sandbox."
        f"\n\n{_block(command)}"
    )


def feedback_text(rounds: list[str], limit: int, room: int | None = None) -> str:
    """The rounds of feedback, each cut at limit. If they do not all fit into room,
    the oldest ones are left out: the newest ones count most."""
    total = len(rounds)
    texts = [
        f"### Round {number} of {total}\n\n{_block(text, limit)}"
        for number, text in enumerate(rounds, start=1)
    ]
    whole = "\n\n".join(texts)
    if room is None or not rounds or len(whole) <= room:
        return whole

    def left_out(count: int) -> str:
        return (
            "The oldest rounds are left out, because they do not fit: "
            f"{count} of {total}."
        )

    # No count makes this line longer than the total does.
    size, first = len(left_out(total)), total
    while first and size + len("\n\n") + len(texts[first - 1]) <= room:
        first -= 1
        size += len("\n\n") + len(texts[first])
    return "\n\n".join([left_out(first), *texts[first:]])


def _review_section(
    task: Task, approval: Artifact | None, limit: int, checked: bool
) -> str:
    """The Review section. An approval that is kept after the base moved says so
    first, so that nobody takes it for a review of the commit of the PR."""
    verdict = _answer(Verdict, approval) if approval else None
    if not (approval and verdict):
        return NO_REVIEW
    review = f"{_who(approval)}: no findings.\n\n{_block(verdict.summary, limit)}"
    head = _head(task)
    if not from_before_a_move(approval, head):
        return review
    base = task.base_moves[-1].base
    check = "The check passed on this result, and no" if checked else "No"
    return (
        f"**This review was made before the last move of `{base}`.** "
        f"It is about commit `{approval.input_sha}`. After it, the platform merged "
        f"`{base}` into the work without a conflict, and the result is commit "
        f"`{head}`. {check} new review ran.\n\n{review}"
    )


def _warning(protected: list[str], zones: Zones) -> tuple[str, str]:
    """The first part of the PR text, whole and short. The short one does not have
    the command for the tests on the host. Both are empty if there is nothing to
    warn of."""
    if not protected:
        return "", ""
    # Each file is one line with a mark, so no name can look like another line.
    files = "\n".join(f"- {_visible(path)}" for path in protected)
    parts = [
        f"**Protected or closed files changed: {len(protected)}. "
        "Only the maintainer merges this PR.**",
        _block(files, WARNING_FILES_LENGTH),
    ]
    if len(files) > WARNING_FILES_LENGTH:
        parts.append(FILES_NOTE)
    guards = sum(map(zones.is_guard, protected))
    if not (zones.guards and guards):
        return _marked(parts), _marked(parts)
    parts.append(
        f"**Files that limit the agents changed: {guards}. "
        "They are first in the list.** Read the change before you run "
        "anything: the tests run this code on the host, outside a sandbox. "
        "Then, before the merge, run the sandbox and escape tests on the last "
        "commit of this PR:"
    )
    command = zones.guards.host_tests
    return (
        _marked([*parts, _block(command)]),
        _marked([*parts, command_left_out(command)]),
    )


def full_description(
    task: Task,
    *,
    author: Artifact,
    files: str,
    command: str | None,
    approval: Artifact | None,
    vendor_warnings: list[str],
    conflicts: str,
    warnings: tuple[str, str],
) -> str:
    """The whole description: the warning, the notice and the report. Parts are cut
    until it fits, and the command in the warning is the last to go.

    author is the last run with an output commit, files has one changed file on each
    line, command is None without a passed check, and warnings is from _warning."""
    notice = _notice(task.id)
    rounds = [
        entry.text
        for entry in task.owner_history
        if task.pull is not None and entry.pull == task.pull
    ]
    plan = _plan_sections(task)

    def checked(limit: int | None = None) -> str:
        return NO_CHECK if command is None else check_text(command, limit)

    def report_with(limit: int, check_section: str, feedback: str) -> str:
        authored = f"{_who(author)}.\n\n{_block(author.summary, limit)}"
        parts = {
            **(
                {"Warning: one vendor": "\n\n".join(vendor_warnings)}
                if vendor_warnings
                else {}
            ),
            **({"Issue": closing_line(task.issue)} if task.issue is not None else {}),
            "Commit": commit_sentence(_head(task)),
            **{title: _block(text, limit) for title, text in plan.items()},
            **({"Feedback of the maintainer": feedback} if rounds else {}),
            "What the author says": authored,
            **({"Merge conflicts": _block(conflicts, limit)} if conflicts else {}),
            "Changed files": _block(files, limit),
            "Check": check_section,
            "Review": _review_section(task, approval, limit, command is not None),
        }
        # A quoted text can have other line ends. GitHub can change them, and
        # then the hash would not prove the report.
        interior = _lf(f"\n\n{_sections(parts)}\n\n")
        return REPORT_BEGIN + interior + REPORT_END.format(digest=_hash(interior))

    def reports(room: int) -> Iterator[str]:
        """The best report first. Each step cuts more."""
        for limit in PART_LENGTHS:
            yield report_with(limit, checked(), feedback_text(rounds, limit))
        for limit in PART_LENGTHS:
            yield report_with(limit, checked(limit), feedback_text(rounds, limit))
        smallest = PART_LENGTHS[-1]
        left = room - len(report_with(smallest, checked(smallest), ""))
        feedback = feedback_text(rounds, smallest, left)
        yield report_with(smallest, checked(smallest), feedback)

    for warning in dict.fromkeys(warnings):
        # The sentence about a cut list takes no room from the report.
        note = f"\n\n{FILES_NOTE}"
        length = len(warning) - (len(note) if note in warning else 0)
        # The last number is for the empty lines between the three parts.
        room = BODY_LENGTH - max(length, WARNING_LENGTH) - len(notice) - 4
        for report in reports(room):
            if len(report) <= room:
                return _description(warning, notice, report)
    # Not reached: with the short warning, the last report always fits.
    return _description(warning, notice, report)


def _protected_note(protected: list[str]) -> str:
    return (
        f"Protected or closed files changed: {len(protected)}. "
        "The PR waits for the maintainer, only the maintainer merges it."
    )


def _notice(task_id: int) -> str:
    return (
        "**The platform owns this description and replaces it. "
        "Text that you add here gets lost.** "
        f"To give feedback, use `send-back {task_id}` when the task waits for you. "
        "The platform does not read the comments of this PR."
    )


def _marked(parts: list[str]) -> str:
    text = "\n\n".join(parts)
    return f"{WARNING_START}\n{text}\n{WARNING_END}"


def _description(warning: str, notice: str, report: str) -> str:
    return "\n\n".join(filter(None, [warning, notice, report]))


def _proven_report(body: str) -> str:
    """The report in the description. It is empty if it is not there or somebody
    changed it: the platform shows no report that it cannot vouch for."""
    if begin := _BEGIN_LINE.search(body):
        end = next(reversed(list(_END_LINE.finditer(body, begin.end()))), None)
        if end and _hash(body[begin.end() : end.start()]) == end[1]:
            return REPORT_BEGIN + body[begin.end() : end.end()]
    return ""


def _corrected(
    body: str,
    warnings: tuple[str, str],
    notice: str,
    commit: str,
    issue: int | None,
) -> str:
    """The description with the right warning, whole or short. The report stays if it
    describes the commit of the PR and fits, because the PR can keep its commit for
    long, and the maintainer then decides with this text."""
    old = _lf(body)
    if any(warnings):
        right = old.startswith(
            tuple(_description(warning, notice, "") for warning in warnings)
        )
    else:
        # Further down, the mark is in a quote or in the text of somebody else.
        right = not old.startswith(WARNING_START)
    report = _proven_report(old)
    current = names_commit(report, commit)
    if right and (current or not report):
        return old
    if current:
        reason = REPORT_LEFT_OUT  # Used only if the report does not fit.
    elif report:
        reason = REPORT_OTHER_COMMIT
    else:
        # The report that an earlier correction left out is still missing.
        lines = (REPORT_LEFT_OUT, REPORT_OTHER_COMMIT)
        reason = next((line for line in lines if old.endswith(f"\n\n{line}")), "")
    # The report has the line for the issue, so it is needed only without the report.
    closes = "" if issue is None else closing_line(issue)
    without = "\n\n".join(filter(None, [closes, reason]))
    rests = [report, without] if current else [without]
    texts = (
        _description(warning, notice, rest) for warning in warnings for rest in rests
    )
    # The short warning without a report always fits.
    return next(text for text in texts if len(text) <= GITHUB_BODY_LENGTH)


def _hash(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def _plan_sections(task: Task) -> dict[str, str]:
    plan = {"Task": task.text, "Specification": task.spec, "Design": task.design}
    return {title: text for title, text in plan.items() if text}
