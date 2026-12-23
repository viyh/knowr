# Connecting agents

knowr speaks MCP over stdio and over HTTP, and gives every agent the same `ask`, `tell`, and `process` tools. `knowr connect` prints what to run or paste for each agent, and the web UI's Health page shows the same under Connections; neither changes an agent's config itself.

```bash
docker exec knowr knowr connect claude-code
```

It knows `claude-code`, `claude-desktop`, `codex`, and `agy`. `--container` and `--port` match a container or port other than `knowr` and `8765`.

## Over stdio

An agent on this machine that can run `docker` starts `docker exec -i knowr knowr mcp` and needs no token. This is the simplest way, and the one `knowr connect` prints by default:

```bash
claude mcp add --scope user knowr -- docker exec -i knowr knowr mcp
```

To also start each session with your standing rules and add the notes that match each prompt, see [Hooks](hooks.md).

In print mode (`agy -p`), agy denies tool calls it can't ask you about. To let it use knowr there, add these rules under `permissions.allow` in agy's `settings.json`, or pass them with `--settings` for one run:

```json
{"permissions": {"allow": ["mcp(knowr/ask)", "mcp(knowr/tell)"]}}
```

## Over HTTP

An agent that can't run `docker` connects to `http://127.0.0.1:8765/mcp` with a token. Publish the port on loopback first (see [Network access and tokens](security.md#network-access-and-tokens)). `knowr connect CLIENT --http` prints three steps: make a `write` token named after the agent, keep it in the macOS Keychain, and add knowr so the agent reads the token from the Keychain when it runs:

```bash
docker exec knowr knowr connect claude-code --http
```

- **Claude Code** runs a `headersHelper` command at each connection, which prints the token from the Keychain as an `Authorization` header. Nothing is cached in its config.
- **Codex** reads the token from `KNOWR_TOKEN`, which the printed command sets from the Keychain when you start it.

Over HTTP an agent can do what its token allows: `read` tokens can `ask`, and `write` tokens can also `tell` and `process`. knowr records the token's name with each source. Revoke one with `knowr token revoke NAME`, or on the web UI's Health page, which shows the agents that are connected.

## While knowr is down

`tell` doesn't queue: an agent's MCP connection runs through the knowr container, so when knowr is down there's nothing to hold the text. The fallback is the agent's own memory files, which the [vacuum](vacuum.md) reads and sends once knowr is back:

- **knowr's instructions and `tell`'s error** say to keep the text in the agent's own memory files when `tell` fails because knowr is down.
- **An agent that starts while knowr is down** gets no knowr tools and no instructions. For Claude Code, `knowr connect claude-code` prints a line to add to `~/.claude/CLAUDE.md` that covers this case.

A memory file that's deleted before the vacuum sends it, or rewritten without the fact before it's processed, takes the fact with it.

**Ollama:** see [Chatting with a local model](chat.md).
