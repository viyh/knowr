# Getting started

You need [Docker](https://docs.docker.com/get-started/get-docker/), and an agent that speaks MCP, such as Claude Code. A model that organizes what knowr is told is optional.

## 1. Start knowr

**On macOS:**

```bash
docker run -d --name knowr --restart unless-stopped -v ~/knowr:/data -p 127.0.0.1:8767:8767 viyh/knowr
```

**On Linux,** Docker keeps each folder's real owner, so make the folder first and run knowr as yourself:

```bash
mkdir -p ~/knowr
docker run -d --name knowr --restart unless-stopped --user "$(id -u):$(id -g)" -v ~/knowr:/data -p 127.0.0.1:8767:8767 viyh/knowr
```

- `-v ~/knowr:/data` keeps your data in `~/knowr`, where it outlives the container.
- `-p 127.0.0.1:8767:8767` lets this computer, and no other, open the web UI.
- `--restart unless-stopped` starts knowr again with Docker, such as after a reboot.
- If you give the container another name, add `-e KNOWR_CONTAINER=NAME`, so the commands knowr shows you use it.

## 2. Open the web UI

This prints a link that signs your browser in. It works once, within 10 minutes:

```bash
docker exec knowr knowr ui
```

## 3. Connect your agent

```bash
# Claude Code
claude mcp add --scope user knowr -- docker exec -i knowr knowr mcp

# Codex
codex mcp add knowr -- docker exec -i knowr knowr mcp

# agy
agy mcp add knowr -- docker exec -i knowr knowr mcp
```

[Connecting agents](connecting-agents.md) covers Claude Desktop, Ollama, and hooks, which give an agent your rules and matching notes without it having to ask.

## 4. Tell it something

In any project, tell your agent:

```
> Remember to always install Python packages with uv.
```

Or choose **Add** in the web UI. Either way, every connected agent can find it right away.

## 5. Choose what organizes it

What knowr is told starts out as an unprocessed **source**: searchable, but not on any page. Something has to read it and turn it into **claims**, which is called processing:

- **A model, on its own.** Best for everyday use. It can be a local one, through Ollama, or a paid one. See [Processing](processing.md).
- **An agent, when you ask.** Tell a connected agent to "process what's waiting in knowr".

Without either, search still works, but nothing is put on pages, merged, or checked for contradictions.

## 6. Bring in what your agents already know

The vacuum copies the memory files your agents keep, and watches them for changes. It uses a [script](#the-scripts) from this repo. See what it would send, then start it:

```bash
./scripts/knowr-vacuum claude-code --dry-run
./scripts/knowr-vacuum claude-code --watch
```

[The vacuum](vacuum.md) lists exactly which files it reads.

## The scripts

The vacuum, unattended processing, and a few other things run from scripts in this repo:

```bash
git clone https://github.com/viyh/knowr.git ~/knowr-repo
cd ~/knowr-repo
```

Commands that start with `./scripts/` in these docs run from that folder.

### Typing just `knowr`

Every command runs inside the container, as `docker exec -it knowr knowr COMMAND`. To type `knowr COMMAND` instead, link the script into a folder on your `PATH`, then open a new terminal. If `~/.local/bin` is already on your `PATH`, skip the last line.

On macOS, with zsh:

```zsh
mkdir -p ~/.local/bin
ln -s ~/knowr-repo/scripts/knowr ~/.local/bin/knowr
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile
```

On Linux, with bash:

```bash
mkdir -p ~/.local/bin
ln -s ~/knowr-repo/scripts/knowr ~/.local/bin/knowr
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
```

## Next

- [Using knowr](using-knowr.md): searching, reviewing, and undoing
- [Maintaining knowr](maintaining.md): updating, backing up, and removing it
- [Troubleshooting](troubleshooting.md)
