# Development

## Repository

| Path | Holds |
|---|---|
| [src/knowr/](../src/knowr/) | The service and the CLI |
| [knowr-mcp/](../knowr-mcp/) | The MCP server, a separate package |
| [knowr-ui/](../knowr-ui/) | The web UI, a separate package |
| [scripts/](../scripts/) | Scripts that run on the host: `knowr`, and `knowr-vacuum` and `knowr-distill`, which it runs from the image; `knowr-runner` and `knowr-chat`; `dev` and `eval` for working on it, and each agent's hooks as JSON |
| [tests/](../tests/) | Tests for the core and the host scripts |
| [spec/](../spec/README.md) | How knowr works, one topic per file. Where the code and the spec differ, the spec wins. |
| [src/knowr/schemas/](../src/knowr/schemas/) | JSON Schemas for knowr's files and contracts |
| [src/knowr/prompts/](../src/knowr/prompts/) | What a model or an agent is told when it distills or defrags |
| [eval/](../eval/) | Eval cases and fixtures |

## Building and testing

Everything builds and runs in Docker, with nothing installed on the host. `scripts/dev` runs a command in a development image (the uv Python image plus git, DuckDB's full-text search extension, and the search model), with the repo mounted:

```bash
scripts/dev uv sync --all-packages
scripts/test
scripts/dev uv lock
docker build -t knowr .
```

`scripts/test` runs the tests for the files you changed since the last commit, with no network, a few at a time. If another test run is going, it waits for that one to end. A changed module runs the test files that import it, and any other file runs the tests that open it. `scripts/test --since <commit>` counts from an earlier commit, `scripts/test --all` runs every test, and `scripts/test tests/test_ask.py -k budget` runs what you name. Run `scripts/dev uv sync --all-packages` first, and again when the packages change.

All three packages take their version from the main [pyproject.toml](../pyproject.toml). The images on Docker Hub have their commit in it too, such as `0.1.0+1a2b3c4`. To add it to your own, build with `--build-arg COMMIT=$(git rev-parse HEAD)`.

A test that takes 5 minutes is stopped and fails, and the output shows what each of its threads was doing. For a shorter limit, add `-o faulthandler_timeout=60`.

A push to `main` or `develop` runs the whole suite on GitHub too, on both platforms. The image is published only if every test passes.

The eval scores a model from `tmp/models.yaml` on the cases in `eval/cases` (and `eval/private` with `--private`), and writes results to `eval/results/`:

```bash
scripts/eval --model my-model
KNOWR_RUNNER_KEY=$(cat ~/knowr/runner.key) scripts/eval --model sonnet alias conflict
```

`scripts/everyday` tests a person's week instead: files change, and the vacuum, the model, and upkeep do the rest. It runs the cases in `eval/everyday`:

```bash
scripts/everyday --model my-model --jobs 3
```

A CLI on the host, such as Claude Code, answers through `scripts/knowr-runner` ([distilling.md](distill.md#a-command-line-model-on-your-computer)). The eval takes the runner's key from `KNOWR_RUNNER_KEY`, which `scripts/eval` passes into the container.

- **Three packages, one lockfile.** `knowr` is the service and CLI. `knowr-mcp` is the MCP server: it talks to knowr only through the HTTP API, so it can move to its own repo. `knowr-ui`, the web UI, works the same way. Tests fail if either imports `knowr`.
- **Pinned.** Python packages are locked in `uv.lock` with hashes, and both base images are pinned by digest.
- **Tests never read real data.** The vacuum tests build a fake `~/.claude`, with decoys that must never be mounted.
