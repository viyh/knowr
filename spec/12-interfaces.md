# Interfaces

## Local socket

`/run/knowr/knowr.sock` carries every request, administration included. The CLI, stdio MCP (`knowr mcp`), and the vacuum use it. It needs no token, because access to it is local administration ([03-security.md](03-security.md)). The socket has mode 0600, in a folder with mode 0700. knowr replaces a stale socket when it starts, but refuses to start if another knowr is still serving on it.

Only the socket serves administration, under `/v0/admin/`: listing spaces (`GET spaces`), rebuilding a space's index (`POST s/{space}/rebuild`), and tokens (`GET tokens`, `POST tokens`, `DELETE tokens/{name}`). The port has none of these routes.

## HTTP

Port 8765 in the container, published only on request and only on loopback ([02-deploy.md](02-deploy.md)). Every request needs a token, except `/v0/health`. The socket serves the same routes.

- `POST /v0/s/{space}/ask`: `query`, `page`, `map`, and `budget`, each optional; returns `{"text": ...}` ([10-ask.md](10-ask.md)).
- `POST /v0/s/{space}/tell`: `input`, and optionally `note`, `media_type`, `channel`, and `client`; returns a receipt ([07-tell-digest.md](07-tell-digest.md)). On the socket, `channel` is `cli` (the default), `mcp`, or `vacuum`. On the port, it's `http` (the default) or `vacuum`, `client` defaults to the `User-Agent`, and the envelope records the token's name.
- `POST /v0/s/{space}/batch`: for the vacuum. `inputs`, a list of up to 500 objects with `input` and optionally `media_type`, `note`, and `origin`, and optionally `client`. The channel is `vacuum`. Each input is checked on its own: a refused one is reported with its reason and problems, and the rest are stored, in proposals split at `worksheet_budget`. The service fills in each origin's `previous`. Returns the proposals and one result per input (`stored` or `duplicate` with a receipt, or `rejected`).
- `GET /v0/s/{space}/origins/{tool}`: the latest input from each origin path a tool has sent (path, SHA-256, input, status, and time received), so the vacuum can skip unchanged files and report deleted ones.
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
- `knowr token create|list|revoke|generate`: all but `generate` go through the service.
- `knowr space list` (`create` in M5)
- `knowr lint [--space S] [--worksheet]`
- `knowr index --rebuild [--space S]`: every space, unless one is named.
- `knowr schema NAME`
- `knowr sql`: opens the index read-only. Deferred past M1 (decided 2026-12-12): DuckDB lets only one process open the index, so it will run through the service.

## Runtime

- Python, managed with uv (a lockfile with hashes). uv's `pyproject.toml` and `uv.lock` are the only TOML files in knowr.
- YAML is parsed with PyYAML.
- The HTTP API is served with Starlette and Uvicorn, on both the socket and the port.
- Only the MCP adapter depends on the `mcp` SDK.
- git is used through its command line.
- DuckDB's full-text extension is installed when the image is built, so nothing downloads at run time.
- Secret scanning uses Kingfisher's Python SDK ([06-inputs.md](06-inputs.md)). Its wheels need glibc, so the image is based on Debian slim.
