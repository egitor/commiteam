# Example configuration

This folder is an example of a control configuration. It tells the platform which repository the agents work in, who does which step, and with which rights. It is made for a Python project that uses `uv` and has the command `make check`.

| File | What it has |
|---|---|
| `config.yaml` | The project, the workflow, the files that agents may change, the sandboxes and the access to GitHub or GitLab |
| `roles/*.yaml` | The model, the limits and the rights of each role |
| `roles/prompts/*.md` | The prompts |
| `build-image.sh` | Builds the sandbox image with the packages of your project |

The platform reads this folder only from the outside: the agents of your project never see it.

## Before the first task

You need macOS, `uv`, Docker Sandboxes (`sbx`), a Claude and a ChatGPT subscription, and a GitHub repository or a GitLab project with a local clone of it. To get the command `commiteam`, see [Installation](../README.md#installation) in the README of commiteam. You need no clone of commiteam for it.

1. **Copy the folder.** The installed package does not have it. Take it from the repository of commiteam, on GitHub or from a clone on any Mac, and copy it for example to `~/projects/example-control`. Keep it in a git repository of its own. It must not be inside the project: the platform refuses that.
2. **Change `config.yaml`:** `repo`, `state_dir`, `author`, `zones` and `github`, or [`gitlab` in place of it](#a-project-on-gitlab).
3. **Log in** to Claude and to Codex in Docker Sandboxes ([documentation](https://docs.docker.com/ai/sandboxes/)). `sbx secret ls` shows the saved logins. The credentials stay on the host.
4. **Create a token.** For GitLab, see [below](#a-project-on-gitlab). For GitHub, use a fine-grained token for this one repository: Contents and Pull requests with read and write, and Issues with read if you add tasks from issues. Save it in the Keychain. The command asks for the token, so it does not get into the history of your shell:

   ```
   security add-generic-password -a "$USER" -s commiteam-github-example -w
   ```

5. **Build the images** and write the two printed names into `config.yaml`:

   ```
   ./build-image.sh claude
   ./build-image.sh codex
   ```

## A project on GitLab

The platform works with gitlab.com and with the GitLab server of a company, over `https`. A server under a path, such as `https://example.com/gitlab`, is not supported.

- In `config.yaml`, delete the block `github` and use the block `gitlab`: `url`, `project` with all its groups, and `token_command`.
- Create a token with the role **Developer** and the scope **api**, for example a project access token. Save it in the Keychain as above, under the name in `token_command`.
- Make `main` a **protected branch**, so that this token cannot merge into it or push to it. GitLab carries out a line of a description that starts with `/` as a command, and this protection holds also then.
- For a server with a certificate of your company, set `ca_file` to the file with the certificates to trust. The check of the certificate is always on. Python checks more strictly than git: for example, the certificate of your authority needs the extension "key usage".
- Change the git host or the project only when no task is unfinished. The queue knows a PR only by its number, so a task could get the state of an unrelated PR.
- In your clone of the project, keep no git settings that change where or how git connects, such as `url.<x>.insteadOf` or a proxy. The platform does not check them.
- Keep `publish.merge: manual`: only you merge, on the page of GitLab. The platform sees it and marks the task as merged.
- `add --issue NUMBER` takes an issue of the project, but [no confidential one](../docs/VISION.md#47-tasks-notifications-and-the-digest).

## Work with tasks

Add a task with a title and a text, then start the loop:

```
CONFIG=~/projects/example-control/config.yaml
commiteam --config $CONFIG add "Add a dark mode" < task.md
commiteam --config $CONFIG run
```

A good task says what must work at the end, for example in a list "Done when". `status` shows the open tasks, and `show ID` shows one task and what you can do with it. `--help` lists all commands.

## Change the example

- **Only Claude:** in `analyst.yaml` and `reviewer.yaml`, set `agent: claude` and `model: claude-opus-5-6`, and remove `codex` from `sandboxes`. The engineer and the reviewer must have different models. The platform warns that both are from one vendor.
- **Automatic merge:** `merge: auto` lets the platform merge after a passed check and an approval. Start with `manual` until you trust your checks and prompts.
- **Prompts:** they are short on purpose. Extend them for your project when you see what the agents miss. Keep the JSON object at the end of the prompts of the analyst, the architect and the reviewer: the platform reads exactly this form.
- **Project rules** belong into `AGENTS.md` of your project, not into the prompts.
