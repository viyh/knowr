# Scope and principles

**In the MVP:**
- one knowr container with one space;
- local access with no secrets, MCP over stdio, and token-authenticated HTTP;
- `ask`, `tell`, and `digest`, with worksheets that the calling agent fills in;
- an optional topic map of each space, with automatic keywords;
- validation, policy, and review;
- the vacuum, starting with Claude Code memories;
- deterministic maintenance checks.

**Not in the MVP:**
- model backends (M4);
- team spaces, members, sharing between spaces, and team review (M5; see [plans/m5b.md](../plans/m5b.md));
- embeddings and exporters;
- parsers beyond Markdown and plain text;
- built-in TLS and encryption inside knowr.

**Goals:** simple, pluggable, and useful immediately.
- One `docker run` gives an empty, working store ([02-deploy.md](02-deploy.md)).
- Anything pushed or vacuumed is searchable through `ask` at once, with no model and no review.
- Turning inputs into claims is a later, optional step.

**Principles:**
- **Secure by default.** There's no anonymous network access and no default password, and nothing secret is logged ([03-security.md](03-security.md)).
- **Non-destructive.** knowr writes only to its own data directory. It mounts sources read-only and copies them in. Removing knowr leaves every source as it was ([02-deploy.md](02-deploy.md)).
- **Pluggable at process boundaries.** Clients use the API, and scanners and exporters are executables. There's no in-process plugin API.
- knowr never edits prose that people wrote. It only adds, replaces, or removes claims, and adds pages and sections.
- Two ways to change pages: operations submitted through `digest`, and direct git edits by people. Nothing else writes to pages.
- Code decides. The agent proposes operations, knowr validates and applies them, and people approve anything risky.
- Everything except the spaces' git repos and the token file can be rebuilt from git.

## Terms

| Term | Meaning |
|---|---|
| Instance | One knowr container and its data directory. |
| Space | One git repo of pages and raw inputs, with its own config and policy. Spaces are the unit of access control. An instance serves one or more spaces; the MVP has one, `me`. |
| Page | Any Markdown file in a space outside `raw/` and `.knowr/`. |
| Kind | A page's type: `knowledge`, `status`, `process`, or `policy`. |
| Claim | One list item in a page that carries a knowr footnote; the footnote cites its sources. |
| Uncited text | Everything else in a page. Indexed and searchable, never changed by knowr. |
| Raw input | Something pushed through `tell` or the vacuum, stored unchanged under `raw/` with an envelope. |
| Proposal | A git branch holding one or more inputs and the changes made from them. |
| Worksheet | What `digest` returns for a pending proposal: its inputs with line numbers, related pages and claims, and an ID to submit operations against. |
| Operation | A structured change to pages, such as `add_claim` or `supersede_claim`. |
| Strength | How much a claim is trusted: `reviewed`, `agent`, or `imported`, highest first. |
| Token | A secret that lets a network client read or write named spaces. |
