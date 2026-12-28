# 0029. The platform writes the folder of the specification and the design

Status: accepted, in part superseded by [0034](0034-keep-the-approval-when-the-base-moves.md).

Source: the task of the owner "Keep the specification and the design in the project".

## Decision

For every project, without a setting, the platform writes the specification and the design of a task into `docs/spec/<folder>/` in the branch of the task. So the check, the review and the merge are about one commit with the code and the texts.

- The folder has the time when the task was added, the number of the task and words of its title. Both files start with `<!-- fmt: off -->` and an empty line. The full text follows unchanged.
- The platform adds the folder after the run of the engineer, before the check, as a commit of its own. It restores what the engineer changed there. This commit is recorded in the queue, so it is nobody's work.
- A moved base is merged without the folder, and the folder is added to the result.
- Comparisons that ask if a task has any work leave the folder out. Its files, with exactly the texts of the platform, do not make a PR wait for the owner.

## Options

- Let the agents write the files. A role that only reads would need a write right, and the texts could change on the way.
- Write the folder after the merge, in a second commit. `git blame` would not lead to it, and nobody would check or review it.
- Find the commits of the platform in git by their author or message. That is no proof, and `status` reads who wrote a branch without a repository.
- Merge a moved base with the folder in place. git can report a conflict in the folder or move it when the base renames `docs/`. It can also take a file of the folder for the new name of a deleted file, and then a change of the base gets lost without a conflict.
- Merge with `git merge-tree --merge-base`, without an extra commit. It needs a newer git than [ADR 0021](0021-carry-finished-work-onto-a-moved-base.md) asks for.

## Reasons

- `git blame` leads from a line to a commit on the base branch that adds the texts, so no line in the commit message is needed.
- `ruff format --check` also formats the Python blocks in Markdown. The first line stops it, and GitHub does not show the line.

## Limits

- The reviews are not in the project, and neither is the feedback that the owner gives after the design.
- A PR from before this decision can stay without a folder.
- The first line helps only with ruff. A text with the line `<!-- fmt: on -->`, or a check that refuses the files for another reason, brings the task to the owner. The owner changes the check of the project and uses `retry --from implement`, which drops the earlier work of the engineer.
- Only a squash keeps the code and the folder in one commit.
- The branch has commits of the platform. If the owner squashes in the browser, the text that GitHub proposes can list them.
- If the project has a file or folder `Docs` in other letter case, git gets both names. A Mac cannot keep them apart, so a checkout there can miss files.
- If the base already has a folder with the same name, the platform replaces its content. This needs the same task number, minute and title, for example from a second queue for the same project.
