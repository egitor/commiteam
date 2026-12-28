# 0005. Keep the platform, configuration and project apart

Status: accepted.

## Decision

The platform, the private control configuration and the project live in separate repositories. The configuration is the entry point and tells the platform which project to run. The runner refuses a configuration inside that project and blocks mounts that overlap the platform checkout, project checkout, configuration folder or state folder. The loop and `status` apply the same refusals to all roles of the workflow before a step starts ([ADR 0032](0032-wait-while-the-configuration-is-wrong.md)).

## Options

- Put platform and project packages in one repository and test the import boundary.
- Separate the repositories and keep the configuration in the platform repository.
- Put the control configuration in its own repository (chosen).

## Reasons

- The project can change independently of the roles and tools that work on it. [Vision, principle 4](../VISION.md#3-principles)
- The platform can run other projects without carrying their settings or data.
- The host can hold a GitHub token scoped to the project repository. [ADR 0006](0006-credentials-stay-on-the-host.md)
