"""The agents that knowr connect sets up, each by the word knowr has for it."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Agent:
    """An agent's title, the name it gives itself as an MCP client, the settings file that lists its MCP servers, the one
    that has its hooks, if it has them, and what else they need."""

    title: str
    calls_itself: str
    settings: str
    hooks: str | None = None
    then: str = ""


AGENTS = {
    "claude-code": Agent("Claude Code", "claude-code", "~/.claude.json", "~/.claude/settings.json"),
    "claude-desktop": Agent("Claude Desktop", "claude-ai", "~/Library/Application Support/Claude/claude_desktop_config.json"),
    "codex": Agent("Codex", "codex-mcp-client", "~/.codex/config.toml", "~/.codex/hooks.json", " Then run /hooks in Codex and trust them."),
    "agy": Agent("agy", "antigravity-client", "~/.gemini/config/mcp_config.json", "~/.gemini/config/hooks.json"),
    "copilot": Agent("Copilot", "copilot-cli", "~/.copilot/mcp-config.json", "~/.copilot/hooks/knowr.json"),
}
WITH_HOOKS = tuple(name for name, agent in AGENTS.items() if agent.hooks)
