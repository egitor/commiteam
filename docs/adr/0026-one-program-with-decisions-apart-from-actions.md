# 0026. One program, with decisions apart from actions

Status: accepted.

## Decision

The platform is one program with modules. The state machine of [ADR 0009](0009-deterministic-state-machine.md) stays in the middle. Around it:

- **Decisions.** A function that chooses the next step, compares facts or builds a text has no input and output. It gets the saved facts and returns the result. This style is called "functional core, imperative shell".
- **Actions.** A step reads the facts, calls the decisions and then acts. It holds no rules of its own.
- **Adapters.** Each outside system has one module that talks to it: GitHub, the state store, the sandbox, and also git. [Vision, section 4.8](../VISION.md#48-boundaries-and-adapters) lists the boundaries.
- **Repeated actions.** Before an action outside, the step saves what it is going to do. After a crash or a lost reply, it first reads what already happened there, and only then acts again.
- **One duty for each module.** The text of a PR, the input of the agents and the merge of a moved base each get their own module.

## Options

- Leave the structure as it is.
- Split the platform into services with a message queue.
- Save events only, and build the state from them (event sourcing).
- Use full layers with an interface for every class and a container that connects them.
- One program with a functional core, adapters and one duty for each module (chosen).

## Reasons

- Before this decision, `machine.py` had about 2,800 lines. About 950 of them built PR texts, built the input of agents or handled a moved base. A change in one of these duties can break another one, and two tasks in one file give merge conflicts.
- Decisions without input and output can be tested with plain values. Today many of these tests need a fake GitHub, fake agents and a real git repository.
- There is one user, one machine and one task at a time ([ADR 0012](0012-one-task-at-a-time.md)). Services and event sourcing add ways to fail and solve no problem that we have. The timeline of [ADR 0022](0022-record-the-timeline-of-each-task.md) already gives the history.
- An interface with one implementation, in a place that is not a boundary, only adds code to read.

## Limits

- The orchestrator and the runner follow this.
- Some decisions need a new fact in the middle, for example the head of a PR after a push. Then the step has several rounds of read, decide and act.
- A check cannot prove that a decision is in the right place. `ruff` can only limit the complexity of a function. The limit in `pyproject.toml` is 10. No function in `src/` has the mark `noqa: C901`. Some helpers in `tests/` still have it.
