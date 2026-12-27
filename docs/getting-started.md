# Getting started

You need [Docker](https://docs.docker.com/get-started/get-docker/), and an agent that speaks MCP, such as Claude Code. A model that organizes what knowr is told is optional.

## 1. Install knowr

```bash
docker run --rm viyh/knowr knowr install | sh
```

This puts the `knowr` command in `~/.local/bin`, starts knowr with your data in `~/knowr`, and prints a link to the web UI. If your terminal can't find `knowr` yet, it also prints the line that fixes that.

- **To read it first,** leave out `| sh`, and it prints the script without running it.
- **To change the folder or the web UI's port,** add `--data DIR` or `--port PORT` before the `|`.
- **To see what it started,** run `docker ps`. knowr starts again with Docker, such as after a reboot, and only this computer can reach it.

## 2. Open the web UI

The link signs your browser in. It works once, within 10 minutes. For a new one:

```bash
knowr ui
```

## 3. Connect your agent

```bash
knowr connect claude-code --apply
```

For another agent, use `codex`, `agy`, or `copilot`. It shows what it would add to the agent's settings, and asks first: knowr's tools, and hooks, which give the agent your rules and matching notes without it having to ask. Codex also needs you to run `/hooks` and trust them.

[Connecting agents](connecting-agents.md) covers Claude Desktop, Ollama, and doing it by hand.

## 4. Tell it something

In any project, tell your agent:

```
> Remember to always install Python packages with uv.
```

Or choose **Add** in the web UI. Either way, every connected agent can find it right away.

## 5. Choose what organizes it

What knowr is told starts out as a queued **source**: searchable, but not on any page. Something has to read it and turn it into **claims**, which is called distilling:

- **A model, on its own.** Best for everyday use. It can be a local one, through Ollama, or a paid one. See [Distill](distill.md).
- **An agent, when you ask.** Tell a connected agent to "distill what's waiting in knowr".

Without either, search still works, but nothing is put on pages, merged, or checked for contradictions.

## 6. Bring in what your agents already know

The vacuum copies the memory files your agents keep, and watches them for changes. See what it would send, then start it:

```bash
knowr vacuum claude-code --dry-run
knowr vacuum claude-code --watch
```

[The vacuum](vacuum.md) lists exactly which files it reads.

## Without the installer

To run the container yourself, make the folder first, so that it's yours:

```bash
mkdir -p ~/knowr
docker run -d --name knowr --restart unless-stopped --user "$(id -u):$(id -g)" -v ~/knowr:/data -p 127.0.0.1:8767:8767 viyh/knowr
```

`docker exec -it knowr knowr COMMAND` then does what `knowr COMMAND` does, except for `start`, `stop`, `update`, and `vacuum`, which need the command on your computer. `knowr install` adds it, and leaves a container that's already there alone.

## Next

- [Using knowr](using-knowr.md): searching, reviewing, and undoing
- [Maintaining knowr](maintaining.md): updating, backing up, and removing it
- [Troubleshooting](troubleshooting.md)
