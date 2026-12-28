# 0020. Real data only for roles without an LLM

Status: accepted.

## Decision

The control configuration gives access to data that models must not see only to shell roles running reviewed project code. Only shell roles can get writable host folders, and a shell role without repository write access gets no extra host folders. A shell role that writes to the repository needs an output size limit, and the host checks its commits. [ADR 0004](0004-host-checks-agent-commits.md)

## Options

- Give an LLM role a read-only mount of the real data (retrospective).
- Run the project command directly on the host (retrospective).
- Run reviewed code in a shell sandbox and check its output on the host (chosen).

## Reasons

- A read-only mount still lets a model see everything in the folder.
- A sandbox limits what the command can reach, and output checks limit what can enter the repository.

## Limits

Some data can still reach allowed files within the output limit. The job queue and automatic job merge are deferred. The host refuses a writable folder for an LLM role, but not a read-only one. So the control configuration must not give real data to such a role.
