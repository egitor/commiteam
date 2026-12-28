# 0003. Strict role files

Status: accepted.

## Decision

The control configuration declares role permissions in YAML. The loader rejects unknown keys, missing required fields and invalid values. LLM roles name a model and effort explicitly. A ceiling that protects the host, such as the sandbox memory cap, is set in host code.

## Options

- Fill in missing permissions from defaults (retrospective).
- Let the role file set the host ceiling (retrospective).
- Require explicit permissions and enforce host ceilings in code (chosen).

## Reasons

- A typo should stop the run before it can silently change access.
- A role can ask for fewer resources within the host's fixed ceiling.
- The owner can change a model or its effort in one role file.
