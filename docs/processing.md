# Processing with a local model

Any agent can process: Claude Code through the MCP `process` tool, a person with `knowr process --worksheet`, or a model backend that knowr calls for you. Add one under Models on the web UI's Configuration page, or in `models.yaml` in the data folder (`~/knowr/models.yaml` with `-v ~/knowr:/data`). For Ollama on your computer:

```yaml
version: 0
models:
  glimmer:
    adapter: openai
    url: http://host.docker.internal:11434/v1
    model: muse-glimmer-1.5:30b
    settings:
      temperature: 0
      reasoning_effort: none
      keep_alive: 0
```

Then:

```bash
./scripts/knowr process --model glimmer --all
./scripts/knowr review
```

The container reaches your computer at `host.docker.internal`. Docker Desktop and Colima provide that name; with Docker Engine on Linux, add `--add-host=host.docker.internal:host-gateway` to knowr's run command (the watcher below adds it to its own container). Any OpenAI-compatible server works the same way (LM Studio, llama.cpp, vLLM, or a hosted API, whose key goes in an environment variable named by `api_key_env` or a file named by `api_key_file`; the Configuration page offers the files in the data folder whose names end in `.key`), and so does any program that reads the prompt on standard input (`adapter: command`, only in `models.yaml`). Everything a backend processes stays on your computer only if the backend does. [spec/04-store.md](../spec/04-store.md#model-backends) has the details.

The same list holds [search models](search.md), which have an adapter of their own and can't process.

## Without a model

knowr works without a model. Everything told or vacuumed is searchable right away, and `ask` shows it under "Unprocessed sources" (unless you turn off **Include unprocessed sources**).

- **Agents can still turn sources into claims,** with the MCP `process` tool.
- **Until one does,** a source adds no claims or pages, and notes that disagree both show up with nothing linking them.

You can add a model later, and it processes what's there.

## A command-line model on your computer

A model CLI installed on your computer, such as Claude Code, can process too. Add it on the Configuration page, or name it in `models.yaml` with the tool as its adapter; it needs no URL and no key:

```yaml
  sonnet:
    adapter: claude-code
    model: claude-sonnet-5-6
    daily_limit: 200
```

Then start the runner in a terminal, and leave it running:

```bash
./scripts/knowr-runner
```

The runner is a uv script that answers knowr on loopback and runs the tool. It needs no setup: it knows `claude-code`, and makes its key, `runner.key`, in knowr's data folder. What Claude Code processes goes to Anthropic and counts against your plan or API account, so set `daily_limit` for unattended processing.

To add a tool, or change a setting, write `~/.config/knowr/runner.yaml`, which no container can see or change. Every field but `version` is optional:

```yaml
version: 0
listen: 127.0.0.1:8766
key_file: ~/knowr/runner.key   # default: runner.key in knowr's data folder
timeout: 900                   # seconds per answer
adapters:
  my-cli:
    command: [my-cli, --model, "{model}", --system, "{system}"]
  claude-code:
    models: [claude-sonnet-5-6]   # the only models knowr may ask for; default: any
```

Each command gets the prompt on standard input, in an empty temporary folder, and prints the answer. `{model}` is replaced by the model's name, and `{system}` by the system prompt; without `{system}`, the system prompt comes first on standard input. A command without `{model}` always uses its own model.

If the runner listens on another port, say so once in `models.yaml`, next to `models`:

```yaml
runner:
  url: http://host.docker.internal:9123
```

## Processing unattended

`scripts/knowr-process` starts a watcher in its own container that processes each new unprocessed change with the model you choose, checking every minute unless you set another time, and restarts with Docker. Your approval rules still decide what waits for review. It reads `models.yaml` from the data folder, so knowr needs `-v ~/knowr:/data`:

```bash
./scripts/knowr-process glimmer
docker logs -f knowr-process
```

**To switch models,** pick another in the web UI, on the Health or Configuration page, or run `docker exec knowr knowr model use NAME`. The watcher finishes the change it's on, then starts again with the new model, and stays paused if it was. `models.yaml` only lists the models; the choice is kept in `config.yaml` in the data folder, which you can also edit:

```yaml
process:
  model: glimmer
```

`./scripts/knowr-process` without a name starts the watcher with the model chosen before.

- **What it sees:** knowr's socket, `models.yaml`, and the key file of every model in it that processes, all read-only. Keys come only from a file. After you add a model with a new key, run `./scripts/knowr-process` again so the watcher gets it.
- **With a command-line model:** it says so if the runner isn't running, and keeps trying until it is.
- **What it logs:** one line per change, with its tries, how many problems of each kind the failed ones had, counts, and the approval rules' reasons, never what a source says.
- **When a model misses lines:** knowr asks again about each line the answer neither used nor skipped. Any still missed after the last try are listed on the change.
- **When a processing run fails:** a change whose tries run out isn't tried again until it changes, or until you click **Try again** on it, under Needs you on the [web UI's](commands.md#web-ui) Home page, which also says what went wrong. A backend that's down is tried again every minute and logged once.
- **What it spends:** for a backend that costs money or quota, set `daily_limit` to cap its requests a day. The count starts over when the watcher restarts.

`docker exec knowr knowr pause process` makes it wait after the change it's on, and `resume` lets it go on; the web UI's Health page has buttons for both. `docker stop knowr-process` stops it. Editing `models.yaml` restarts it with the new file.
