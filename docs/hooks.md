# Hooks

An agent calls `ask` when it decides to. Hooks make that automatic in Claude Code, Codex, and agy: each session starts with your standing rules (the claims on your `policy` pages) and knowr's topic map, and each prompt gets the notes that match it.

- **What matches:** a note that has at least two of your prompt's words (`--min-terms`), in its text, its headings, or its page's title or `keywords`, or a claim close to your prompt in meaning. Notes need a closer match than `ask` does, so a loosely worded prompt may still need `ask`, which the agent calls through MCP.
- **Your project comes first:** notes about the project you're in rank higher. knowr finds them by the session's folder: pages named for it, and facts collected from it. If your prompt names another project, nothing is moved up.
- **It stays out of the way:** nothing is added when nothing matches, and if knowr isn't running, your prompt goes through as usual.

## Set them up

`knowr connect` prints what to add for your agent, and so does Connect an agent in the web UI:

```bash
docker exec knowr knowr connect codex
```

| Agent | Where the hooks go | Also in |
|---|---|---|
| Claude Code | `~/.claude/settings.json` | [claude-code-hooks.json](../scripts/claude-code-hooks.json) |
| Codex | `~/.codex/hooks.json`; then run `/hooks` in Codex and trust them | [codex-hooks.json](../scripts/codex-hooks.json) |
| agy | `~/.gemini/config/hooks.json` | [agy-hooks.json](../scripts/agy-hooks.json) |

Codex skips a new or changed hook, without a message, until you trust it.

## Try them in Claude Code first

This runs one session with the hooks and knowr's tools, from any folder, without changing your settings:

```bash
claude --settings ~/knowr-repo/scripts/claude-code-hooks.json --mcp-config ~/knowr-repo/scripts/claude-code-mcp.json
```

Replace `~/knowr-repo` with where this repo is.
