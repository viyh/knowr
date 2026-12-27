# Connecting agents

knowr gives every agent the same three tools, over [MCP](https://modelcontextprotocol.io/): `ask`, `tell`, and `distill`. To connect one:

```bash
knowr connect claude-code --apply
```

This shows what it would change in the agent's settings, asks, and then changes it: it adds knowr's tools, with the agent's own command, and knowr's [hooks](#hooks). It works with `claude-code`, `codex`, `agy`, and `copilot`, which is GitHub Copilot CLI. Everything else in the settings stays as it is, and so does anything of knowr's that's there already.

To do it by hand, or for another agent, leave out `--apply`. It prints what to run or paste, and changes nothing. **Connect an agent**, on the web UI's Health page, shows the same.

| Agent | Connects | Tools | Hooks |
|---|---|---|---|
| Claude Code | `knowr connect claude-code --apply` | Yes | Yes |
| Codex | `knowr connect codex --apply` | Yes | Yes |
| agy | `knowr connect agy --apply` | Yes | Yes |
| Copilot CLI | `knowr connect copilot --apply` | Yes | Yes |
| Claude Desktop | `knowr connect claude-desktop` | Yes | No |
| Ollama | [`knowr-chat`](#chat-with-a-local-model) | Yes | Built in |
| Any other MCP client | `docker exec -i knowr knowr mcp`, over stdio | Yes | No |

Agents on this computer connect through `docker exec` and need no token. One that can't run `docker` connects [over HTTP](#over-http).

## Hooks

An agent calls `ask` when it decides to. Hooks make that automatic in Claude Code, Codex, agy, and Copilot CLI: each session starts with your standing rules (the project's own, what your instruction files say, and the other claims on your `policy` pages, with the ones the agent loads itself last) and a map of what knowr covers, and each prompt gets the notes that match it.

`knowr connect AGENT --apply` adds them, and without `--apply` prints what to add:

| Agent | Where the hooks go | Also in |
|---|---|---|
| Claude Code | `~/.claude/settings.json` | [claude-code-hooks.json](../scripts/claude-code-hooks.json) |
| Codex | `~/.codex/hooks.json`; then run `/hooks` in Codex and trust them | [codex-hooks.json](../scripts/codex-hooks.json) |
| agy | `~/.gemini/config/hooks.json` | [agy-hooks.json](../scripts/agy-hooks.json) |
| Copilot CLI | `~/.copilot/hooks/knowr.json` | [copilot-hooks.json](../scripts/copilot-hooks.json) |

Codex skips a new or changed hook, without a message, until you trust it.

- **What matches:** a note that has at least two of your prompt's words (`--min-terms`), in its text, its headings, or its page's title or `keywords`, or a claim close to your prompt in meaning. Everyday words don't count, so "thanks, looks good" adds nothing. When only one word is left, as in "what about the kiln?", it must be what a page is about. Notes need a closer match than `ask` does, so a loosely worded prompt may still need `ask`, which the agent calls through MCP.
- **Your project comes first:** notes about the project you're in rank higher. knowr finds them by the session's folder: pages named for it, and facts collected from it. If your prompt names another project, nothing is moved up.
- **It stays out of the way:** nothing is added when nothing matches, and if knowr isn't running, your prompt goes through as usual.
- **See what they add:** the web UI's Home shows how many sessions and prompts got something in the last 7 days, and how many of the agents' own searches found nothing close. They come from the [access log](maintaining.md#see-what-was-used), which never has what was asked.

**To try them first,** this runs one Claude Code session with the hooks and knowr's tools, from any folder, without changing your settings:

```bash
git clone https://github.com/viyh/knowr.git ~/knowr-repo
claude --settings ~/knowr-repo/scripts/claude-code-hooks.json --mcp-config ~/knowr-repo/scripts/claude-code-mcp.json
```

## agy in print mode

In print mode (`agy -p`), agy denies tool calls it can't ask you about. To let it use knowr there, add these rules under `permissions.allow` in agy's `settings.json`, or pass them with `--settings` for one run:

```json
{"permissions": {"allow": ["mcp(knowr/ask)", "mcp(knowr/tell)"]}}
```

## Chat with a local model

`scripts/knowr-chat` chats with an Ollama model that uses knowr. The chat starts with your standing rules and knowr's topic map, and each message gets the notes that match it, as [hooks](#hooks) do. The model can also call `knowr_ask` to search further, and `knowr_tell` to save what you ask it to keep. Notes come with each message because not every model calls a tool when it should.

It's in knowr's repository, and runs on your computer with [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/viyh/knowr.git ~/knowr-repo
cd ~/knowr-repo
./scripts/knowr-chat muse-glimmer-1.5:30b
./scripts/knowr-chat muse-glimmer-1.5:30b "How do I add a Python package?"
```

With no question, it starts a chat: `/clear` starts over, and `/bye` exits. What it asks and tells knowr is shown as it happens, and what it tells knowr carries the note `knowr-chat with MODEL`.

- `--space` picks the space (default: `me`).
- `KNOWR_CONTAINER` names knowr's container (default: `knowr`).
- `OLLAMA_HOST` is where Ollama answers, as Ollama reads it (default: `127.0.0.1:11434`).

## Over HTTP

An agent that can't run `docker` connects to `http://127.0.0.1:8765/mcp` with a token. [Publish the port](security.md#network-access-and-tokens) on loopback first. Then this prints the steps for Claude Code or Codex on macOS, which keep the token in the Keychain:

```bash
knowr connect claude-code --http
```

- **Claude Code** runs a `headersHelper` command at each connection, which prints the token from the Keychain as an `Authorization` header. Nothing is cached in its config.
- **Codex** reads the token from `KNOWR_TOKEN`, which the printed command sets from the Keychain when you start it.
- **On Linux, or with another client,** make a token with `knowr token create NAME --scope write`, keep it in your secret store, and send it as `Authorization: Bearer TOKEN`.

`read` tokens can `ask`, and `write` tokens can also `tell` and `distill`. knowr records the token's name with each source. Revoke one on the Health page, or with `knowr token revoke NAME`.

## While knowr is down

`tell` doesn't queue: an agent's MCP connection runs through the knowr container, so when knowr is down there's nothing to hold the text. The fallback is the agent's own memory files, which the [vacuum](vacuum.md) reads and sends once knowr is back:

- **knowr's instructions and `tell`'s error** say to keep the text in the agent's own memory files when `tell` fails because knowr is down.
- **An agent that starts while knowr is down** gets no knowr tools and no instructions. For Claude Code, `knowr connect claude-code` prints a line to add to `~/.claude/CLAUDE.md` that covers this case.

A memory file that's deleted before the vacuum sends it, or rewritten without the fact before it's distilled, takes the fact with it.
