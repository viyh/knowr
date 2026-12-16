# knowr

knowr keeps the context your agents need (facts, decisions, preferences, procedures, and status) in one place that any agent can search and add to. It runs as one Docker container, stores everything as Markdown in git, and needs no model or API key.

- **Push anything.** An agent or a person sends a sentence or a whole doc with `tell`. It's searchable at once.
- **Ask in plain words.** `ask` returns a short briefing with sources, sized to a token budget. With no query, it returns a map of everything the space covers.
- **Interpret later.** `digest` turns pending inputs into claims on pages, checking for conflicts and holding risky changes for review.
- **Keep what you have.** The vacuum copies in existing memories, such as Claude Code's, without touching the originals.

> **Status: pre-release.** The design is done ([spec v0.2](spec/README.md)), and milestones M1 to M4 are built: storing and asking, digesting with a model you choose, review, policy, lint, and unattended digests, with any CLI on the host as a backend, starting with `claude`. Teams come next. See the [roadmap](#roadmap).

**Contents:** [Quickstart](#quickstart) · [Usage](#usage) · [Build](#build) · [Details](#details): [How it works](#how-it-works) · [Commands](#commands) · [Settings](#settings) · [Digesting](#digesting-with-a-local-model) · [The vacuum](#pulling-in-memories-the-vacuum) · [Claude Code hooks](#claude-code-hooks) · [Network access](#network-access-and-tokens) · [Security](#security) · [Teams](#teams) · [Removing knowr](#removing-knowr) · [Roadmap](#roadmap) · [Repository](#repository) · [Development](#development)

## Quickstart

You need Docker: Docker Desktop, Colima, or Docker Engine. The image is on Docker Hub, for amd64 and arm64.

```bash
docker run -d --name knowr viyh/knowr
```

That's a working instance: one space, nothing listening outside the container, and no password or token to set up.

**Keep your data in a folder.** Without `-v`, it lives in a Docker volume that `docker rm -v knowr` deletes. A folder keeps it as Markdown in git, which you can read and back up:

```bash
docker run -d --name knowr -v ~/knowr:/data viyh/knowr
```

**Set your time zone.** A container can't see your computer's time zone, so dates are in UTC until you name one. knowr creates `config.yaml` in the data folder on first start; set it there, then `docker restart knowr`:

```yaml
version: 0
timezone: America/Los_Angeles
```

Or pass it on the run command, where it wins over the file:

```bash
docker run -d --name knowr -e TZ=America/Los_Angeles -v ~/knowr:/data viyh/knowr
```

## Usage

**Connect Claude Code.** `--scope user` makes knowr available in every project. Any MCP client that starts stdio servers connects the same way.

```bash
claude mcp add --scope user knowr -- docker exec -i knowr knowr mcp
```

**Use it in Claude Code.** Claude calls `ask` before working on a topic and `tell` when it learns something worth keeping. You can ask for either in your own words:

```
> Remember that the build box uses mlkem768x25519-sha256 for SSH key exchange.
> Which key exchange does the build box use?
```

The second question gets its answer from knowr in any later session, in any project.

**Use it from a shell.**

```bash
echo "The build box uses mlkem768x25519-sha256 for SSH key exchange." | docker exec -i knowr knowr tell -
docker exec knowr knowr ask "ssh key exchange"
docker exec knowr knowr ask
```

The last command, with no query, prints a map of everything in the space. In a checkout of this repo, `./scripts/knowr` does the same with less typing: `./scripts/knowr ask "ssh key exchange"`.

**Bring in Claude Code's memories.** This doesn't happen on its own: knowr stores only what it's sent. The vacuum is a second container, started by a script in this repo, that mounts only Claude Code's memory folders, read-only, and copies them in. A dry run lists what it would read and stores nothing. `--watch` keeps it running, restarting with Docker, so a memory an agent writes reaches knowr a few minutes later.

```bash
git clone https://github.com/viyh/knowr.git && cd knowr
./scripts/knowr-vacuum claude-code --dry-run
./scripts/knowr-vacuum claude-code --watch
```

Inputs are searchable as soon as they arrive. To turn them into claims on pages, ask Claude Code to digest them, or let a [local model](#digesting-with-a-local-model) do it unattended. For knowr's notes in every prompt, add the [Claude Code hooks](#claude-code-hooks).

## Build

The image on Docker Hub is built from `main` by the `image` workflow, on native amd64 and arm64 runners. To build it yourself, from a checkout of this repo:

```bash
git clone https://github.com/viyh/knowr.git
cd knowr
docker build -t knowr .
```

Then use `knowr` in place of `viyh/knowr`.

## Details

Everything below is reference: how knowr works, its commands and settings, and the optional pieces.

### How it works

#### The pieces

```mermaid
---
config:
  theme: base
  fontFamily: -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif
  flowchart:
    nodeSpacing: 28
    rankSpacing: 48
    padding: 12
  themeCSS: >-
    .labelBkg { background: #5f6b80 !important; padding: 3px 9px; border-radius: 6px; }
    .edgeLabel, .edgeLabel p, .edgeLabel span { background: transparent !important; }
    .labelBkg:has(.edgeLabel:empty) { display: none !important; }
  themeVariables:
    fontSize: 15px
    primaryColor: "#3b4a73"
    primaryTextColor: "#f8fafc"
    primaryBorderColor: "#3b4a73"
    lineColor: "#8b95a8"
    clusterBkg: "#8b95a814"
    clusterBorder: "#8b95a866"
    titleColor: "#7b8598"
---
flowchart LR
  subgraph clients["Clients"]
    agent("Claude Code or<br/>any MCP client")
    cli("knowr CLI")
    vac("Vacuum container<br/>read-only mounts")
    net("Remote clients<br/>and scripts")
  end
  subgraph box["knowr container"]
    sock("Unix socket<br/>no token")
    port("Port 8765<br/>token required")
    api("One HTTP API:<br/>ask, tell, digest")
    intake("Intake:<br/>size, secrets, duplicates")
    index[("DuckDB index<br/>rebuilt from git")]
  end
  data[("/data: spaces as<br/>Markdown in git")]

  agent -->|"stdio MCP<br/>via docker exec"| sock
  cli -->|"docker exec"| sock
  vac -->|"shared socket"| sock
  net -->|"bearer token"| port
  sock --> api
  port --> api
  api --> intake
  intake --> data
  data --> index
  index --> api

  classDef client fill:#4a5568,stroke:#4a5568,color:#f8fafc
  classDef store fill:#0e7c86,stroke:#0e7c86,color:#f8fafc
  class agent,cli,vac,net client
  class index,data store

```

- **One container, one process, one data folder.** No database server, no queue, and no microservices.
- **Two ways in.** The Unix socket needs no token, because anything that can run `docker exec` already administers the instance. The HTTP port is off by default; when you publish it, every request needs a token.
- **Git is the source of truth.** Each space is a git repo of Markdown pages and raw inputs. The DuckDB index is a cache: delete it, and knowr rebuilds it from git.
- **No model inside.** Search is full-text (BM25). Interpreting inputs is done by the calling agent, or by a model backend you name, guided by a worksheet, and knowr validates and applies what it proposes.

#### What happens to an input

```mermaid
---
config:
  theme: base
  fontFamily: -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif
  sequence:
    mirrorActors: false
  themeCSS: >-
    rect.actor, rect.note { rx: 6px; ry: 6px; }
  themeVariables:
    fontSize: 15px
    actorBkg: "#3b4a73"
    actorBorder: "#3b4a73"
    actorTextColor: "#f8fafc"
    actorLineColor: "#8b95a8"
    signalColor: "#8b95a8"
    signalTextColor: "#6b7488"
    noteBkgColor: "#5f6b80"
    noteBorderColor: "#5f6b80"
    noteTextColor: "#f8fafc"
    sequenceNumberColor: "#f8fafc"
---
sequenceDiagram
  autonumber
  participant A as Agent or person
  participant K as knowr
  participant G as Space (git)
  A->>K: tell(text)
  Note right of K: size limit, secret scan,<br/>duplicate check
  K->>G: raw file and envelope, on a new proposal branch
  K-->>A: receipt, status pending
  Note over K,G: Searchable at once, labeled unreviewed
  A->>K: digest() (M2)
  K-->>A: worksheet: the input, related pages and claims
  A->>K: digest(worksheet, operations)
  Note right of K: validate, then apply policy
  K->>G: one commit: merged, or held for review

```

1. **Push.** `tell` rejects anything that looks like a secret ([Kingfisher](https://github.com/mongodb/kingfisher)'s rules, run offline), then stores the input byte for byte under `raw/`, with a JSON envelope saying where it came from. The receipt comes back at once.
2. **Search.** From then on, `ask` returns matching lines from the input under "Unreviewed inputs". This works with no model and no review, so knowr is useful from the first `tell`.
3. **Interpret (M2).** Whenever it suits, any agent calls `digest` and gets a worksheet: the input with line numbers, plus related pages and claims. It fills in operations, such as `add_claim` or `supersede_claim`, and knowr validates them against the space as the agent saw it.
4. **Policy and review.** Each space's policy decides what merges on its own and what waits for a person:

```mermaid
---
config:
  theme: base
  fontFamily: -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif
  themeCSS: >-
    .labelBkg { background: #5f6b80 !important; padding: 3px 9px; border-radius: 6px; }
    .edgeLabel, .edgeLabel p, .edgeLabel span { background: transparent !important; }
  themeVariables:
    fontSize: 15px
    primaryColor: "#3b4a73"
    primaryTextColor: "#f8fafc"
    primaryBorderColor: "#3b4a73"
    lineColor: "#8b95a8"
    transitionLabelColor: "#f8fafc"
---
stateDiagram-v2
  direction LR
  [*] --> pending: tell or vacuum
  pending --> merged: digest, and policy allows it
  pending --> held: digest, and policy holds it
  held --> merged: a person accepts
  held --> rejected: a person rejects
  pending --> rejected: a person rejects, or a newer version arrives
  merged --> reverted: a person reverts

```

By default nearly everything merges: `knowr recent` lists what merged, and `knowr revert` undoes a mistake. Changes that contradict a reviewed claim, flag a conflict, bring in an older fact late, or skip lines that read as instructions to an agent are held for a person; lines skipped from your own CLAUDE.md, rules, and agent memories merge with a note instead. Accepting a proposal makes its claims `reviewed`, so a later edit to the same memory that changes them waits for you too. Each hold, and each kind of page, can be switched in `policy.yaml`. Review happens only in the CLI, in an interactive terminal, so an agent can't approve its own changes by accident.

#### Spaces, pages, and claims

A space is a git repo you can read, edit, and back up like any other:

```
~/knowr/
  config.yaml          settings, such as the time zone
  tokens.yaml          hashed network tokens
  spaces/
    me/                the default space
      .knowr/          config.yaml, policy.yaml, and optional secret rules
      raw/2026/12/     every input, unchanged, with a JSON envelope
      pages/ssh.md     Markdown pages, with optional frontmatter
```

Pages are plain Markdown, and knowr never edits the prose people write. It adds, replaces, and removes **claims**: single-line list items whose footnote cites a source.

```markdown
## Key exchange

- The build box uses mlkem768x25519-sha256 for key exchange.[^kq7m2xa]

[^kq7m2xa]: raw/2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md#L1-2 | from 2026-12-12 | supersedes kp2r8tc: changed after the host key rotation
```

Each claim has a strength: `reviewed` (a person approved it), `agent`, or `imported` (from the vacuum). When a fact changes, the new claim supersedes the old one, and git keeps the history. You can also edit pages directly with any editor and commit; knowr picks the changes up.

#### Finding things: ask and the topic map

`ask` ranks claims, page text, titles, headings, and keywords, groups the results by page, and stops at a token budget:

```
ask "build box key exchange" (budget 2000, used 310)

## pages/ssh.md: SSH (knowledge)
### Key exchange
- The build box uses mlkem768x25519-sha256 for key exchange. [kq7m2xa, agent, from 2026-12-12]

## Unreviewed inputs
- raw/2026/12/2026-12-10-memory-ssh-key-pq-5b0e7f21.md (claude-code auto-memory, pending, received 2026-12-10), lines 3-4: "... / ..."

More: pages/hosts.md (2 matches)
```

An agent that knows nothing about a space can call `ask` with no query to get its **topic map**: its folders, pages, and sections, with claim counts, dates, and keywords, then its unreviewed inputs, newest first, one line each. Keywords come from each page's frontmatter and from the words most particular to it, so a broad query such as "key algorithms cryptography signatures" lands on the right pages. The map is on by default; set `map.enabled: false` in a space's `.knowr/config.yaml` to turn it off.

### Commands

Run these with the host script `./scripts/knowr`, or inside the container with `docker exec -it knowr knowr`. MCP clients get `ask`, `tell`, and `digest` as tools.

| Command | Does | From |
|---|---|---|
| `knowr ask [QUERY] [--map] [--page P] [--budget N] [--as-of DATE]` | Search, fetch a page or raw input, or show the topic map; with `--as-of`, the claims as they stood on a date | M1, M2 |
| `knowr tell [FILE\|-] [--note TEXT]` | Push an input and print its receipt | M1 |
| `knowr token create\|list\|revoke\|generate` | Manage network tokens | M1 |
| `knowr mcp` | MCP over stdio, for local clients | M1 |
| `knowr hook claude-code` | Print context for a Claude Code hook: the topic map at session start, and the notes that match each prompt | M1 |
| `knowr space list` | List spaces and their descriptions | M1 |
| `knowr index --rebuild` | Rebuild the index from git | M1 |
| `knowr schema NAME` | Print a JSON Schema (`envelope`, `operations`, `receipt`, `vacuum`, or `worksheet`), or `instructions`, the interpretation guide | M1 |
| `knowr digest [--proposal ID]` | Print a worksheet, or submit operations with `--worksheet ID --ops FILE` | M2 |
| `knowr digest --model NAME [--proposal ID \| --all]` | Digest pending proposals with a model backend from `models.yaml` | M2 |
| `knowr model list` | List the model backends in `models.yaml` | M2 |
| `knowr review [--as NAME]` | Accept, reject, or send back pending and held proposals, in an interactive terminal | M2 |
| `knowr recent [--since 7d]` | List what merged lately, with counts and anything worth a look | M4 |
| `knowr show PROPOSAL` | Show one proposal, open or merged, as review does | M4 |
| `knowr revert PROPOSAL --reason TEXT` | Undo a merged proposal in a new commit; `--redo` digests its input again | M4 |
| `knowr recheck [--dry-run]` | Decide held proposals again after the policy changes, merging what now passes | M4 |
| `knowr lint` | Check for stale claims, missing or ungrounded sources, duplicates, broken links, and old proposals | M3 |

Commands that work on a space take `--space S`; the default is `me`. The full list is in [spec/12-interfaces.md](spec/12-interfaces.md).

### Settings

`config.yaml` in the data folder holds settings for the whole instance, and knowr creates it on first start. For now it has one:

- **`timezone`:** the time zone for the dates and times knowr records and shows, such as when an input arrived and when a claim was made. knowr uses the first of: `TZ` on the run command, `timezone` in this file, your computer's zone if you mount it (`-v /etc/localtime:/etc/localtime:ro`, which works under Colima and on Linux), and UTC. It logs the zone it uses when it starts (`docker logs knowr`), and the vacuum and digest watchers take it from knowr.

A setting knowr can't use stops the start, and the log names the file and the problem. Each space has its own settings in `.knowr/config.yaml` (the search budget, the topic map, and how vacuumed inputs are handled) and `.knowr/policy.yaml` (what merges on its own and what waits for review). The data folder also holds `models.yaml`, for [model backends](#digesting-with-a-local-model), and `tokens.yaml`, for [network tokens](#network-access-and-tokens).

### Digesting with a local model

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

The container reaches the Mac at `host.docker.internal`. Docker Desktop and Colima provide that name; with Docker Engine on Linux, add `--add-host=host.docker.internal:host-gateway` to knowr's run command (the watcher below adds it to its own container). Any OpenAI-compatible server works the same way (LM Studio, llama.cpp, vLLM, or a hosted API, whose key goes in an environment variable named by `api_key_env` or a file named by `api_key_file`), and so does any program that reads the prompt on standard input (`adapter: command`). Everything a backend digests stays on the Mac only if the backend does. [spec/04-store.md](spec/04-store.md#model-backends) has the details.

#### A CLI on the Mac: the runner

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

#### Digesting unattended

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

### Pulling in memories: the vacuum

The vacuum copies existing memories and docs into a space. It runs in its own short-lived container, which sees only what it's allowed to read:

```mermaid
---
config:
  theme: base
  fontFamily: -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif
  flowchart:
    nodeSpacing: 28
    rankSpacing: 48
    padding: 12
  themeCSS: >-
    .labelBkg { background: #5f6b80 !important; padding: 3px 9px; border-radius: 6px; }
    .edgeLabel, .edgeLabel p, .edgeLabel span { background: transparent !important; }
    .labelBkg:has(.edgeLabel:empty) { display: none !important; }
  themeVariables:
    fontSize: 15px
    primaryColor: "#3b4a73"
    primaryTextColor: "#f8fafc"
    primaryBorderColor: "#3b4a73"
    lineColor: "#8b95a8"
    clusterBkg: "#8b95a814"
    clusterBorder: "#8b95a866"
    titleColor: "#7b8598"
---
flowchart LR
  subgraph home["~/.claude on your machine"]
    claudemd("CLAUDE.md")
    rules("rules/")
    mem("projects/*/memory/")
    subgraph never["Never mounted"]
      other("settings, credentials,<br/>transcripts, skills, plugins")
    end
  end
  subgraph vac["Vacuum container, no network"]
    src("/sources/claude-code<br/>read-only")
  end
  claudemd -->|"read-only mount"| src
  rules -->|"read-only mount"| src
  mem -->|"read-only mount"| src
  src -->|"batches, over the socket"| knowr("knowr")

  classDef muted fill:#8b95a833,stroke:#8b95a866,color:#7b8598,stroke-dasharray:4 3
  class other muted

```

- **Narrow mounts.** `knowr-vacuum` mounts only the files and folders on the allowlist, each read-only. Everything else in `~/.claude` doesn't exist inside the container. The container also has no network.
- **Nothing changes at the source.** Inputs are copies; removing knowr leaves your memories as they were.
- **Only changes are sent.** Re-running sends new and changed files, compared by SHA-256. With `--watch`, it checks every minute and sends a file once it has been unchanged for five minutes, so a memory edited several times in one session arrives once.
- **Deleted files stop showing.** A memory deleted at the source is recorded as deleted, so `ask` and the hooks stop showing it. The record merges on its own, with no digest. Its earlier versions stay in git, readable by path.
- **Secrets stay out.** A file that holds a secret is refused and named in the summary with the rule and line; the rest of its batch is stored.
- **Digested on its own.** Vacuumed inputs are searchable at once, and claims made from them merge as your policy decides; set `vacuum_action: review` to hold them all for a person. Only the newest waiting version of a file is digested.

Other folders, such as a notes directory, go in a `vacuum.yaml` sources file, passed with `--sources`. To push to knowr on another machine, add `--remote https://... --token-file FILE` with a `write` token. Details are in [spec/11-vacuum.md](spec/11-vacuum.md). Presets for agy and Codex come later.

### Claude Code hooks

Claude Code calls `ask` when it decides to. Its hooks make that automatic: each session starts with knowr's topic map, and each prompt gets the notes that match it. A note matches when it contains at least two of your prompt's words (`--min-terms`), as written: there are no synonyms, so a question in other words may need `ask`, which Claude calls through MCP. Nothing is added when nothing matches, and if knowr isn't running, your prompt goes through as usual. Try it for one session, with knowr's tools as well, from any folder, without changing your settings:

```bash
claude --settings ~/knowr-repo/scripts/claude-code-hooks.json --mcp-config ~/knowr-repo/scripts/claude-code-mcp.json
```

Replace `~/knowr-repo` with where this repo is. To keep the hooks, copy the `hooks` block from that file into `~/.claude/settings.json`; `claude mcp add` in [Usage](#usage) keeps the tools.

### Network access and tokens

Local clients need no secrets. For anything that can't run `docker exec`, publish the port on loopback and give each client its own token:

```bash
docker run -d --name knowr -p 127.0.0.1:8765:8765 -v ~/knowr:/data viyh/knowr
docker exec -it knowr knowr token create claude-desktop --space me --scope write
```

```mermaid
---
config:
  theme: base
  fontFamily: -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif
  flowchart:
    nodeSpacing: 28
    rankSpacing: 48
    padding: 12
  themeCSS: >-
    .labelBkg { background: #5f6b80 !important; padding: 3px 9px; border-radius: 6px; }
    .edgeLabel, .edgeLabel p, .edgeLabel span { background: transparent !important; }
    .labelBkg:has(.edgeLabel:empty) { display: none !important; }
  themeVariables:
    fontSize: 15px
    primaryColor: "#3b4a73"
    primaryTextColor: "#f8fafc"
    primaryBorderColor: "#3b4a73"
    lineColor: "#8b95a8"
    clusterBkg: "#8b95a814"
    clusterBorder: "#8b95a866"
    titleColor: "#7b8598"
---
flowchart LR
  admin("Anything that can<br/>run docker exec") -->|"Unix socket, no token"| api("knowr API")
  local("Clients on<br/>this machine") -->|"127.0.0.1:8765, token"| api
  remote("Other machines") -->|"TLS 1.3"| proxy("TLS proxy")
  proxy -->|"token"| api

  classDef client fill:#4a5568,stroke:#4a5568,color:#f8fafc
  class admin,local,remote client

```

- **Tokens** start with `knowr_`, are shown once, and are stored only as hashes. `read` tokens can `ask`; `write` tokens can also `tell` and `digest`. List and revoke them with `knowr token list` and `knowr token revoke NAME`.
- **Keep tokens in a secret store,** such as the macOS Keychain or a Docker secret, never in command lines or config files.
- **Always publish on `127.0.0.1`.** Without the address, Docker publishes the port on every interface, your network included. Anything beyond loopback goes through a TLS 1.3 proxy.
- **Host and Origin checks** on every request block browser-based attacks such as DNS rebinding.

### Security

- **Nothing to lock down after install.** There's no default password, no anonymous network access, and no setting that turns authentication off.
- **Secrets are refused at the door.** Intake rejects anything that looks like a password, key, or token before storing anything, and the error names the rule and line, never the value.
- **Non-destructive.** Sources are mounted read-only and copied in, and knowr writes only to its own data folder.
- **Quiet logs.** Logs record token names, request types, and decisions, never token values or input text.
- **Encryption at rest** is the storage layer's job: FileVault, LUKS, or an encrypted volume.

Details are in [spec/03-security.md](spec/03-security.md).

### Teams

The same image runs under Docker Compose or Kubernetes: `/data` on a persistent volume, the port behind your TLS ingress, and `knowr` commands through `kubectl exec`. A first token can come from a mounted secret, so no one has to exec in. Group spaces, sharing between spaces, and review by separate identities arrive in M5.

### Removing knowr

```bash
claude mcp remove --scope user knowr
docker rm -f knowr-vacuum knowr-digest
docker rm -f -v knowr
```

The second line removes the vacuum and digest watchers, if you started them. `-v` removes the container's own volumes: its socket folder, its index cache, and your data if you started knowr without `-v ~/knowr:/data`. With the folder, your spaces stay in `~/knowr`, as git repos, until you delete it. Nothing outside it was ever changed.

### Roadmap

| Milestone | Adds | Status |
|---|---|---|
| M0 | The design: spec, eval set, and schemas | Done |
| M1 | Store, `tell`, `ask` and the topic map, the socket, CLI, HTTP with tokens, MCP over stdio, the vacuum, and the image | Done |
| M2 | `digest`: worksheets, operations, validation, review, `as_of`, and model backends | Done |
| M3 | Policy and lint | Done, except `knowr lint --worksheet` |
| M4 | Unattended digests, and CLIs on the host (`claude` first; agy deferred) as backends knowr calls itself | Done |
| M5 | Teams: group spaces, sharing, separate reviewers, and MCP over HTTP | Planned |

### Repository

| Path | Holds |
|---|---|
| [src/knowr/](src/knowr/) | The service and the CLI |
| [knowr-mcp/](knowr-mcp/) | The MCP adapter, a separate package |
| [scripts/](scripts/) | Host scripts: `knowr`, `knowr-vacuum`, `knowr-runner`, `knowr-digest`, and `dev`, and `claude-code-hooks.json` and `claude-code-mcp.json` for trying knowr in Claude Code |
| [tests/](tests/) | Tests for the core and the host scripts |
| [spec/](spec/README.md) | The design, one topic per file. Where the code and the spec differ, the spec wins. |
| [plans/](plans/) | Milestone plans, starting with [M1](plans/m1.md) |
| [src/knowr/schemas/](src/knowr/schemas/) | JSON Schemas for knowr's files and contracts |
| [eval/](eval/) | Eval cases and fixtures |
| [NOTES.md](NOTES.md) | The research and reasoning behind the design |

### Development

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
