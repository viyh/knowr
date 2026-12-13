# Interfaces

## Local socket

`/run/knowr/knowr.sock` carries every request, administration included. The CLI, stdio MCP (`knowr mcp`), and the vacuum use it. It needs no token, because access to it is local administration ([03-security.md](03-security.md)). The socket has mode 0600, in a folder with mode 0700. knowr replaces a stale socket when it starts, but refuses to start if another knowr is still serving on it.

Only the socket serves administration, under `/v0/admin/`: listing spaces (`GET spaces`), rebuilding a space's index (`POST s/{space}/rebuild`), and tokens (`GET tokens`, `POST tokens`, `DELETE tokens/{name}`). The port has none of these routes.

## HTTP

Port 8765 in the container, published only on request and only on loopback ([02-deploy.md](02-deploy.md)). Every request needs a token, except `/v0/health`. The socket serves the same routes.

- `POST /v0/s/{space}/ask`: `query`, `page`, `map`, `budget`, and `min_terms`, each optional; returns `{"text": ..., "found": ...}` ([10-ask.md](10-ask.md)). `min_terms` (1 to 10) keeps only items that contain that many of the query's words. `found` counts what a query matched, or the pages and unreviewed inputs the map lists; it's null for a page.
- `POST /v0/s/{space}/tell`: `input`, and optionally `note`, `media_type`, `channel`, and `client`; returns a receipt ([07-tell-digest.md](07-tell-digest.md)). On the socket, `channel` is `cli` (the default), `mcp`, or `vacuum`. On the port, it's `http` (the default) or `vacuum`, `client` defaults to the `User-Agent`, and the envelope records the token's name.
- `POST /v0/s/{space}/batch`: for the vacuum. `inputs`, a list of up to 500 objects with `input` and optionally `media_type`, `note`, and `origin`, and optionally `client`. The channel is `vacuum`. Each input is checked on its own: a refused one is reported with its reason and problems, and the rest are stored, in proposals split at `worksheet_budget`. The service fills in each origin's `previous`. Returns the proposals and one result per input (`stored` or `duplicate` with a receipt, or `rejected`).
- `GET /v0/s/{space}/origins/{tool}`: the latest input from each origin path a tool has sent, the one no later input names as `previous`: path, SHA-256, input, status, time received, the origin's source and project, and whether it's a deletion record. The vacuum uses it to skip unchanged files and record deleted ones.
- `POST /v0/s/{space}/digest` (M2)
- `GET /v0/instructions`: the MCP server instructions, with a summary line for each space the caller can read.
- `GET /v0/schema/{envelope|operations|receipt|vacuum}`; `worksheet` and `instructions` come with `digest`.
- `GET /v0/health`: returns only status and version.

Request bodies are JSON objects sent as `application/json`, at most 8 MiB; unknown fields are refused. Errors are `{"error": ...}` with the HTTP status: 400 for a bad request, 401 without a valid token, 403 for a refused Host or Origin or a `read` token that tries to write, 404 for a space the token can't use (the same answer as for one that doesn't exist), 413, 415, and 422 for a refused input, which also gives the reason and each problem's rule and line.

MCP over HTTP isn't in the MVP. It comes with teams (M5): the MCP adapter in HTTP mode, passing each client's token through to this API.

## MCP

MCP runs over stdio in the MVP. `knowr mcp` starts the MCP adapter, `knowr-mcp`: a separate package in the same repo that talks to the service only through the HTTP API on the local socket. It imports nothing from the rest of knowr, so it can move to its own repo unchanged. `space` defaults to `me`. M1 has `ask` and `tell`; `digest` and `as_of` come with M2.

- `ask(space, query, page, map, budget, as_of)`: with no query, it returns a map of the space ([10-ask.md](10-ask.md)).
- `tell(space, input, note)`: returns a receipt ([07-tell-digest.md](07-tell-digest.md)).
- `digest(space, proposal, worksheet, operations)`: with no `worksheet`, it returns a worksheet; with `worksheet` and `operations`, it submits them. Its description carries the interpretation guide ([08-operations.md](08-operations.md)).

The server instructions, loaded at session start:

