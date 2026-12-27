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
- **Keeps itself tidy.** Notes about one subject are gathered on one page, repeated ones are merged, and big pages are split.
- **Finds what you mean.** Search matches words, and claims that say the same thing in other words. It runs on the CPU, with no network and nothing to set up.
- **Any model, or none.** Search and storage need none. To organize what it's told, use a local one through Ollama, or a paid one.
- **Safe by default.** Nothing is open to your network, each agent has a token of its own and only the permissions you give it, and knowr refuses secrets it recognizes.

## Quick start

**1. Install knowr.** You need [Docker](https://docs.docker.com/get-started/get-docker/). This starts knowr, with your data in `~/knowr`, and prints a link where you choose a username and password. Leave out `| sh` to [see what it does](docs/getting-started.md#1-install-knowr) first.

```bash
docker run --rm viyh/knowr knowr install | sh
```

**2. [Connect your agent](docs/connecting-agents.md).** This shows what it changes in the agent's settings, and asks first:

```bash
# Claude Code
knowr connect claude-code --apply

# Codex
knowr connect codex --apply

# agy
knowr connect agy --apply

# Copilot CLI
knowr connect copilot --apply
```

**3. Give it something to remember.** In any project, tell your agent:

```
> Remember to always install Python packages with uv.
```

From then on, every agent you connect can find it.

**Next,** choose [a model to organize](docs/distill.md) what knowr is told, and [bring in the memories](docs/vacuum.md) your agents already have.

## Web UI

| What needs you, and what's happening now | A change waiting for approval |
|:---|:---|
| ![Home, showing each part's status, what needs you, and what's happening now](docs/images/ui-home.png) | ![The Review view, showing what a change would replace and add, and its source](docs/images/ui-review.png) |
| **Every page, sorted and filtered** | **Every setting** |
| ![The Pages view, listing pages by when they last changed](docs/images/ui-pages.png) | ![The Configuration view, showing which changes apply on their own and which wait for approval](docs/images/ui-configuration.png) |

## Docs

**Start**

- [Getting started](docs/getting-started.md): install knowr, connect an agent, and what to do next
- [Using knowr](docs/using-knowr.md): the web UI, searching, reviewing, and undoing
- [How it works](docs/how-it-works.md): the pieces, and the words knowr uses

**Set up**

- [Connecting agents](docs/connecting-agents.md): Claude Code, Codex, agy, Copilot CLI, Claude Desktop, and Ollama, with hooks
- [Spaces and devices](docs/spaces.md): what each of your devices gets
- [Distill](docs/distill.md): a local or hosted model that turns notes into claims
- [The vacuum](docs/vacuum.md): bringing in the memories your agents already have
- [Defrag](docs/defrag.md): how knowr keeps itself tidy
- [Searching by meaning](docs/search.md): the search model, and using another

**Run**

- [Maintaining knowr](docs/maintaining.md): update, back up, move, and remove it
- [Security and network access](docs/security.md)
- [Reach knowr from your other devices](docs/https.md): HTTPS on a home network
- [Troubleshooting](docs/troubleshooting.md)
- [Teams](docs/teams.md) (unstable)

**Look up**

- [Reference](docs/reference.md): every command, setting, file, and environment variable
- [Development](docs/development.md) and the [design spec](spec/README.md)

knowr is pre-release and [MIT licensed](LICENSE). Its image includes [mdbr-leaf-ir](https://huggingface.co/MongoDB/mdbr-leaf-ir), MongoDB's search model, under the [Apache 2.0 license](https://www.apache.org/licenses/LICENSE-2.0).
