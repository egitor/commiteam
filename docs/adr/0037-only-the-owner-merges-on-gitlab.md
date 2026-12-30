# 0037. GitLab is the second git host, and only the owner merges there

Status: accepted.

## Decision

A project is on GitHub or on GitLab: `config.yaml` has exactly one of the keys `github` and `gitlab`. Each host has its own adapter behind one interface. The rules of a fetch and of a push are shared.

A saved PR number alone does not prove which PR it is, because `config.yaml` can name another server later. So the platform uses a GitLab PR only if it comes from the branch of the task in the configured project.

A host can show an old commit of a PR long after a push. On both hosts the platform says that somebody else changed a branch only if git does not show the expected commit there.

On GitLab only the owner merges. `merge: auto` is refused, and the adapter sends no request that merges. The server protects `main` too: it is a protected branch, and the token has the role Developer.

## Options

- Merge automatically on GitLab too, with the same proof as on GitHub.
- Leave each merge to the owner (chosen).

## Reasons

- The automatic merge needs rules for GitLab that are not designed and tested yet, for example for a moved base and for pipelines.
- GitLab carries out lines of a description that start with `/` as commands, for example `/merge`. The texts of agents and of the owner are in code blocks, and the server rules hold if a command gets through.
