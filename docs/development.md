# Development

## Repository

| Path | Holds |
|---|---|
| [src/knowr/](../src/knowr/) | The service and the CLI |
| [knowr-mcp/](../knowr-mcp/) | The MCP adapter, a separate package |
| [knowr-ui/](../knowr-ui/) | The web UI, a separate package |
| [scripts/](../scripts/) | Host scripts: `knowr`, `knowr-vacuum`, `knowr-runner`, `knowr-process`, `knowr-chat`, and `dev`, `claude-code-hooks.json`, `codex-hooks.json`, and `agy-hooks.json` for each agent's hooks, and `claude-code-mcp.json` for trying knowr in Claude Code |
| [tests/](../tests/) | Tests for the core and the host scripts |
| [spec/](../spec/README.md) | How knowr works, one topic per file. Where the code and the spec differ, the spec wins. |
| [src/knowr/schemas/](../src/knowr/schemas/) | JSON Schemas for knowr's files and contracts |
| [eval/](../eval/) | Eval cases and fixtures |

## Building and testing

Everything builds and runs in Docker, with nothing installed on the host. `scripts/dev` runs a command in a development image (the uv Python image plus git, DuckDB's full-text search extension, and the search model), with the repo mounted:

```bash
scripts/dev uv run --all-packages pytest
scripts/dev --offline uv run --all-packages pytest
scripts/dev uv lock
docker build -t knowr .
```

`--offline` runs with no network, the way the secret-scanning tests are meant to run.

The eval scores a backend from `tmp/models.yaml` on the cases in `eval/cases` (and `eval/private` with `--private`), and writes results to `eval/results/`:

```bash
scripts/eval --model my-model
KNOWR_RUNNER_KEY=$(cat ~/knowr/runner.key) scripts/eval --model sonnet alias conflict
```

A CLI on the host, such as Claude Code, answers through `scripts/knowr-runner` ([processing.md](processing.md#a-command-line-model-on-your-computer)). The eval takes the runner's key from `KNOWR_RUNNER_KEY`, which `scripts/eval` passes into the container.

- **Three packages, one lockfile.** `knowr` is the service and CLI. `knowr-mcp` is the MCP adapter: it talks to knowr only through the HTTP API, so it can move to its own repo. `knowr-ui`, the web UI, works the same way. Tests fail if either imports `knowr`.
- **Pinned.** Python packages are locked in `uv.lock` with hashes, and both base images are pinned by digest.
- **Tests never read real data.** The vacuum tests build a fake `~/.claude`, with decoys that must never be mounted.
