# Open questions

## To decide

1. **Claim IDs (decided 2026-12-13):** 6 Crockford base32 characters (about a billion values), random, with a uniqueness check when knowr applies operations ([05-claims.md](05-claims.md)).
2. **Sections (decided 2026-12-13):** addressed by heading text, which keeps pages plain Markdown; a heading renamed through knowr updates what refers to it.
3. **Retention** of rejected proposal branches.
4. **Entity registry:** in the MVP, or later. This draft leaves it out; claims link to entities only through page text.
5. **Review UI:** terminal only, or also a local web page later.
6. **Default port:** 8765 is a placeholder.
7. **Model wrappers in M4 (decided 2026-12-13):** a small host-side runner. Backends are whatever CLIs and logins the host already has, named in `models.yaml` as commands; the image carries none, so adding one never needs an image change.
8. **Team review in M5:** branch protection on a git host with separate identities, or tokens with a review scope.
9. **Embeddings (after the MVP):** a local embedding model and DuckDB's vector index, as a plugin, for matching by meaning and grouping topics automatically. The index is rebuildable, so nothing in the MVP blocks adding them.
10. **Redaction at rest:** a line skipped as `secret` is redacted on the proposal branch, but the original stays in the space's git objects and the pending ref's reflog until git expires them (90 days by default), and in the index until it's rebuilt. Before a digest, `ask` also shows it as an unreviewed input. Options: purge under the write lock after redacting (expire that ref's reflog, prune unreachable objects, and reindex the input), or accept it, since it never leaves `/data`.

## To confirm in M1

- Bind-mount behavior under Docker Desktop, not only Colima, before the docs promise both.

The M1 spikes (2026-12-12) confirmed the rest: the socket through `--volumes-from knowr:ro`, rename behavior under Colima, and Kingfisher's SDK. Details are in NOTES.md, "M1 spike results".

## To confirm later

- With MCP over HTTP (M5): the output format Claude Code's `headersHelper` expects, and that it runs for user-scoped servers.

## Decided (2026-12-12)

- **Pending inputs in `ask`:** on by default; it's what makes pushes useful immediately.
- **Store location:** a deployment choice. The docs show a bind-mounted folder, so the spaces stay readable after the container is gone.
- **Encryption at rest:** left to the storage layer ([03-security.md](03-security.md)).
- **Capturing memory writes:** the vacuum's `--watch` mode. Agent hooks may come later ([11-vacuum.md](11-vacuum.md)).
- **Secret scanner:** Kingfisher's Python SDK, in process and offline; gitleaks is dropped ([06-inputs.md](06-inputs.md)).
- **Topic map:** `ask` with no query, or with `map`, returns pages and sections with automatic keywords. It's on by default, and each space can turn it off ([10-ask.md](10-ask.md)).
- **MCP adapter:** a separate package in this repo (`knowr-mcp`) that uses only the HTTP API, so it can move to its own repo unchanged. Stdio only in the MVP ([12-interfaces.md](12-interfaces.md)).
- **Narrow vacuum mounts:** `knowr-vacuum` mounts only what a preset may read ([11-vacuum.md](11-vacuum.md)).
