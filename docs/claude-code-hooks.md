# Claude Code hooks

Claude Code calls `ask` when it decides to. Its hooks make that automatic: each session starts with knowr's topic map, and each prompt gets the notes that match it. A note matches when it contains at least two of your prompt's words (`--min-terms`), as written: there are no synonyms, so a question in other words may need `ask`, which Claude calls through MCP. Nothing is added when nothing matches, and if knowr isn't running, your prompt goes through as usual. Try it for one session, with knowr's tools as well, from any folder, without changing your settings:

```bash
claude --settings ~/knowr-repo/scripts/claude-code-hooks.json --mcp-config ~/knowr-repo/scripts/claude-code-mcp.json
```

Replace `~/knowr-repo` with where this repo is. To keep the hooks, copy the `hooks` block from that file into `~/.claude/settings.json`; `claude mcp add` in [Usage](../README.md#usage) keeps the tools.
