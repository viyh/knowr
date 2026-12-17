# Development

## Repository

| Path | Holds |
|---|---|
| [src/knowr/](../src/knowr/) | The service and the CLI |
| [knowr-mcp/](../knowr-mcp/) | The MCP adapter, a separate package |
| [scripts/](../scripts/) | Host scripts: `knowr`, `knowr-vacuum`, `knowr-runner`, `knowr-digest`, `knowr-chat`, and `dev`, and `claude-code-hooks.json` and `claude-code-mcp.json` for trying knowr in Claude Code |
| [tests/](../tests/) | Tests for the core and the host scripts |
| [spec/](../spec/README.md) | The design, one topic per file. Where the code and the spec differ, the spec wins. |
| [plans/](../plans/) | Milestone plans, starting with [M1](../plans/m1.md) |
| [src/knowr/schemas/](../src/knowr/schemas/) | JSON Schemas for knowr's files and contracts |
| [eval/](../eval/) | Eval cases and fixtures |
| [NOTES.md](../NOTES.md) | The research and reasoning behind the design |

## Building and testing

Everything builds and runs in Docker, with nothing installed on the host. `scripts/dev` runs a command in a development image (the uv Python image plus git and DuckDB's full-text search extension), with the repo mounted:

```bash
scripts/dev uv run --all-packages pytest
scripts/dev --offline uv run --all-packages pytest
scripts/dev uv lock
docker build -t knowr .
```

`--offline` runs with no network, the way the secret-scanning tests are meant to run.

The eval scores a backend from `tmp/models.yaml` on the cases in `eval/cases` (and `eval/private` with `--private`), and writes results to `eval/results/`:

```bash
scripts/eval --model qwen --private
KNOWR_RUNNER_KEY=$(cat ~/knowr/runner.key) scripts/eval --model claude alias conflict
```

A CLI on the host, such as `claude`, answers through `scripts/knowr-runner`; its entry in `tmp/models.yaml` names `api_key_env: KNOWR_RUNNER_KEY`, which `scripts/eval` passes into the container.

- **Two packages, one lockfile.** `knowr` is the service and CLI. `knowr-mcp` is the MCP adapter: it talks to knowr only through the HTTP API, so it can move to its own repo. Tests fail if either imports the other.
- **Pinned.** Python packages are locked in `uv.lock` with hashes, and both base images are pinned by digest.
- **Tests never read real data.** The vacuum tests build a fake `~/.claude`, with decoys that must never be mounted.

## Roadmap

| Milestone | Adds | Status |
|---|---|---|
| M0 | The design: spec, eval set, and schemas | Done |
| M1 | Store, `tell`, `ask` and the topic map, the socket, CLI, HTTP with tokens, MCP over stdio, the vacuum, and the image | Done |
| M2 | `digest`: worksheets, operations, validation, review, `as_of`, and model backends | Done |
| M3 | Policy and lint | Done |
| M4 | Unattended digests, and CLIs on the host (`claude` first; agy deferred) as backends knowr calls itself | Done |
| M5 | Adoption (MCP over HTTP, connecting agents, Codex) and teams (group spaces, sharing, separate reviewers) | In progress |
