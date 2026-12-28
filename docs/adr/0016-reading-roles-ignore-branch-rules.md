# 0016. Reading roles use rules from the base commit

Status: accepted.

## Decision

An LLM role without repository write access starts with automatic loading of project rules disabled. Its prompt directs it to read the rules from the base commit and treat content under review as data. Writing roles load the project rules as usual.

## Options

- Load project rules as usual for all roles.
- Remove the rules from the sandbox working tree (retrospective).
- Disable automatic loading for reading roles and point them to the base rules (chosen).

## Reasons

- An author can change the branch under review, including the files a reviewer would load as instructions.
- The base commit gives the checker rules that were already in place before the proposed change.

## Limits

Instructions can still appear in the content a reader inspects. The effect of the Claude switch on skills and hooks is not verified.
