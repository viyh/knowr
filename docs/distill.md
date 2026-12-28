# Distill

What knowr is told starts out as a **source**. Distilling reads it, and turns what's worth keeping into **claims** on the right pages. knowr checks each answer, and your [approval rules](reference.md#approvals) decide what applies on its own.

These can distill:

- **A local model,** such as one in Ollama. Free, and nothing leaves your computer.
- **A hosted model,** or a command-line one such as Claude Code. What it distills is sent to its provider, so it gets only the [spaces you pick](#pick-what-a-hosted-model-is-sent).
- **A connected agent** that [may distill](connecting-agents.md#what-a-client-may-do), when you tell it to "distill what's waiting in knowr".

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
knowr distill --model glimmer --all
knowr recent
```

**3. Leave it running,** as described next.

`host.docker.internal` is how the container reaches your computer. `knowr install` sets it up. If you ran the container yourself, with Docker Engine on Linux, add `--add-host=host.docker.internal:host-gateway` to its options.

## Leave it running

Choose the model, and a watcher starts that distills each new change with it:

```bash
knowr model use glimmer
```

Or choose it on the web UI's Configuration page, under **Models**. If no watcher is running yet, the page gives the command that starts one, `knowr start`. The first time, that asks you to sign in.

The watcher runs in its own container, `knowr-distill`. It checks every minute, and starts again with Docker. knowr's data has to be in a folder, as it is after `knowr install`.

- **It distills every [space](spaces.md),** new ones too, or with a hosted model, the ones you picked for it. From a clone of this repo, `scripts/knowr-distill --space kiln-app` keeps it to one.
- **To switch models,** pick another on the Health or Configuration page, or run `knowr model use NAME`. The watcher finishes the change it's on first.
- **To pause it,** use the buttons on the Health page, or `knowr pause distill` and `knowr resume distill`. `docker stop knowr-distill` stops it.
- **To cap what it spends,** set `daily_limit` for the model: the most requests in a day, defrags included. The count starts over when the watcher restarts.
- **After adding a model with a new key,** run `knowr start`, so the watcher gets the key's file. `knowr model use` does that for the model you choose.
- **If a change fails every try,** it's under **Needs you** on Home, with what went wrong. It isn't tried again until you choose **Try again**, its source changes, or distilling restarts.
- **If the model is down,** the watcher keeps trying, once a minute.

Once a day, when nothing else waits, it also does a [defrag](defrag.md).

**What it can reach:** knowr's socket, `models.yaml`, and the models' key files, all read-only. It can write only to `failed-runs` in the data folder, where it keeps the newest answers that failed every try, which can quote your sources. Its log has one line for each change, and never what a source says.

## Pick what a hosted model is sent

A hosted model distills only the spaces you pick when you choose it, on the Health or Configuration page or with `knowr model use`:

```bash
knowr model use sonnet --space me --space kiln-app
```

- **To change them,** choose **Change** under the model, or run the command again with every space it should get.
- **By hand, too:** `knowr distill --model sonnet` refuses a space that isn't picked.
- **A new space isn't sent to it.** When you make one, knowr says so, and how to add it. What a space that isn't picked is told waits in its queue, and can still be searched.
- **Switching to another model** forgets them, so you pick again.

A model counts as hosted when its server is outside your own network, or when a command-line tool on your computer runs it, since that may send text on. knowr can't tell where a program set with `adapter: command` sends what it's given, so it treats one as local.

## Other models

- **Any server with an OpenAI-compatible API** works like Ollama: LM Studio, llama.cpp, vLLM, or a hosted one.
- **A hosted model's key** goes in a file in the data folder whose name ends in `.key`, named by `api_key_file`. The Configuration page lists those files. `api_key_env` names an environment variable instead, but unattended distilling can't use one.
- **Any program** that reads the prompt on standard input and prints the answer works with `adapter: command`, which can only be set in `models.yaml`.
- **[Search models](search.md)** are in the same list, but can't distill.

[The spec](../spec/04-store.md#models) has every field.

## A command-line model on your computer

A model CLI installed on your computer, such as Claude Code, can distill too. Add it on the Configuration page, or name it in `models.yaml` with `claude-code` as its adapter; it needs no URL and no key:

```yaml
  sonnet:
    adapter: claude-code
    model: claude-sonnet-5-6
    daily_limit: 200
```

Then start the runner, which is in knowr's repository, and leave it running:

```bash
git clone https://github.com/viyh/knowr.git ~/knowr-repo
~/knowr-repo/scripts/knowr-runner
```

The runner is a [uv](https://docs.astral.sh/uv/) script that answers knowr on loopback and runs the tool. It needs no setup: it knows `claude-code`, and makes its key, `runner.key`, in knowr's data folder. What Claude Code distills goes to Anthropic and counts against your plan or API account, so set `daily_limit` for unattended distilling.

To add a command-line tool, or change a setting, write `~/.config/knowr/runner.yaml`, which no container can see or change. Every field but `version` is optional:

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

Everything told or vacuumed can be searched right away. Until an agent or a model distills it:

- it adds no claims or pages, and is shown as queued;
- notes that disagree both show up, with nothing linking them;
- nothing is gathered or merged, since a [defrag](defrag.md) needs a model.

You can add a model later, and it distills what's there.
