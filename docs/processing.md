# Processing

What knowr is told starts out as a **source**. Processing reads it, and turns what's worth keeping into **claims** on the right pages. knowr checks each answer, and your [approval rules](reference.md#approvals) decide what applies on its own.

These can process:

- **A local model,** such as one in Ollama. Free, and nothing leaves your computer.
- **A hosted model,** or a command-line one such as Claude Code. What it processes is sent to its provider.
- **A connected agent,** when you tell it to "process what's waiting in knowr".

## Set up a model

**1. Add it** on the web UI's Configuration page, under **Models**, or in `models.yaml` in the data folder. For Ollama on your computer:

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

**2. Try it** on what's waiting, and see what it did:

```bash
docker exec knowr knowr process --model glimmer --all
docker exec knowr knowr recent
```

**3. Leave it running,** as described next.

`host.docker.internal` is how the container reaches your computer. Docker Desktop and Colima provide that name. With Docker Engine on Linux, add `--add-host=host.docker.internal:host-gateway` to knowr's run command. The watcher below adds it for itself.

## Processing unattended

`knowr-process`, one of [the scripts](getting-started.md#the-scripts), starts a watcher that processes each new change with the model you name. It runs in its own container, checks every minute, and starts again with Docker. knowr's data has to be in a folder (`-v ~/knowr:/data`):

```bash
./scripts/knowr-process glimmer
docker logs -f knowr-process
```

- **To switch models,** pick another on the Health or Configuration page, or run `knowr model use NAME`. The watcher finishes the change it's on first.
- **To pause it,** use the buttons on the Health page, or `knowr pause process` and `knowr resume process`. `docker stop knowr-process` stops it.
- **To cap what it spends,** set `daily_limit` for the model: the most requests in a day, defrags included. The count starts over when the watcher restarts.
- **After adding a model with a new key,** run `./scripts/knowr-process` again, so the watcher gets the key's file.
- **If a change fails every try,** it's under **Needs you** on Home, with what went wrong. It isn't tried again until you choose **Try again**, its source changes, or processing restarts.
- **If the model is down,** the watcher keeps trying, once a minute.

Once a day, when nothing else waits, it also does a [defrag](defrag.md).

**What it can reach:** knowr's socket, `models.yaml`, and the models' key files, all read-only. It can write only to `failed-processes` in the data folder, where it keeps the newest answers that failed every try, which can quote your sources. Its log has one line for each change, and never what a source says.

## Other models

- **Any server with an OpenAI-compatible API** works like Ollama: LM Studio, llama.cpp, vLLM, or a hosted one.
- **A hosted model's key** goes in a file in the data folder whose name ends in `.key`, named by `api_key_file`. The Configuration page lists those files. `api_key_env` names an environment variable instead, but unattended processing can't use one.
- **Any program** that reads the prompt on standard input and prints the answer works with `adapter: command`, which can only be set in `models.yaml`.
- **[Search models](search.md)** are in the same list, but can't process.

[The spec](../spec/04-store.md#model-backends) has every field.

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

The runner is a [uv](https://docs.astral.sh/uv/) script that answers knowr on loopback and runs the tool. It needs no setup: it knows `claude-code`, and makes its key, `runner.key`, in knowr's data folder. What Claude Code processes goes to Anthropic and counts against your plan or API account, so set `daily_limit` for unattended processing.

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

## Without a model

Everything told or vacuumed can be searched right away. Until an agent or a model processes it:

- it adds no claims or pages, and is shown as unprocessed;
- notes that disagree both show up, with nothing linking them;
- nothing is gathered or merged, since a [defrag](defrag.md) needs a model.

You can add a model later, and it processes what's there.
