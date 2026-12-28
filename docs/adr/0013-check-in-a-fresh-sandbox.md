# 0013. Check in a fresh sandbox

Status: accepted.

## Decision

The host runs the project's check command in a fresh sandbox on the exact commit before model review. The check uses a shell role without repository write access or extra host folders. Project rules keep the files that set up the checks outside the author's write zone. [Vision, section 4.5](../VISION.md#45-deterministic-checks)

## Options

- Trust the author's report (retrospective).
- Run the check in the author's sandbox (retrospective).
- Check the exact commit in a fresh sandbox (chosen).

## Reasons

- The host gets evidence of the result from a clean environment. [Vision, principle 6](../VISION.md#3-principles)
- The check runs code before review and can send its output back to the author, so it needs limited access. [ADR 0020](0020-real-data-only-for-roles-without-an-llm.md)

## Limits

Code in the author's write zone can still weaken a test. Review must cover those changes too.
