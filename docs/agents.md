# Connecting agents

knowr speaks MCP over stdio and over HTTP, and gives every agent the same `ask`, `tell`, and `digest` tools. `knowr connect` prints what to run or paste for each agent; it never changes an agent's config itself.

```bash
docker exec knowr knowr connect claude-code
```

It knows `claude-code`, `claude-desktop`, `codex`, and `agy`. `--container` and `--port` match a container or port other than `knowr` and `8765`.

## Over stdio

An agent on this machine that can run `docker` starts `docker exec -i knowr knowr mcp` and needs no token. This is the simplest way, and the one `knowr connect` prints by default:

```bash
claude mcp add --scope user knowr -- docker exec -i knowr knowr mcp
```

To also add the notes that match each prompt in Claude Code, see [Claude Code hooks](claude-code-hooks.md).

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

Over HTTP an agent can do what its token allows: `read` tokens can `ask`, and `write` tokens can also `tell` and `digest`. knowr records the token's name with each input. Revoke one with `knowr token revoke NAME`.

**Ollama:** see [Chatting with a local model](chat.md).
