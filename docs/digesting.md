# Digesting with a local model

Any agent can digest: Claude Code through the MCP `digest` tool, a person with `knowr digest --worksheet`, or a model backend that knowr calls for you. Backends are named in `models.yaml` in the data folder (`~/knowr/models.yaml` with `-v ~/knowr:/data`). For Ollama on the Mac:

```yaml
version: 0
models:
  gemma:
    adapter: openai
    url: http://host.docker.internal:11434/v1
    model: gemma4:26b
    settings:
      temperature: 0
      reasoning_effort: none
      keep_alive: 0
```

Then:

```bash
./scripts/knowr digest --model gemma --all
./scripts/knowr review
```

The container reaches the Mac at `host.docker.internal`. Docker Desktop and Colima provide that name; with Docker Engine on Linux, add `--add-host=host.docker.internal:host-gateway` to knowr's run command (the watcher below adds it to its own container). Any OpenAI-compatible server works the same way (LM Studio, llama.cpp, vLLM, or a hosted API, whose key goes in an environment variable named by `api_key_env` or a file named by `api_key_file`), and so does any program that reads the prompt on standard input (`adapter: command`). Everything a backend digests stays on the Mac only if the backend does. [spec/04-store.md](../spec/04-store.md#model-backends) has the details.

## A CLI on the Mac: the runner

A model CLI installed on the Mac, outside the container, can digest through `scripts/knowr-runner`, a uv script that answers the same chat route on loopback. Its config is `~/.config/knowr/runner.yaml`, which no container can see or change, and it runs only the commands named there:

```yaml
version: 0
listen: 127.0.0.1:8766
key_file: ~/knowr/runner.key   # made on first start, mode 0600
timeout: 900                   # seconds per answer
backends:
  mycli:
    command: [my-model-cli, --system, "{system}"]
```

Each command gets the prompt on standard input, in an empty temporary folder, and prints the answer. `{system}` in a command is replaced by the system prompt; without it, the system prompt comes first on standard input. Start it in a terminal with `scripts/knowr-runner`, and name it in `models.yaml`:

```yaml
  mycli:
    adapter: openai
    url: http://host.docker.internal:8766/v1
    model: mycli
    api_key_file: runner.key
```

## Digesting unattended

`scripts/knowr-digest` starts a watcher in its own container that digests each new pending proposal with a backend you choose, every minute, and restarts with Docker. Your policy still decides what waits for review. It reads `models.yaml` from the data folder, so knowr needs `-v ~/knowr:/data`:

```bash
./scripts/knowr-digest qwen
docker logs -f knowr-digest
```

- **What it sees:** knowr's socket, `models.yaml`, and the backend's key file, all read-only. Keys come only from `api_key_file`.
- **What it logs:** one line per proposal, with counts and the policy's reasons, never what an input says.
- **When a digest fails:** a proposal whose tries run out waits for you in `knowr review` and isn't tried again until it changes. A backend that's down is tried again every minute and logged once.
- **What it spends:** for a backend that costs money or quota, set `daily_limit` in `models.yaml` to cap its requests a day. The count starts over when the watcher restarts.

`docker stop knowr-digest` stops it. Editing `models.yaml` restarts it with the new file.
