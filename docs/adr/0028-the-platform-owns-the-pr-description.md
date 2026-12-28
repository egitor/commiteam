# 0028. The platform owns the description of a PR

Status: accepted.

Source: the task of the owner "The description of a PR belongs to the platform". It replaces the older rule that the platform keeps the text of the owner in the description.

## Decision

The platform owns the whole description of a PR, also of a PR that somebody opened by hand. Each write replaces the description. A text that somebody changed by hand never stops or pauses a task. The description says that the platform replaces it, that feedback goes through `send-back` and that the platform does not read the comments. The platform changes only the description, never the comments.

There are two kinds of writes:

- **The full text**, when the platform opens or takes over a PR and after a push: the warning about protected files if there is one, the notice and the report.
- **A correction of the warning**, before a push and after the base moved: the warning, the notice and the report of the published commit.

A correction keeps the report only if all of this is true:

- Its hash shows that it is still the text of the platform.
- Its section "Commit" names the commit that the PR has now. A quoted text with the same words does not count, and neither does a report that names no commit.
- It fits together with the warning.

Otherwise the report is left out. It is not built again, because the task already has a newer head, base and feedback. One line says why it is left out, but not for a report that somebody changed or removed by hand. A description that a correction writes without the report has `Closes #N` if the task has an issue, so that the merge still closes the issue.

Only a warning at the start of the description counts as a warning. A correction that has nothing to change writes nothing. A report of another commit is something to change, also if the warning is right or there is nothing to warn of.

A text that is longer than GitHub takes never pauses a task. The platform shortens it and says what was cut. In the full text it cuts, in this order: the parts of the report, the check command, the oldest rounds of feedback, and last the command for the tests on the host, which the warning then replaces with its place in the configuration. A correction takes the warning with or without this command, so both forms count as right.

## Options

- Keep the text of the owner around the report.
- Own the whole description (chosen).
- In a correction, write only the warning and the notice. A PR could then stay without its report for a long time, although nobody touched it.

## Reasons

- To keep the text of the owner, the platform had to find its own text between it. When it was not sure, it paused the task without an end, and no other task could start.
- The step can stop right after a correction. The owner then decides about the PR with this text, so the report stays when the platform can prove it.

## Limits

- Own text in the description gets lost, also text that was saved a moment before the platform writes.
- Between two writes of the platform, a change by hand stays in the description. It can also hide the warning, until the next write.
- If somebody saves the description at the same moment as the platform, GitHub does not confirm the text. The task can then pause once.
- After a push, the report can describe the earlier commit until the next write of the platform. It names its commit. A correction does not keep such a report. If the step stops before the correction, for example because the history of the base branch was rewritten, the report stays.
- If somebody changed or removed the report by hand, a correction writes only the warning, the notice and the line for the issue. The report is missing until the next full text.
- If somebody changed the description by hand and the warning needs no correction, the text stays until the next write, also without `Closes #N`.
- With nothing to warn of, an old warning below text that somebody added by hand stays until the next full text.
- If the previous version left out a report, and the warning is still right, the description gets no `Closes #N` until the next write.
- A correction can also leave out a report that the previous version wrote, if a quoted text in it has the line ends of another system.
- In a very long description the owner sees only the start of each long text, and only the newest rounds of feedback.
- After a correction that leaves out the report, the PR has no report until the next full text.
- For a very large PR, the page of GitHub may not show all files of a cut list.
- A PR that is already open gets the notice at its next write.
