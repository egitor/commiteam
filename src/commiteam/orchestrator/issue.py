"""The rules and messages of `add --issue`, without input and output."""

from commiteam.orchestrator.git_host import Issue


def arguments_refusal(
    title: str | None, issues: list[int], closes: int | None
) -> str | None:
    """Why these arguments of `add` do not go together. None: they do."""
    if not issues:
        if title is None:
            return "give a title (the text comes from stdin) or --issue NUMBER."
        return None
    if title is not None:
        return "give a title or --issue, not both."
    if closes is not None:
        return "--issue already closes its issue, do not give --closes."
    if len(issues) > 1:
        return "a task has one issue. Give --issue once."
    return None


GITLAB_REFUSAL = (
    "`add --issue` is not possible yet with a GitLab project. Give a title and the "
    "text on stdin, and `--closes NUMBER`."
)


def host_refusal(*, gitlab: bool) -> str | None:
    """Why no issue can be read from the git host of the project. None: it can."""
    return GITLAB_REFUSAL if gitlab else None


def issue_refusal(number: int, issue: Issue) -> str | None:
    """Why the issue cannot become a task. None: it can."""
    # First, so that a closed pull request is called a pull request.
    if issue.is_pull:
        return f"#{number} is a pull request, not an issue."
    if issue.closed:
        return f"the issue #{number} is closed."
    if not issue.text.strip():
        return f"the issue #{number} has no text."
    return None


def comments_note(number: int, count: int) -> str | None:
    if count == 0:
        return None
    if count == 1:
        return f"Issue #{number} has 1 comment. It is not in the task."
    return f"Issue #{number} has {count} comments. They are not in the task."
