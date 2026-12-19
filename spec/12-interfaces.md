# Interfaces

## Local socket

`/run/knowr/knowr.sock` carries every request, administration included. The CLI, stdio MCP (`knowr mcp`), and the vacuum use it. It needs no token, because access to it is local administration ([03-security.md](03-security.md)). The socket has mode 0600, in a folder with mode 0700. knowr replaces a stale socket when it starts, but refuses to start if another knowr is still serving on it.

Only the socket serves administration, under `/v0/admin/`: listing and creating spaces (`GET spaces`, `POST spaces` with `name`, and optionally `description` and `team`), the service's time zone, for its watchers (`GET timezone`), rebuilding a space's index (`POST s/{space}/rebuild`), lint findings (`GET s/{space}/lint`) and proposals for them (`POST s/{space}/lint/worksheets`), tokens (`GET tokens`, `POST tokens`, `DELETE tokens/{name}`, and `DELETE members/{member}` for every token of a member), members' priorities (`GET members`, `POST members/{member}` with `priority`, or null to remove), and review: open proposals by when their input arrived (`GET s/{space}/proposals`), one proposal's inputs, digest message, and page diff (`GET s/{space}/proposals/{id}`), and `POST s/{space}/proposals/{id}/accept`, `reject`, or `redo`, with `by` (the reviewer), `reason` (for reject), and `head` (the commit the reviewer saw; a proposal that has changed since is refused). `redo` drops a held proposal's page commit, so it's pending again. The port has none of these routes.

## HTTP

Port 8765 in the container, published only on request and only on loopback ([02-deploy.md](02-deploy.md)). Every request needs a token, except `/v0/health`. The socket serves the same routes.

In a path, `_` names the caller's default space: over the socket, `me`; for a token, its only space, or `me` if it can read it; otherwise the request gets 400 and must name one.

- `POST /v0/s/{space}/ask`: `query`, `page`, `map`, `budget`, and `min_terms`, each optional; returns `{"text": ..., "found": ...}` ([10-ask.md](10-ask.md)). `min_terms` (1 to 10) keeps only items that contain that many of the query's words. `found` counts what a query matched, or the pages and unreviewed inputs the map lists; it's null for a page.
- `POST /v0/s/{space}/tell`: `input`, and optionally `note`, `media_type`, `channel`, `client`, and `confirm_personal_data`; returns a receipt ([07-tell-digest.md](07-tell-digest.md)). On the socket, `channel` is `cli` (the default), `mcp`, `vacuum`, or `share`. On the port, it's `http` (the default), `mcp`, `vacuum`, or `share`, `client` defaults to the `User-Agent`, and the envelope records the token's name.
- `POST /v0/s/{space}/batch`: for the vacuum. `inputs`, a list of up to 500 objects with `input` and optionally `media_type`, `note`, and `origin`, and optionally `client`. The channel is `vacuum`. Each input is checked on its own: a refused one is reported with its reason and problems, and the rest are stored, in proposals split at `worksheet_budget`. The service fills in each origin's `previous`. Returns the proposals and one result per input (`stored` or `duplicate` with a receipt, or `rejected`).
- `GET /v0/s/{space}/origins/{tool}`: the latest input from each origin path a tool has sent, the one no later input names as `previous`: path, SHA-256, input, status, time received, the origin's source and project, and whether it's a deletion record. The vacuum uses it to skip unchanged files and record deleted ones.
- `POST /v0/s/{space}/digest`: with no `operations`, optionally `proposal`; returns a worksheet for that pending proposal or the oldest, or `{"status": "idle"}` when none is pending. With an operations document ([08-operations.md](08-operations.md)), and optionally `agent`, it submits them and returns `status` (`invalid` with `problems` and `tries_left`, or `held` with the new commit, the policy decision, the claims added, superseded, and retracted, and the operations `dropped` on the last try). Both need a `write` token on the port, where the token's name is recorded as the agent, before any `agent` given. A held proposal gets 409; an unknown worksheet, 404.
- `POST /v0/s/{space}/claims`: `ids`, 1 to 100 claim IDs; returns the current text and page of each the space has, and the IDs it doesn't. For `knowr share`.
- `GET /v0/instructions`: the MCP server instructions, with a summary line for each space the caller can read; `?spaces=none` leaves the lines out.
- `GET /v0/schema/{envelope|operations|receipt|vacuum|worksheet}`, and `GET /v0/schema/instructions` for the interpretation guide: `{"instructions": "interpret/0.4", "text": ...}`.
- `GET /v0/health`: returns only status and version.

