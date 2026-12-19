# Store

## Spaces

Each space is a git repo at `/data/spaces/<name>/`:

```
<space>/
  .knowr/
    config.yaml
    policy.yaml
    secrets.yaml         optional: extra secret rules and allowed values
  raw/
    2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md
    2026/12/2026-12-12-build-box-ssh-3f9a2c1d.json
  pages/
    ssh.md
  docs/                  existing docs anywhere in the repo are pages too
```

- Space names are lowercase `a-z0-9-`, at most 32 characters. The first start creates `me`; `knowr space create <name> [--description TEXT] [--team]` adds others, and a running service uses a new space at once. A team space's policy redacts personal data (`personal_data.mode: redact`), and its description says it holds what the team shares ([09-policy-review.md](09-policy-review.md)).
- API paths and tokens name the space, so adding spaces later changes nothing for existing clients ([12-interfaces.md](12-interfaces.md)).

`.knowr/config.yaml`:

```yaml
version: 0
description: "Personal knowledge: home systems, projects, and how I work."
pages_root: pages
default_kind: knowledge

ask:
  default_budget: 2000
  include_pending: true

map:
  enabled: true
  keywords: 8
  summary: true

tell:
  worksheet_budget: 6000
  max_operations: 100
  max_submissions: 3
  vacuum_action: policy

channels:
  mcp: agent
  http: agent
  cli: agent
  vacuum: imported
  lint: agent
```

- `description` says what belongs in the space. Worksheets include it, so the agent can skip input that's out of scope.
- `map` controls the topic map ([10-ask.md](10-ask.md)). `enabled: false` turns it off, along with automatic keywords and the summary. `keywords` is how many automatic keywords each page and section gets (0 for none). `summary` adds a line about the space to the MCP server instructions.
- `tell.vacuum_action` decides what happens to vacuumed input once it's digested: `policy`, the default, lets the space's policy decide, and `review` holds it all for a person ([09-policy-review.md](09-policy-review.md)).
- `channels` sets the trust each channel's inputs get ([06-inputs.md](06-inputs.md)).

## Model backends

`/data/models.yaml`, next to `tokens.yaml`, names the model backends that `knowr digest --model NAME` can use (M2). knowr knows no model ecosystem: a backend is an OpenAI-compatible chat API or a program.

```yaml
version: 0
models:
  gemma:
    adapter: openai
    url: http://host.docker.internal:11434/v1
    model: gemma4:26b
    api_key_env: null        # the name of an environment variable that holds the key; never the key
    api_key_file: null       # or a file that holds the key, such as runner.key; never the key itself
    max_tokens: 16384        # the output cap for each answer
    timeout: 600             # seconds to wait for each answer
    daily_limit: null        # the most requests knowr digest --watch sends it in a day
    settings:                # fields added to each request
      temperature: 0
      reasoning_effort: none
      keep_alive: 0
  my-model:
    adapter: command
    command: [/usr/local/bin/my-model]
```

- **`openai`:** posts to `<url>/chat/completions` with the model, the messages, `max_tokens`, JSON mode (`response_format: json_object`), and `settings`, which can't replace the model, the messages, or `stream`. An answer cut off at the cap is sent back as a problem.
- **`command`:** runs the program in the container with `{"messages": [...], "max_tokens": N}` on standard input, and takes its standard output as the answer. A program that exits with an error or runs past `timeout` fails the digest.
- **The prompt** is the same for every backend: the interpretation guide, then the operations schema, then the worksheet as JSON.
- **Tries:** knowr submits each answer and sends problems back until one passes or `max_submissions` is used up. An answer that isn't a JSON object is sent back without a submission, up to 3 times. One that stops at the cap has its lines split in two, each asked for on its own; only a single line is asked for again, more tersely. A proposal whose answers keep failing stays pending. Each retry sends the prompt with only the last answer and its problems, so the conversation stays within the model's context.
- **One at a time:** the CLI uses one backend per run and digests proposals one after another.
- **Size:** a batch of several inputs can take 60 to 80 operations and 6,000 to 23,000 tokens of answer, so the default cap is 16384. A local model's context must hold the prompt, the last answer on a retry, and the new answer: about 32K tokens with the default worksheet budget.
- **Keys:** `api_key_env` or `api_key_file`, not both. A relative `api_key_file` is from the folder `models.yaml` is in, so `runner.key` is `/data/runner.key` in the container. The file is read for each request, so a new key takes effect at once, and must hold one key on one line.
- **Daily limit:** `daily_limit` caps the requests `knowr digest --watch` sends a backend in a day, for backends that cost money or quota ([07-tell-digest.md](07-tell-digest.md#unattended-digests-m4)). A digest run by hand doesn't count it.
- `knowr model list` shows each backend, and whether its key's environment variable is set or its key file is there, never the key.

## Formats

- knowr's own files (config, policy, secret rules, vacuum sources, and eval cases) and page frontmatter use YAML.
- Envelopes, worksheets, operations, and receipts are JSON, because MCP and HTTP carry JSON.
- Nothing anyone edits is TOML. The only exceptions are uv's own `pyproject.toml` and `uv.lock`.
- **Reading YAML:** knowr loads YAML into plain data only (no tags or objects) and with no implicit typing. Every value stays a string until the file's schema converts it, so `no`, `01:00`, and `2026-12-12` aren't turned into a boolean, a number, or a date. Each file is validated against its schema, and errors name the file, key, and line.

## Pages

Frontmatter is optional, and knowr reads only the fields below:

```yaml
---
kind: knowledge
title: SSH
owner: alice
stale_after: 365d
keywords: [cryptography, remote access]
---
```

| Field | Default | Notes |
|---|---|---|
| `kind` | `default_kind` from config | `knowledge`, `status`, `process`, or `policy`. |
| `title` | First `#` heading, else the file name | |
| `owner` | none | Used by policy rules and shown in review. |
| `stale_after` | From policy, by kind | Duration: `30d`, `12w`, or `1y`. |
| `keywords` | none | Search terms the page's text may not contain, such as broader topics and synonyms. Indexed with extra weight and shown in the topic map. At most 8, each at most 40 characters. |

Other frontmatter fields are kept as they are and ignored.

- Page identity is its path, relative to the space root. Renames are followed through git's rename detection.
- New pages go under `pages_root`. Claims can be added to any existing page.
- Sections are addressed by heading text, joined with ` > ` for nesting (`Keys > Rotation`). An ambiguous heading path fails validation.

