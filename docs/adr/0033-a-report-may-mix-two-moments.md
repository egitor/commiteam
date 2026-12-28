# 0033. A report may mix two moments

Status: accepted.

## Decision

A command that only reads, such as `status`, `show`, `timeline` or `digest`, may show a mix of the state before and after one save of the loop. This is no defect if the same command shows the right state when it is called again. The weekly digest that the loop writes follows the same rule.

The rule does not cover:

- a command that changes a task;
- a decision of the loop, such as the next step or a merge;
- an error that ends the command or the loop, also if it happens only in such a moment;
- a text that is still wrong at the next call.

## Options

- Read the queue, the configuration and the repository for each report as one moment. Only the queue has transactions, so the loop would have to stop while a report reads.
- Compare the state before and after the reading, and read again after a change. This adds code and tests to each report.
- Accept the mix (chosen).

## Reasons

- The loop saves a step in a moment, and the maintainer reads a report rarely. A mix loses no work, and the next call corrects it.
- The review of one task found three such mixes. Two of the three corrections did not stay in the code.

## Limits

- The maintainer can see two lines that do not fit together, and nothing in the report says so.
- `show` reads its task, the runs and the timeline in one transaction. This stays, but it is no rule for other reports.
- The saved digest of a week is not written again, so a mix stays in this file. The command `digest` shows the present state.
