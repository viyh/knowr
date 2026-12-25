# How it works

## The pieces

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
    browser("Your browser")
  end
  subgraph box["knowr container"]
    sock("Unix socket<br/>no token")
    port("Port 8765<br/>token required")
    ui("Web UI<br/>port 8767")
    api("One HTTP API:<br/>ask, tell, process")
    intake("Intake:<br/>size, secrets, duplicates")
    index[("DuckDB index<br/>rebuilt from git")]
  end
  data[("/data: spaces as<br/>Markdown in git")]

  agent -->|"stdio MCP<br/>via docker exec"| sock
  cli -->|"docker exec"| sock
  vac -->|"shared socket"| sock
  net -->|"bearer token"| port
  browser -->|"one-time link"| ui
  ui --> sock
  sock --> api
  port --> api
  api --> intake
  intake --> data
  data --> index
  index --> api

  classDef client fill:#4a5568,stroke:#4a5568,color:#f8fafc
  classDef store fill:#0e7c86,stroke:#0e7c86,color:#f8fafc
  class agent,cli,vac,net,browser client
  class index,data store

```

- **One container, one data folder.** No database server and no queue. The service starts the MCP adapter, and the web UI when it's on, as child processes.
- **Local by default.** The Unix socket needs no token, because anything that can run `docker exec` already administers the instance. The HTTP port isn't published by default; when you publish it, every request needs a token. The [web UI](commands.md#web-ui) is off by default and has a port of its own, where a browser signs in with a one-time link.
- **Every part reports in.** The vacuum, the models that process, and MCP sessions tell knowr how they're doing through the same socket, and the web UI's Health page shows it live. Nothing needs access to Docker.
- **Git is the source of truth.** Each space is a git repo of Markdown pages and raw sources. The DuckDB index is a cache: delete it, and knowr rebuilds it from git.
- **Search runs inside, and interpreting doesn't.** Search is full-text (BM25), plus a small model in the image that finds claims [by meaning](search.md), on the CPU and with no network, unless you choose one that a server runs. Interpreting sources is done by the calling agent, or by a model backend you name, guided by a worksheet, and knowr checks and applies the answer.

## What happens to a source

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
  K->>G: raw file and envelope, on a new change branch
  K-->>A: receipt, status unprocessed
  Note over K,G: Searchable at once, labeled unprocessed
  A->>K: process()
  K-->>A: worksheet: the source, related pages and claims
  A->>K: process(worksheet, operations)
  Note right of K: validate, then apply the approval rules
  K->>G: one commit: applied, or waiting for review

```

