# Store

## Spaces

Each space is a git repo at `/data/spaces/<name>/`:

```
<space>/
  .knowr/
    space.yaml           its ID
    config.yaml
    approvals.yaml
    secrets.yaml         optional: extra secret rules and allowed values
  raw/
    2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md
    2026/12/2026-12-12-build-box-ssh-3f9a2c1d.json
  pages/
    policy/ procedure/ status/ reference/
  docs/                  existing docs anywhere in the repo are pages too
```

- **ID:** `s_` and 12 random letters and digits, in `.knowr/space.yaml` (`id`, `created`, when it got it, and `team`, for a space made with `--team`). It never changes. Roles, clients, `vacuum.yaml`, the access log, and the index's file name go by it.
- **Name:** its folder's name, lowercase `a-z0-9-`, at most 32 characters. knowr shows it, and takes it or the ID wherever a space is named. `knowr space rename SPACE NAME`, or the Configuration page, renames the folder once what's writing to the space is done. That needs a `manager`. The old name stops working at once, and another space can take it.
- **A repo in `spaces/` with no ID,** such as one made by hand, gets one in a commit of its own, at the start or in upkeep, with `logged_as`: the name it had then. Access records from before spaces had IDs count for the space that was logged as their name. It gives no one a role.
- **A copy** has the ID of the space it was made from. knowr goes on with the one it used before, or else the one whose `main` changed last, and leaves the other alone. Health says so. Without its `space.yaml`, the copy becomes a space of its own.
- **When no space is named:** a client on a device asks every space it can there ([10-ask.md](10-ask.md#several-spaces)), and tells the device's own. Someone signed in uses their default space, which `knowr space default SPACE` or the Account page sets. Someone without one, a client that can't use that space, or a client that isn't on a device gets the only space it can use, or has to name one.
- **`device` and `user`** name the caller's own two spaces wherever a space is named: its device's, or for someone signed in, that of the device knowr runs on if it's theirs, and its user's. No space can have either name. One that does gets a number after it at the start, such as `user-2`.
- The first start creates `me`; `knowr space create <name> [--description TEXT] [--device DEVICE]... [--team]` adds shared ones, and a running service uses a new space at once. Each device named gets it, with `ask` and `tell`, and so does the one knowr runs on, unless it's a team's. Its approval rules redact email addresses and phone numbers (`personal_data.kinds`). A team space's approval rules redact personal data (`personal_data.mode: redact`), and its description says it holds what the team shares ([09-review.md](09-review.md)).

### Whose a space is

A space's kind is `device`, `user`, or `shared`. Nothing in the space says which. It follows from `devices.yaml` ([03-security.md](03-security.md#devices)), which names each device's and each user's.

- **A `device` space** is made with the device, and only that device gets it. It has the device's name, or if that's taken, its user's name and the device's (`alice-laptop1`), and then that with a number.
- **A `user` space** is made by its user (`knowr space create NAME --user`), once. All of their devices get `ask` there, new ones too, and the one knowr runs on also `tell`, until `knowr device set` says otherwise.
- **A `shared` space** is made by an administrator, who is its `manager`. The devices picked for it tell it directly. A shared space that holds the pages devices share is another thing, with no repo of its own ([16-sharing.md](16-sharing.md#a-shared-space)).

A device or user that's removed leaves its space. A removed device's is still its user's. A removed user's own spaces are no one's, and an administrator can give people a role in them.

`.knowr/config.yaml`:

```yaml
version: 0
description: "Personal knowledge: home systems, projects, and how I work."

ask:
  default_budget: 2000
  include_queued: true

map:
  enabled: true
  keywords: 8
  summary: true

tell:
  worksheet_budget: 6000
  max_operations: 100
  max_submissions: 3
  max_claim_length: 1000
  vacuum_action: rules
  uncollected: remove
  deleted: remove

check:
  enabled: true
  limit: 20
  similar: 0.75
  same_page: 0.65

defrag:
  enabled: true
  interval: 1d
  limit: 20
  similar: 0.85
  page_size: 50

lint:
  old_after: 14d

channels:
  mcp: agent
  api: agent
  cli: agent
  ui: user
  vacuum: imported
  lint: agent
  share: agent
```

- `description` says what belongs in the space. Worksheets include it, so the agent can skip what's out of scope.
- `map` controls the topic map ([10-ask.md](10-ask.md)). `enabled: false` turns it off, along with automatic keywords and the summary. `keywords` is how many automatic keywords each page and section gets (0 for none). `summary` adds a line about the space to the MCP server instructions.
- `tell.max_claim_length` is the most characters a claim can have, from 500 to 5,000 ([08-operations.md](08-operations.md#validation)).
- `tell.vacuum_action` decides what happens to vacuumed sources once they're distilled: `rules`, the default, lets the space's approval rules decide, and `review` makes them all wait for a person ([09-review.md](09-review.md)).
- `tell.uncollected` decides what happens to the claims that came only from files the vacuum's list no longer has: `remove`, the default, or `keep` ([11-vacuum.md](11-vacuum.md)).
- `tell.deleted` decides what happens to the claims whose lines a person deletes from their own files: `remove`, the default, or `keep` ([09-review.md](09-review.md#what-a-person-takes-out)).
- `check` controls checking related claims against each other ([13-index-lint.md](13-index-lint.md#checks)): whether it's on, the most changes opened at a time, and how alike two claims must be, from 0.5 to 1.
- `defrag` controls gathering, merging, and organizing claims ([13-index-lint.md](13-index-lint.md#defrag)). `enabled` lets it run on its own, and `every` is the least time between two runs, in hours, days, or weeks. `limit` is the most changes each stage of a run opens, `similar` how alike two claims must be to be looked at together (from 0.5 to 1), and `page_size` how many claims a page can have before it's organized into subpages.
- `lint.old_after` is how long a change can stay open before lint lists it ([13-index-lint.md](13-index-lint.md)).
- `channels` sets the trust each channel's sources get ([06-sources.md](06-sources.md)).

## Models

`/data/models.yaml`, next to `config.yaml`, names the models that `knowr distill --model NAME` can use, and the search models. knowr knows no model ecosystem: a model is an OpenAI-compatible API, a program, or a command-line tool that the host runner runs.

```yaml
version: 0
models:
  glimmer:
    adapter: openai
    url: http://host.docker.internal:11434/v1
    model: muse-glimmer-1.5:30b
    api_key_env: null        # the name of an environment variable that holds the key; never the key
    api_key_file: null       # or a file that holds the key, such as api.key; never the key itself
    max_tokens: 16384        # the output cap for each answer
    timeout: 600             # seconds to wait for each answer
    daily_limit: null        # the most requests knowr distill --watch sends it in a day
    settings:                # fields added to each request
      temperature: 0
      reasoning_effort: none
      keep_alive: 0
  my-model:
    adapter: command
    command: [/usr/local/bin/my-model]
  sonnet:
    adapter: claude-code     # one of the runner's adapters
    model: claude-sonnet-5-6
    timeout: 900
    daily_limit: 200
  multilingual:
    adapter: embeddings      # a search model
    url: http://host.docker.internal:11434/v1
    model: my-embedding-model
    query_prefix: "query: "  # text the model expects before each search and claim
    passage_prefix: "passage: "
    cutoff: null             # how close a claim must be to be found; worked out by default
    notes_cutoff: null       # the same for notes on a prompt
runner:                      # optional: where the runner answers
  url: http://host.docker.internal:8766
```

- **`openai`:** posts to `<url>/chat/completions` with the model, the messages, `max_tokens`, JSON mode (`response_format: json_object`), and `settings`, which can't replace the model, the messages, or `stream`. An answer cut off at the cap is sent back as a problem.
- **`command`:** runs the program in the container with `{"messages": [...], "max_tokens": N}` on standard input, and takes its standard output as the answer. A program that exits with an error or runs past `timeout` fails the distill run.
- **`embeddings`:** a search model ([10-ask.md](10-ask.md#searching-by-meaning)). knowr posts to `<url>/embeddings` with the model, a list of texts as `input`, and `settings`. The entry also takes the key fields, `timeout` (default 30), the prefixes, and the cutoffs. It can't distill.
- **`built-in`:** the search model in the image. It's the adapter of the entry named `built-in`, which is there without being written, and takes only `description` and the cutoffs.
- **Any other name** is a command-line tool the host runner knows ([02-deploy.md](02-deploy.md#models-that-run-on-the-host-opt-in)). knowr posts to `/v1/chat/completions` at `runner.url` with the adapter, the model, and the messages, and the key in `runner.key`, next to `models.yaml`. The entry takes only `model`, `description`, `timeout` (default 900), and `daily_limit`. `POST /v1/check` with an adapter and a model says whether the runner allows them, and runs nothing.
- **What a model is sent** is the same for every one: the distill prompt ([08-operations.md](08-operations.md#distill-prompt-distill011)), then the operations schema, then the worksheet as JSON. For a defrag, it's the defrag prompt and the operations its worksheet can be answered with ([13-index-lint.md](13-index-lint.md#defrag)).
- **Tries:** knowr submits each answer and sends problems back until one passes or `max_submissions` is used up. An answer that isn't a JSON object is sent back without a submission, up to 3 times. One that stops at the cap has its lines split in two, each asked for on its own; only a single line is asked for again, more tersely. A change whose answers keep failing stays queued. Each retry sends the prompt with only the last answer and its problems, so the conversation stays within the model's context.
- **One at a time:** the CLI uses one model per run and distills changes one after another.
- **Size:** the default cap is 16384 tokens, enough for most batches of several sources. A local model's context must hold the prompt, the last answer on a retry, and the new answer: about 32K tokens with the default worksheet budget.
- **Keys:** `api_key_env` or `api_key_file`, not both. A relative `api_key_file` is from the folder `models.yaml` is in, so `api.key` is `/data/api.key` in the container. The file is read for each request, so a new key takes effect at once, and must hold one key on one line.
- **Daily limit:** `daily_limit` caps the requests `knowr distill --watch` sends a model in a day, for models that cost money or quota ([07-tell-distill.md](07-tell-distill.md#unattended-distilling)). Distilling by hand doesn't count against it.
- **The one that distills unattended** is `distill.model` in `/data/config.yaml`, not in `models.yaml`, which only lists what can be used. `knowr model use NAME` and the web UI set it: knowr replaces only that value, or adds the section at the end, and refuses if the rest of the file would change. A name `models.yaml` doesn't have, or a model the watcher can't use, is refused.
- **What a hosted one is sent** is `distill.spaces` in the same file: the IDs of the only spaces it distills. `knowr model use NAME --space S` and the web UI set it with the model, and choosing a hosted one with none is refused. A switch to another model removes it. A model is hosted when a command-line tool on the host runs it, or its server isn't on this computer or its network: a private address, a name with no dot, or one that ends in `.local`, `.lan`, or `.home.arpa`. A new space isn't added, and whoever makes it is told. With none picked, nothing is distilled, and Health says so.
- **The one that searches** is `search.model` in `/data/config.yaml`, `built-in` by default, for every space. `search.enabled: false` turns searching by meaning off. `knowr model use --search NAME` and the web UI set the model after it has answered; one that can't is refused.
- `knowr model list` shows each model, which one distills, and whether its key's environment variable is set or its key file is there, never the key.

## Changing settings

The web UI's Configuration page and the admin routes behind it ([12-interfaces.md](12-interfaces.md)) edit these files in place. The files stay the source of truth, and anyone can edit them by hand.

- **What can change:** everything in a space's `config.yaml`, `approvals.yaml`, and `secrets.yaml`, and `timezone`, `distill.interval`, `search.enabled`, `sharing.mode`, `web_ui.sign_in_lasts`, `cli.sign_in_lasts`, `logs.keep`, `logs.debug`, and `logs.keep_debug` in the data folder's `config.yaml`; the models in `models.yaml`; and the space, folders, and times in the data folder's `vacuum.yaml` ([11-vacuum.md](11-vacuum.md#vacuum-file)). `runner.yaml`, the runner's address, `api_key_env`, and models that run a program are changed only in their files.
- **Only what changed is rewritten.** Comments and everything else stay as they are. The result has to pass the file's schema and differ only in the values that were sent, or nothing is written.
- **A space's settings are committed** to main as one commit, `knowr: change settings`, which lists each setting with its old and new value. A file with edits that aren't committed is refused.
- **Nothing is overwritten:** each request names the version it was shown, and a file that has changed since is refused.
- **A change that loosens a check** answers 409 with the reasons in `confirm`, and is made once it's sent again with `confirm: true`: less waiting for a person, longer sign-ins to the web UI or the command line, turning on the debug log, more trust for a channel, more personal data kept, a new exception, a changed or removed secret rule, a new label for your own instructions, a higher daily limit for a model whose text may leave the computer, text or a key going to another address, or sharing what was held back ([16-sharing.md](16-sharing.md#when-a-page-changes)).
- **The models that distill and search** can't be removed until another one is chosen. A model can't change from one use to the other.

## Formats

- knowr's own files (config, approvals, secret rules, vacuum files, and eval cases) and page frontmatter use YAML.
- Envelopes, worksheets, operations, and receipts are JSON, because MCP and HTTP carry JSON.
- Nothing anyone edits is TOML. The only exceptions are uv's own `pyproject.toml` and `uv.lock`.
- **Reading YAML:** knowr loads YAML into plain data only (no tags or objects) and with no implicit typing. Every value stays a string until the file's schema converts it, so `no`, `01:00`, and `2026-12-12` aren't turned into a boolean, a number, or a date. Each file is validated against its schema, and errors name the file, key, and line.

## Pages

Frontmatter is optional, and knowr reads only the fields below:

```yaml
---
title: SSH
owner: alice
stale_after: 365d
keywords: [cryptography, remote access]
---
```

| Field | Default | Notes |
|---|---|---|
| `title` | First `#` heading, else the file name | |
| `owner` | none | Shown in review. |
| `stale_after` | From the approval rules, by kind | Duration: `30d`, `12w`, or `1y`. |
| `keywords` | none | Search terms the page's text may not contain, such as broader topics and synonyms. Indexed with extra weight and shown in the topic map. At most 8, each at most 40 characters. The web UI can change them, and leaves the rest of the page as it is. |

Other frontmatter fields are kept as they are and ignored.

- Page identity is its path, relative to the space root. A renamed page is a new page, but its claims keep their IDs, and with them their history and the dates they were recorded.
- **A page's kind is its folder:** `pages/policy/`, `pages/procedure/`, `pages/status/`, or `pages/reference/`. Nothing in the page repeats it, so moving a page to another of these folders changes its kind. Topic folders go inside, such as `pages/reference/health/`.
- **One page per subject:** a `reference` page holds everything about its subject, such as a project, a device, or a person. Its top sections `Rules`, `Steps`, and `Status`, in any case, count as `policy`, `procedure`, and `status`: for how long their claims stay fresh, for the approval rules, and, for `Rules`, for the standing rules of sessions in that project ([10-ask.md](10-ask.md)). A `policy` page is for rules that apply everywhere.
- **Subpages:** a page in the folder named for another page beside it is its subpage, as `pages/reference/boat/repairs.md` is of `pages/reference/boat.md`, its main page. Together they're one subject. The main page has the overview, rules, steps, and status, and each subpage one topic. A defrag makes them when a page gets big ([13-index-lint.md](13-index-lint.md#defrag)). A folder with no page beside it only groups pages.
- **Archived pages:** a page whose claims are all archived is archived itself ([09-review.md](09-review.md#archiving)).
- A page anywhere else in the repo, such as an existing `docs/` folder, is read as `reference`.
- knowr puts each new page in its kind's folder ([08-operations.md](08-operations.md)). Claims can be added to any existing page.
- Sections are addressed by heading text, joined with ` > ` for nesting (`Keys > Rotation`). An ambiguous heading path fails validation.

