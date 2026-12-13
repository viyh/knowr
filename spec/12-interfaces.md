# Interfaces

## Local socket

`/run/knowr/knowr.sock` carries every request, administration included. The CLI, stdio MCP (`knowr mcp`), and the vacuum use it. It needs no token, because access to it is local administration ([03-security.md](03-security.md)).

## HTTP

Port 8765 in the container, published only on request and only on loopback ([02-deploy.md](02-deploy.md)). Every request needs a token, except `/v0/health`.

- `POST /v0/s/{space}/ask`
- `POST /v0/s/{space}/tell`
- `POST /v0/s/{space}/digest`
- `GET /v0/schema/{operations|worksheet|envelope|receipt|instructions}`
- `GET /v0/health`: returns only status and version.

MCP over HTTP isn't in the MVP. It comes with teams (M5): the MCP adapter in HTTP mode, passing each client's token through to this API.

## MCP

MCP runs over stdio in the MVP. `knowr mcp` starts the MCP adapter, `knowr-mcp`: a separate package in the same repo that talks to the service only through the HTTP API on the local socket. It imports nothing from the rest of knowr, so it can move to its own repo unchanged. `space` defaults to `me`.

- `ask(space, query, page, map, budget, as_of)`: with no query, it returns a map of the space ([10-ask.md](10-ask.md)).
- `tell(space, input, note)`: returns a receipt ([07-tell-digest.md](07-tell-digest.md)).
- `digest(space, proposal, worksheet, operations)`: with no `worksheet`, it returns a worksheet; with `worksheet` and `operations`, it submits them. Its description carries the interpretation guide ([08-operations.md](08-operations.md)).

The server instructions, loaded at session start:

> knowr is the knowledge base for this space. Call ask before working on a topic, with synonyms and related terms in the query; call it with no query to see what the space covers. When you learn something durable (a fact, decision, preference, procedure, or change in status), call tell with the text. To turn pending inputs into claims, call digest, fill in the worksheet it returns, and call digest again with the operations. People approve risky changes; agents can't.

With `map.summary` on, knowr adds one line per space after these instructions ([10-ask.md](10-ask.md)).

## CLI

The CLI runs inside the container. On the host, the repo's `scripts/knowr` calls `docker exec -i knowr knowr "$@"`, adding `-t` in a terminal, and `scripts/knowr-vacuum` starts the vacuum with narrow mounts ([11-vacuum.md](11-vacuum.md)).

- `knowr serve`: runs the service; the image's default command.
- `knowr mcp`: MCP over stdio, for local clients; runs the `knowr-mcp` adapter.
- `knowr ask [QUERY] [--space S] [--page P] [--map] [--budget N] [--as-of DATE]`
- `knowr tell [FILE|-] [--space S] [--note TEXT]`: prints a receipt.
- `knowr digest [--space S] [--proposal ID]`: prints a worksheet. `knowr digest --worksheet ID --ops FILE` submits operations.
- `knowr review [--space S]`
- `knowr vacuum <preset> | --sources FILE [--dry-run | --watch]`
- `knowr token create|list|revoke|generate`
- `knowr space list` (`create` in M5)
- `knowr lint [--space S] [--worksheet]`
- `knowr index --rebuild`
- `knowr schema NAME`
- `knowr sql`: opens the index read-only.

## Runtime

- Python, managed with uv (a lockfile with hashes). uv's `pyproject.toml` and `uv.lock` are the only TOML files in knowr.
- YAML is parsed with PyYAML.
- The HTTP API is served with Starlette and Uvicorn, on both the socket and the port.
- Only the MCP adapter depends on the `mcp` SDK.
- git is used through its command line.
- DuckDB's full-text extension is installed when the image is built, so nothing downloads at run time.
- Secret scanning uses Kingfisher's Python SDK ([06-inputs.md](06-inputs.md)). Its wheels need glibc, so the image is based on Debian slim.
