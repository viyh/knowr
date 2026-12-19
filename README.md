# knowr

**Global context for your AI agents.**

Tell knowr something once, and any agent can ask for it later, in any project or session.

![Agents such as Claude Code, agy, and Ollama tell knowr what they learn, imports bring in memories and docs, a local or paid model resolves conflicts, and agents ask knowr and get cited answers](docs/images/architecture.svg)

- **Self-hosted.** Runs on your machine or your server, with no cloud service or account. Your data is Markdown in git.
- **Safe by default.** No open ports or passwords to set, and secrets are refused at the door.
- **Cited and reviewed.** Every claim links to its source. Risky changes wait for you, and any change can be undone.
- **Any model, or none.** Search needs no model. To organize what it's told, use a local model like Ollama, or a paid one.

## Quickstart

```bash
docker run -d --name knowr viyh/knowr
```

**Keep your data in a folder** you can read and back up:

```bash
docker run -d --name knowr -v ~/knowr:/data viyh/knowr
```

**Set your time zone** in `~/knowr/config.yaml`, then `docker restart knowr`:

```yaml
timezone: America/Los_Angeles
```

## Usage

![On Monday Claude Code learns to install Python packages with uv; on Thursday Ollama, in another project, recalls it from knowr and runs uv sync](docs/images/global-context.svg)

**Connect Claude Code**, or [another agent](docs/agents.md):

```bash
claude mcp add --scope user knowr -- docker exec -i knowr knowr mcp
```

**Use it in Claude Code:**

```
> Remember: don't overexplain, and never use em dashes.
> Remember to always install Python packages with uv.
```

**Use it from a shell:**

```bash
echo "Always install Python packages with uv." | docker exec -i knowr knowr tell -
docker exec knowr knowr ask "python packages"
```

**Gather Claude Code's memories from every project**, and keep them current:

```bash
git clone https://github.com/viyh/knowr.git && cd knowr
./scripts/knowr-vacuum claude-code --dry-run
./scripts/knowr-vacuum claude-code --watch
```

**Chat with an Ollama model** that uses knowr (needs uv):

```bash
./scripts/knowr-chat gemma4:26b
```

## Build

```bash
git clone https://github.com/viyh/knowr.git && cd knowr
docker build -t viyh/knowr .
```

## Docs

- [How it works](docs/how-it-works.md)
- [Commands and settings](docs/commands.md)
- [Connecting agents](docs/agents.md)
- [Digesting with a local model](docs/digesting.md)
- [Pulling in memories](docs/vacuum.md)
- [Claude Code hooks](docs/claude-code-hooks.md)
- [Chatting with a local model](docs/chat.md)
- [Security and network access](docs/security.md)
- [Teams](docs/teams.md)
- [Development and roadmap](docs/development.md)
- [Design spec](spec/README.md)

knowr is pre-release and [MIT licensed](LICENSE).
