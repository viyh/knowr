# Connecting agents

knowr speaks MCP over stdio, so any agent that can start an MCP server can use it. Each one runs the same command, `docker exec -i knowr knowr mcp`, and gets knowr's `ask`, `tell`, and `digest` tools.

**Claude Code**, in every project:

```bash
claude mcp add --scope user knowr -- docker exec -i knowr knowr mcp
```

To also add the notes that match each prompt, see [Claude Code hooks](claude-code-hooks.md).

**agy**, in every project:

```bash
agy mcp add knowr -- docker exec -i knowr knowr mcp
```

In print mode (`agy -p`), agy denies tool calls it can't ask you about. To let it use knowr there, add these rules under `permissions.allow` in agy's `settings.json`, or pass them with `--settings` for one run:

```json
{"permissions": {"allow": ["mcp(knowr/ask)", "mcp(knowr/tell)"]}}
```

**Ollama:** see [Chatting with a local model](chat.md).

**Other agents:** add an MCP server that runs `docker exec -i knowr knowr mcp`. An agent on another machine, or one that can't run `docker`, uses the HTTP port with a token instead (see [Network access and tokens](security.md#network-access-and-tokens)).
