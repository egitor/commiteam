"""A task that comes after an earlier task. No input and no output."""


def owner_note(earlier: int, closed_pull: int | None, merged_into: str | None) -> str:
    """The note of a task that cannot start by itself, because its earlier task was
    cancelled or merged into another branch.

    The note stays on the task, so it says only what stays true: the PR of a cancelled
    task can still be merged later.
    """
    because = "and this task was added to come after it, so it did not start by itself."
    if merged_into is not None:
        what = (
            f"The PR of task {earlier} was merged into {merged_into}, "
            f"not into the configured base branch, {because}"
        )
    else:
        what = f"Task {earlier} was cancelled, {because}"
        if closed_pull is not None:
            what += f" PR #{closed_pull} of task {earlier} was closed without a merge."
    return (
        f"{what} `retry` or `answer` starts it without waiting for task {earlier}, "
        "`cancel` ends it."
    )
