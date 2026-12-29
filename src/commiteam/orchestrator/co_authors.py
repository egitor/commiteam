"""The co-author lines of the merged commit. They say which agents and models took
part in a task."""

from collections.abc import Iterable

from commiteam.runner.artifact import Artifact

# In lower case. A line that starts like this says who wrote, not what changed.
CO_AUTHOR = "co-authored-by:"

# The name and the address of each agent with a model. A shell role is none of them.
AGENTS = {
    "codex": ("Codex", "<noreply@openai.com>"),
    "claude": ("Claude", "<noreply@anthropic.com>"),
}
# The lines of the platform take the place of a line with one of these.
ADDRESSES = tuple(address for _, address in AGENTS.values())


def co_author_lines(runs: Iterable[Artifact]) -> list[str]:
    """One line for each different pair of agent and model of the runs that ended
    with ok, in the order of the first such run. The order of the runs counts, not
    their start times: the clock of the host can go back."""
    lines = []
    for run in runs:
        if run.status != "ok" or run.agent not in AGENTS:
            continue
        name, address = AGENTS[run.agent]
        model = "" if run.model is None else f" ({run.model})"
        lines.append(f"Co-Authored-By: {name}{model} {address}")
    return list(dict.fromkeys(lines))


def split_co_authors(lines: list[str]) -> tuple[list[str], list[str]]:
    """Cut the co-author lines at the end, with the empty lines between them, from
    the other lines. Of the co-author lines, return only those that stay."""
    end = len(lines)
    while end and _is_empty_or_co_author(lines[end - 1]):
        end -= 1
    kept = [
        line
        for line in lines[end:]
        if line.strip() and not line.rstrip().endswith(ADDRESSES)
    ]
    return lines[:end], kept


def _is_empty_or_co_author(line: str) -> bool:
    return not line.strip() or line.lower().startswith(CO_AUTHOR)
