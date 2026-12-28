# Getting started

You need [Docker](https://docs.docker.com/get-started/get-docker/), and an agent that speaks MCP, such as Claude Code. A model that organizes what knowr is told is optional.

## 1. Install knowr

```bash
docker run --rm viyh/knowr knowr install | sh
```

This puts the `knowr` command in `~/.local/bin`, starts knowr with your data in `~/knowr`, and prints a link to set it up. If your terminal can't find `knowr` yet, it also prints the line that fixes that.

- **To read it first,** leave out `| sh`, and it prints the script without running it.
- **To change the folder, the web UI's port, or the port agents connect to,** add `--data DIR`, `--port PORT`, or `--agent-port PORT` before the `|`.
- **To see what it started,** run `docker ps`. knowr starts again with Docker, such as after a reboot, and only this computer can reach it.

## 2. Choose a username and password

Open the link, and choose them there. It works once, within an hour, and signs your browser in. For a new one:

```bash
knowr setup
```

`knowr ui` prints the web UI's address, for later. To use knowr's commands, sign in from the terminal too. It lasts an hour, unless you [set another time](reference.md#settings-for-all-of-knowr):

```bash
knowr login
```

## 3. Connect your agent

```bash
knowr connect claude-code --apply
```

For another agent, use `codex`, `agy`, or `copilot`. It shows what it would add to the agent's settings, and asks first: knowr's tools, with a token of the agent's own, and hooks, which give the agent your rules and matching notes without it having to ask. Codex also needs you to run `/hooks` and trust them.

Then it asks whether to collect what the agent already knows: its memory files and your instructions for it. Before you answer, it lists the files, and says where they're sent if the model that distills isn't on your computer. A yes starts [the vacuum](vacuum.md), which copies them and keeps watching them for changes. If you say no, you can start it later with `knowr vacuum claude-code --watch`. Copilot CLI has no files that it collects.

[Connecting agents](connecting-agents.md) covers Claude Desktop, Ollama, and doing it by hand.

## 4. Tell it something

In any project, tell your agent:

```
> Remember to always install Python packages with uv.
```

Or choose **Add** in the web UI. Either way, every connected agent can find it right away.

## 5. Choose what organizes it

What knowr is told starts out as a queued **source**: searchable, but not on any page. Something has to read it and turn it into **claims**, which is called distilling:

- **A model, on its own.** Best for everyday use. It can be a local one, through Ollama, or a paid one.
- **An agent, when you ask.** [Let it distill](connecting-agents.md#what-a-client-may-do), then tell it to "distill what's waiting in knowr".

Without either, search still works, but nothing is put on pages, merged, or checked for contradictions.

To have a model do it, add one on the web UI's Configuration page, under **Models**, and choose it there. Then start it:

```bash
knowr start
```

It distills what's waiting, then each new change as it arrives, and starts again with Docker. [Distill](distill.md) covers which models work, and what a hosted one is sent.

## Without the installer

To run the container yourself, make the folder first, so that it's yours:

```bash
mkdir -p ~/knowr
docker run -d --name knowr --restart unless-stopped --user "$(id -u):$(id -g)" -v ~/knowr:/data -v knowr-copies:/var/cache/knowr/copies -p 127.0.0.1:8767:8767 -p 127.0.0.1:8765:8765 viyh/knowr
docker exec knowr knowr setup
```

The last line prints the link to set it up. Port 8767 is the web UI's, and 8765 is for agents. For the `knowr` command, run the installer too: it adds the command, and leaves a container that's already there alone.

## Next

- [Using knowr](using-knowr.md): searching, reviewing, and undoing
- [Maintaining knowr](maintaining.md): updating, backing up, and removing it
- [Troubleshooting](troubleshooting.md)