1. **Push.** `tell` refuses secrets it recognizes ([Kingfisher](https://github.com/mongodb/kingfisher)'s rules, run offline), then stores the source byte for byte under `raw/`, with a JSON envelope saying where it came from. The receipt comes back at once.
2. **Search.** From then on, `ask` returns matching lines from the source under "Unprocessed sources". This works with no model and no review, so knowr is useful from the first `tell`.
3. **Interpret.** Whenever it suits, any agent calls `process` and gets a worksheet: the source with line numbers, plus related pages and claims. It fills in operations, such as `add_claim` or `replace_claim`, and knowr validates them against the space as the agent saw it.
4. **Approval rules and review.** Each space's approval rules decide what applies on its own and what waits for a person:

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
  [*] --> unprocessed: tell or vacuum
  unprocessed --> applied: process, and approval rules allow it
  unprocessed --> waiting: process, and it needs a person
  waiting --> applied: a person approves
  waiting --> rejected: a person rejects
  unprocessed --> rejected: a person rejects, or a newer version arrives
  applied --> undone: a person undoes

```

By default only one thing waits for you: a rule from a [project's own files](vacuum.md#project-files) that would go on a policy page. For the rest, `knowr recent` lists what applied, and `knowr undo` undoes a mistake. That includes replacing or removing claims you approved: knowr keeps its best current version on its own, and each removal is noted in `knowr recent`. Problems settle themselves. A contradiction keeps both claims, marked as disputed, until a third source or a day settles it (or, on a [team](teams.md), which is unstable, the member with the higher priority). An older fact arriving late is kept as history, an older file doesn't overwrite a claim from a newer one, and lines that read as instructions to an agent are skipped with a note. Each of these can be made to wait for a person instead in `approvals.yaml`, and anything waiting still resolves itself after a day (`apply_after`), except those project rules, which wait until you decide. Review happens in the CLI, in an interactive terminal, or in the [web UI](commands.md#web-ui), and never over MCP or the network API, so an agent can't approve its own changes by accident.

`knowr lint` checks the space: stale claims, claims whose source file has since changed or been deleted, sources that are missing or don't back their claim, duplicates, broken links, and old changes. `knowr lint --worksheet` turns the findings that need judgment into unprocessed changes, which a processing run resolves like any other: a claim gets new sources where the newest version of its file still says it, is replaced where it says something new, is removed where it was wrong or duplicates another, and gets an end date (`until`) where it was true and has ended. A claim with an end date is kept as history, and lint leaves it alone.

## Spaces, pages, and claims

A space is a git repo you can read, edit, and back up like any other:

```
~/knowr/
  config.yaml          settings, such as the time zone and the model that processes
  tokens.yaml          hashed network tokens
  vacuum.yaml          the folders the vacuum collects
  collected.yaml       that list as knowr last saw it, to notice what's no longer on it
  paused.yaml          which watchers and vacuum folders are paused, once you've paused one
  spaces/
    me/                the default space
      .knowr/          config.yaml, approvals.yaml, and optional secret rules
      raw/2026/12/     every source, unchanged, with a JSON envelope
      pages/           Markdown pages, in a folder for each kind:
        policy/        standing rules and preferences to follow
        procedure/     how to do something
        status/        what's true now and will change
        reference/     facts and decisions
```

Pages are plain Markdown, and knowr never edits the prose people write. It adds, replaces, and removes **claims**: single-line list items whose footnote cites a source.

```markdown
## Packages

- Always install Python packages with uv.[^kq7m2xa]

[^kq7m2xa]: raw/2026/12/2026-12-12-memory-python-tools-3f9a2c1d.md#L1 | from 2026-12-12 | replaces kp2r8tc: moved from pip to uv
```

Each claim has a strength: `reviewed` (a person approved it), `agent`, or `imported` (from the vacuum). When a fact changes, the new claim replaces the old one, and git keeps the history. A new claim may keep the parts of the old one that still hold; its footnote then lists their sources after `keeps`. You can also edit pages directly with any editor and commit; knowr picks the changes up.

## Finding things: ask and the topic map

`ask` ranks claims, page text, titles, headings, and keywords, leaves out weak matches, groups the results by page, and stops at a token budget. It ends with the query's words that nothing mentions:

```
ask "python packages" (budget 2000, used 310)

## pages/reference/python.md: Python (reference)
### Packages
- Always install Python packages with uv. [kq7m2xa, agent, from 2026-12-12]

## Unprocessed sources
- raw/2026/12/2026-12-10-memory-dev-setup-5b0e7f21.md (claude-code auto-memory, unprocessed, received 2026-12-10), lines 3-4: "... / ..."

More: pages/reference/projects.md (2 matches)
```

An agent that knows nothing about a space can call `ask` with no query to get its **standing rules**, the claims on its `policy` pages, within half the budget, and then its **topic map**: its folders, pages, and sections, with claim counts, dates, and keywords, then its unprocessed sources, newest first, one line each. Keywords come from each page's frontmatter and from the words most particular to it, so a broad query such as "python tooling dependencies environments" lands on the right pages. The map is on by default; set `map.enabled: false` in a space's `.knowr/config.yaml` to turn it off.
