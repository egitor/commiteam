# 0025. The same vendor may check, with a warning

Status: accepted.

Source: the task of the owner "Let roles that check each other use the same vendor, with a warning" and the owner's answer to the question of the analyst about it. It supersedes [0014](0014-another-vendor-checks.md).

## Decision

The two roles of a pair may use models of one vendor. The pairs are the analyst with the architect, and the engineer with the reviewer. Another vendor stays the default advice. The analyst and the architect may also use the same model, in separate runs. The engineer and the reviewer need different models: the host refuses such a configuration, and a review by the model of any engineer who wrote a part of the commit does not count. An engineer who kept the result of a merge ([0021](0021-carry-finished-work-onto-a-moved-base.md)) counts like one who wrote a part.

For a pair with one vendor the host warns at the start of the loop, in `status` and in the PR. The digest names a merged task if a model of the same vendor approved the merged commit. The warning stops nothing, costs no attempt and does not switch off the automatic merge. In the PR the warning is a part of the report of the platform.

The run records are the proof of who worked, not the configuration. A run that the host refused stays in the history, but its verdict is no proof. Only the warnings about the next work, at the start and in `status`, read the configuration. [ADR 0017](0017-publish-only-the-proven-commit.md)

## Options

- Forbid one vendor in a pair, as before.
- Allow it without a trace.
- Allow it with a warning (chosen).

## Reasons

- The owner chooses the best models for the roles, and can go on with one vendor when the limit of the other is used up.
- Models of one vendor more often miss the same error. The owner must know this, also later, when the change is already merged. [Vision, principle 7](../VISION.md#3-principles)
- No one approves their own work. So the engineer and the reviewer never share a model, and another effort does not make another model.
- A plan is not merged. The review of the code comes after it, so one model for the analyst and the architect is a smaller risk.
- The roles can change between two steps. A warning from the configuration could then name models that did not do the work.

## Limits

- Models are compared by the vendor and the recorded name. Two names of one model count as two models.
- The host does not check that the checker is not weaker than the author. This is the judgment of the owner.
- If a run record does not name the vendor of an engineer, the task stops before the review and before a push, also without a reviewer. If the vendor is the same and a model is not recorded, the review stops too.
- The report changes only after the push. Until then an open PR can have a new commit without its warning.
