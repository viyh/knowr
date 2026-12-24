<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.svg">
    <img src="docs/images/logo-light.svg" height="52" alt="knowr">
  </picture>
</h1>

**Global context for your AI agents.**

Tell knowr something once, and any agent can ask for it later, in any project or session.

## How it works

![Agents such as Claude Code, agy, and Ollama tell knowr what they learn, imports bring in memories and docs, a local or paid model resolves conflicts, and agents ask knowr and get cited answers](docs/images/architecture.svg)

What one agent learns, every other agent knows:

![On Monday Claude Code learns to install Python packages with uv; on Thursday Ollama, in another project, recalls it from knowr and runs uv sync](docs/images/global-context.svg)

- **Self-hosted.** Runs on your machine or your server, with no cloud service or account. Your data is Markdown in git.
- **Cited and reversible.** Every claim links to its source, and any change can be undone.
- **Automatic.** Changes apply on their own. Look them over whenever you like, or have some wait for your approval.
- **Finds what you mean.** Search matches words, and claims that say the same thing in other words. It runs on the CPU, with no network and nothing to set up.
- **Any model, or none.** Search and storage need none. To organize what it's told, use a local one through Ollama, or a paid one.
- **Safe by default.** Nothing is open to your network, there are no passwords to set, and knowr refuses secrets it recognizes.

## Quick start

**1. Start knowr.** Your data stays in `~/knowr`. On Linux, [run it as your user](docs/commands.md#starting-knowr).

```bash
docker run -d --name knowr -v ~/knowr:/data -p 127.0.0.1:8767:8767 viyh/knowr
```

**2. Open the web UI** with the link this prints.

```bash
docker exec knowr knowr ui
```

**3. [Connect your agent](docs/connecting-agents.md):**

```bash
# Claude Code
claude mcp add --scope user knowr -- docker exec -i knowr knowr mcp

# Codex
codex mcp add knowr -- docker exec -i knowr knowr mcp

# agy
agy mcp add knowr -- docker exec -i knowr knowr mcp
```

For Ollama, see [chatting with a local model](docs/chat.md).

**4. Give it something to remember.** In any project, tell your agent:

```
> Remember to always install Python packages with uv.
```

Your agent tells knowr, and from then on every agent you connect knows it.

## Web UI

| What needs you, and what's happening now | A change waiting for approval |
|:---|:---|
| ![Home, showing each part's status, what needs you, and what's happening now](docs/images/ui-home.png) | ![The Review view, showing what a change would replace and add, and its source](docs/images/ui-review.png) |
| **Every page, sorted and filtered** | **Every setting** |
| ![The Pages view, listing pages by when they last changed](docs/images/ui-pages.png) | ![The Configuration view, showing which changes apply on their own and which wait for approval](docs/images/ui-configuration.png) |

## Docs

- [How it works](docs/how-it-works.md)
- [Commands, settings, and the web UI](docs/commands.md)
- [Connecting agents](docs/connecting-agents.md)
- [Pulling in memories](docs/vacuum.md) your agents already have
- [Processing with a local model](docs/processing.md), to organize what knowr is told
- [Searching by meaning](docs/search.md), and using another search model
- [Chatting with a local model](docs/chat.md)
- [Hooks for Claude Code, Codex, and agy](docs/hooks.md)
- [Security and network access](docs/security.md)
- [Teams](docs/teams.md) (unstable)
- [Development and building](docs/development.md)
- [Design spec](spec/README.md)

knowr is pre-release and [MIT licensed](LICENSE). Its image includes [mdbr-leaf-ir](https://huggingface.co/MongoDB/mdbr-leaf-ir), MongoDB's search model, under the [Apache 2.0 license](https://www.apache.org/licenses/LICENSE-2.0).
