# Scope and principles

**What knowr has:**
- one container with one or more spaces, each a git repo;
- users who sign in, and clients with a token and permissions of their own, over MCP (HTTP and stdio) and HTTP;
- `tell`, `ask`, and `distill`, with worksheets that the calling agent or a model backend fills in, by hand or unattended;
- search by words and by meaning, and a topic map of each space, with automatic keywords;
- defrags, which gather each subject's claims on one main page and its subpages;
- validation, approval rules, disputes that settle on their own, review, and undo;
- an optional [web UI](12-interfaces.md#web-ui);
- the vacuum, for Claude Code, Codex, agy, and other folders;
- deterministic maintenance checks;
- team spaces, users with roles, and sharing between spaces, all unstable.

**What it doesn't have:**
- exporters;
- parsers beyond Markdown and plain text;
- built-in TLS and encryption inside knowr;
- review by separate identities.

**Goals:** simple, pluggable, and useful immediately.
- One `docker run` gives an empty, working store ([02-deploy.md](02-deploy.md)).
- Anything pushed or vacuumed is searchable through `ask` at once, with no model to set up and no review.
- Turning sources into claims is a later, optional step.

**Principles:**
- **Secure by default.** There's no anonymous network access and no default password, and nothing secret is logged ([03-security.md](03-security.md)).
- **Non-destructive.** knowr writes only to its own data directory. It mounts sources read-only and copies them in. Removing knowr leaves every source as it was ([02-deploy.md](02-deploy.md)).
- **Pluggable at process boundaries.** Clients, the MCP adapter, and the web UI use the API, and a model backend is a URL or a program. There's no in-process plugin API.
- knowr never edits prose that people wrote. It only adds, replaces, or removes claims, and adds pages and sections.
- Claims change only through operations submitted to `distill`, the joins a defrag's answer names, a dispute being settled, files the vacuum no longer collects, an undo, and people's direct git edits.
- Code decides. The agent proposes operations; knowr validates them, applies them, and decides by approval rules what applies. A person can undo any change, and a space can make changes wait for review.
- Everything except the spaces' git repos and the files with users and clients can be rebuilt from git.

## Terms

| Term | Meaning |
|---|---|
| Instance | One knowr container and its data directory. |
| Space | One git repo of pages and raw sources, with its own config and approval rules. Spaces are the unit of access control. Each is of the kind `device`, `user`, or `shared` ([04-store.md](04-store.md#whose-a-space-is)). An instance serves one or more spaces and starts with one, `me`. |
| Device | A laptop, server, or anything else that a user's agents and vacuums run on. It decides which spaces they get ([03-security.md](03-security.md#devices)). |
| Page | Any Markdown file in a space outside `raw/` and `.knowr/`. |
| Kind | What a page is for: `policy`, `procedure`, `status`, or `reference`. It's the folder the page is in under `pages/`. |
| Subject | What a page is about, such as a project, a device, or a person: one main page and its subpages, if it has any. |
| Claim | One list item in a page that carries a knowr footnote; the footnote cites its sources. |
| Uncited text | Everything else in a page. Indexed and searchable, never changed by knowr. |
| Raw source | Something pushed through `tell` or the vacuum, stored unchanged under `raw/` with an envelope. |
| Change | A git branch holding one or more sources and the changes made from them. |
| Dispute | Claims that contradict each other, both kept until one side wins. |
| Defrag | A run that gathers, merges, and organizes claims, so each subject has one place. |
| Worksheet | What `distill` returns for a queued change: its sources with line numbers, related pages and claims, and an ID to submit operations against. |
| Operation | A structured change to pages, such as `add_claim` or `replace_claim`. |
| Strength | How much a claim is trusted: `reviewed`, `agent`, or `imported`, highest first. |
| Token | A secret that lets a network client read or write named spaces. |
