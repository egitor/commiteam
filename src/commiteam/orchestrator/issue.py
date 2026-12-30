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


def confidential_refusal(number: int, confidential: object) -> str | None:
    """Why the text of a GitLab issue must not be read, from its field
    "confidential". None: it can."""
    # Only the JSON value false is clear: 0 == False in Python.
    if confidential is False:
        return None
    reason = (
        "The text of a task goes into the repository and into the description of "
        "the PR, and more people can read it there."
    )
    if confidential is True:
        return f"the issue #{number} is confidential. {reason}"
    return (
        f"GitLab does not say clearly that the issue #{number} is not confidential, "
        f"so it is refused. {reason}"
    )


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