Request bodies are JSON objects sent as `application/json`, at most 8 MiB; unknown fields are refused. Errors are `{"error": ...}` with the HTTP status: 400 for a bad request, 401 without a valid token, 403 for a refused Host or Origin or a `read` token that tries to write, 404 for a space the token can't use (the same answer as for one that doesn't exist), 413, 415, and 422 for a refused input, which also gives the reason and each problem's rule and line.

`/mcp` on the port serves MCP over HTTP (streamable HTTP), behind the same Host, Origin, and token checks; see [MCP](#mcp).

## MCP

MCP runs over stdio or HTTP. `knowr mcp` starts the MCP adapter, `knowr-mcp`, over stdio: a separate package in the same repo that talks to the service only through the HTTP API on the local socket. It imports nothing from the rest of knowr, so it can move to its own repo unchanged. Over HTTP, when the package is installed, as it is in the image, `knowr serve` starts the adapter as a child process, `knowr-mcp --http`, listening on its own socket next to knowr's. The port passes `/mcp` to it after the Host, Origin, and token checks, and starts it again if it has stopped. The core still imports nothing from the adapter. The adapter serves stateless streamable HTTP and answers in JSON. Each tool call goes to the API on the port with the token the MCP request carried, so a client can do over MCP exactly what its token allows, and the envelope records the token's name. When a client initializes over HTTP, the adapter fetches the instructions with that client's token, so they list the spaces the token can read. `space` defaults to `_`, the caller's default space ([HTTP](#http)). M1 has `ask` and `tell`; `digest` and `as_of` come with M2.

- `ask(space, query, page, map, budget, as_of)`: with no query, it returns a map of the space ([10-ask.md](10-ask.md)).
- `tell(space, input, note, confirm_personal_data)`: returns a receipt ([07-tell-digest.md](07-tell-digest.md)).
- `digest(space, proposal, worksheet, summary, operations, skipped)`: with no `worksheet`, it returns a worksheet; with `worksheet` and the rest of an operations document, it submits them, recording the MCP client as the agent. Its description carries the interpretation guide ([08-operations.md](08-operations.md)), and its input schema inlines the operations schema's definitions, so a client can check each operation. The adapter fetches both from the service when it starts.

The server instructions, loaded at session start:

> knowr is the knowledge base for this space. Call ask before working on a topic, with synonyms and related terms in the query; call it with no query to see what the space covers. When you learn something durable (a fact, decision, preference, procedure, or change in status), call tell with the text. To turn pending inputs into claims, call digest, fill in the worksheet it returns, and call digest again with the operations. People approve risky changes; agents can't.

With `map.summary` on, knowr adds one line per space after these instructions ([10-ask.md](10-ask.md)). The adapter fetches them from the service when it starts, so they always match the service.

## CLI

The CLI runs inside the container. On the host, the repo's `scripts/knowr` calls `docker exec -i knowr knowr "$@"`, adding `-t` in a terminal, `scripts/knowr-vacuum` starts the vacuum with narrow mounts ([11-vacuum.md](11-vacuum.md)), `scripts/knowr-digest` starts the digest watcher ([02-deploy.md](02-deploy.md#unattended-digests-opt-in)), and `scripts/knowr-chat` chats with an Ollama model that gets the notes matching each message and can ask and tell.

- `knowr serve`: runs the service; the image's default command.
- `knowr mcp`: MCP over stdio, for local clients; runs the `knowr-mcp` adapter.
- `knowr ask [QUERY] [--space S] [--page P] [--map] [--budget N] [--as-of DATE]`
- `knowr tell [FILE|-] [--space S] [--note TEXT] [--confirm-personal-data]`: prints a receipt.
- `knowr digest [--space S] [--proposal ID]`: prints a worksheet. `knowr digest --worksheet ID --ops FILE` submits operations.
- `knowr digest --model NAME [--space S] [--proposal ID | --all | --watch [--interval T] [--keep-failed DIR] [--every-space]]`: digests with a backend from `models.yaml`: the oldest pending proposal, one named, every pending one, or each as it arrives ([07-tell-digest.md](07-tell-digest.md#unattended-digests-m4)). With `--every-space`, the watcher covers every space, one proposal at a time. `--keep-failed` saves each failed digest's replies and problems in a folder. `--mounts` prints the files `scripts/knowr-digest` mounts for the backend.
- `knowr review [--space S] [--as NAME]`: needs an interactive terminal. For each open proposal it shows why it's held, where its inputs came from, the digest's notes, the inputs (with redactions), and its changes by page, then asks: accept, reject (with a reason), digest again (held) or print the worksheet (pending), skip, or quit. The reviewer is `--as`, else `KNOWR_REVIEWER`, which `scripts/knowr` sets from git's `user.name`, else `owner`.
- `knowr recent [--space S] [--since 7d]`: lists the proposals that merged lately, newest first, with counts and flags ([09-policy-review.md](09-policy-review.md#what-merged-and-undoing-it)).
- `knowr show <proposal> [--space S] [--input]`: shows one proposal, open or merged, as the review screen does.
- `knowr revert <proposal> --reason TEXT [--redo] [--space S] [--as NAME]`: undoes a merged proposal in a new commit on main; `--redo` also sends its inputs back to be digested again. `knowr revert --member NAME [--since 7d] --reason TEXT` instead undoes, newest first, each proposal merged in the window whose inputs all came from that member's tokens.
- `knowr recheck [--space S] [--dry-run]`: decides each held proposal again under the current policy and config, merging what now passes ([09-policy-review.md](09-policy-review.md#review)).
- `knowr vacuum <preset> | --sources FILE [--space S] [--dry-run | --watch [--interval T] [--settle T]]`: runs in the vacuum's container, reading sources mounted under `/sources` ([11-vacuum.md](11-vacuum.md)). `--sources - --mounts` reads a sources file on standard input and prints what to mount, for `knowr-vacuum`.
- `knowr hook claude-code [--space S] [--budget N] [--start-budget N] [--min-terms N]`: reads a Claude Code hook's event on standard input and prints context for it, or nothing ([Hooks](#hooks)).
- `knowr token create|list|revoke|generate`: all but `generate` go through the service. `list` shows each token's member: its name up to the first dot, as `alice` in `alice.claude-code`. `revoke --member NAME` revokes every token of a member ([03-security.md](03-security.md#members)).
- `knowr connect <claude-code|claude-desktop|codex|agy> [--http] [--container NAME] [--port N]`: prints the commands or config that connect an agent, and never writes a client's config. Over stdio they run `docker exec -i <container> knowr mcp`. With `--http`, they make a `write` token named after the client, keep it in the macOS Keychain under service `knowr`, and have the client read it at run time: Claude Code through `headersHelper`, Codex through `--bearer-token-env-var`. Claude Desktop and agy connect over stdio only.
- `knowr connect <claude-code|codex> --url URL --member NAME`: prints the setup that connects a member's client to a team's knowr over HTTPS: the token the team's administrator makes, named `NAME.CLIENT`, kept in the Keychain under account `NAME.CLIENT@HOST`, and an MCP server named `knowr-team`.
- `knowr share (CLAIM... | --text TEXT|-) --to SPACE [--from SPACE] [--url URL] [--note TEXT] [--yes]`: sends the current text of chosen claims, or text, as a `tell` on channel `share` ([03-security.md](03-security.md#sharing-between-spaces-m5)). It checks the text for personal data first; in a terminal it shows what it found and asks, and otherwise it stops unless `--yes`. With `--url`, it goes to another knowr with the token in `KNOWR_SHARE_TOKEN`.
- `knowr space list`, and `knowr space create NAME [--description TEXT] [--team]` ([04-store.md](04-store.md#spaces)).
- `knowr member list|set NAME --priority N|remove NAME`: members' priorities in disputes, in `/data/members.yaml` ([03-security.md](03-security.md#members)).
- `knowr lint [--space S] [--worksheet]`: prints each finding as `path:line: code: message`, then the count; exits 1 when there are findings. `--worksheet` instead opens proposals for the findings that need judgment ([13-index-lint.md](13-index-lint.md)).
- `knowr index --rebuild [--space S]`: every space, unless one is named.
- `knowr schema NAME`: a JSON Schema, or `instructions` for the interpretation guide.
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