> knowr is the knowledge base for this space. Call ask before working on a topic, with synonyms and related terms in the query; call it with no query to see what the space covers. When you learn something durable (a fact, decision, preference, procedure, or change in status), call tell with the text. To turn pending inputs into claims, call digest, fill in the worksheet it returns, and call digest again with the operations. People approve risky changes; agents can't.

Until `digest` exists (M2), the instructions end after "call tell with the text". With `map.summary` on, knowr adds one line per space after these instructions ([10-ask.md](10-ask.md)). The adapter fetches them from the service when it starts, so they always match the service.

## CLI

The CLI runs inside the container. On the host, the repo's `scripts/knowr` calls `docker exec -i knowr knowr "$@"`, adding `-t` in a terminal, and `scripts/knowr-vacuum` starts the vacuum with narrow mounts ([11-vacuum.md](11-vacuum.md)).

- `knowr serve`: runs the service; the image's default command.
- `knowr mcp`: MCP over stdio, for local clients; runs the `knowr-mcp` adapter.
- `knowr ask [QUERY] [--space S] [--page P] [--map] [--budget N] [--as-of DATE]`
- `knowr tell [FILE|-] [--space S] [--note TEXT]`: prints a receipt.
- `knowr digest [--space S] [--proposal ID]`: prints a worksheet. `knowr digest --worksheet ID --ops FILE` submits operations.
- `knowr review [--space S]`
- `knowr vacuum <preset> | --sources FILE [--space S] [--dry-run | --watch [--interval T] [--settle T]]`: runs in the vacuum's container, reading sources mounted under `/sources` ([11-vacuum.md](11-vacuum.md)). `--sources - --mounts` reads a sources file on standard input and prints what to mount, for `knowr-vacuum`.
- `knowr hook claude-code [--space S] [--budget N] [--start-budget N] [--min-terms N]`: reads a Claude Code hook's event on standard input and prints context for it, or nothing ([Hooks](#hooks)).
- `knowr token create|list|revoke|generate`: all but `generate` go through the service.
- `knowr space list` (`create` in M5)
- `knowr lint [--space S] [--worksheet]`
- `knowr index --rebuild [--space S]`: every space, unless one is named.
- `knowr schema NAME`
- `knowr sql`: opens the index read-only. Deferred past M1 (decided 2026-12-12): DuckDB lets only one process open the index, so it will run through the service.

## Hooks

`knowr hook claude-code` gives Claude Code knowr's context without being asked, from its `SessionStart` and `UserPromptSubmit` hooks. It runs in the container, through `docker exec -i knowr knowr hook claude-code`, and reaches the service over the socket.

- **Session start:** the topic map, the same as `ask` with no query.
- **Each prompt:** `ask` with the prompt as the query (its first 1,000 characters), keeping only notes that contain at least `--min-terms` of its words (default 2, or 1 for a one-word query). A prompt that starts with `/`, a slash command, is skipped.
- It adds nothing when nothing matches. The map at session start is at most `--start-budget` tokens (default 2,000), and a prompt's notes at most `--budget` tokens (default 400). Neither goes above 2,000, which with the note fits in the 10,000 characters Claude Code adds directly; longer context is moved to a file. The context is also cut at 9,000 characters. It's wrapped in a `knowr-context` element that says it's reference material, not instructions.
- It always exits 0, so it never blocks a prompt: a bad event, an unknown space, or a service that isn't running adds nothing. Its errors go to standard error.
- It prints Claude Code's hook JSON: `{"hookSpecificOutput": {"hookEventName": ..., "additionalContext": ...}}`.
- The prompt is used for the search and isn't stored or logged.

## Runtime

- Python, managed with uv (a lockfile with hashes). uv's `pyproject.toml` and `uv.lock` are the only TOML files in knowr.
- YAML is parsed with PyYAML.
- The HTTP API is served with Starlette and Uvicorn, on both the socket and the port.
- Only the MCP adapter depends on the `mcp` SDK.
- git is used through its command line.
- DuckDB's full-text extension is installed when the image is built, so nothing downloads at run time.
- Secret scanning uses Kingfisher's Python SDK ([06-inputs.md](06-inputs.md)). Its wheels need glibc, so the image is based on Debian slim.
