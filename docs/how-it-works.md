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
    sock("Unix socket<br/>administration too")
    port("Port 8765<br/>agents and scripts")
    ui("Web UI<br/>port 8767")
    api("One HTTP API:<br/>ask, tell, distill")
    intake("Intake:<br/>size, secrets, duplicates")
    index[("DuckDB index<br/>rebuilt from git")]
  end
  data[("/data: spaces as<br/>Markdown in git")]

  agent -->|"token"| port
  cli -->|"sign-in"| sock
  vac -->|"token"| sock
  net -->|"token"| port
  browser -->|"sign-in"| ui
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
- **Local by default.** The installer opens both ports on this computer only: one for agents and scripts, and one for the [web UI](using-knowr.md#the-web-ui).
- **Everything says who it is.** A person signs in with a username and password. Each program is a [client](connecting-agents.md#each-agents-id-and-token) with a token of its own, belongs to a user, and may do only what it was given. knowr checks both on every request.
- **Every part reports in.** The vacuum, the models that distill, and MCP sessions tell knowr how they're doing through the same socket, and the web UI's Health page shows it live. Nothing needs access to Docker.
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
  K-->>A: receipt, status queued
  Note over K,G: Searchable at once, labeled queued
  A->>K: distill()
  K-->>A: worksheet: the source, related pages and claims
  A->>K: distill(worksheet, operations)
  Note right of K: validate, then apply the approval rules
  K->>G: one commit: applied, or waiting for review

```

1. **Push.** `tell` refuses secrets it recognizes ([Kingfisher](https://github.com/mongodb/kingfisher)'s rules, run offline), then stores the source byte for byte under `raw/`, with a JSON envelope saying where it came from. The receipt comes back at once.
2. **Search.** From then on, `ask` returns matching lines from the source under "Queued sources". This works with no model and no review, so knowr is useful from the first `tell`.
3. **Interpret.** Whenever it suits, any agent calls `distill` and gets a worksheet: the source with line numbers, plus related pages and claims. It fills in operations, such as `add_claim` or `replace_claim`, and knowr validates them against the space as the agent saw it.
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
  [*] --> queued: tell or vacuum
  queued --> applied: distill, and approval rules allow it
  queued --> waiting: distill, and it needs a person
  waiting --> applied: a person approves
  waiting --> rejected: a person rejects
  queued --> rejected: a person rejects, or a newer version arrives
  applied --> undone: a person undoes

```

**What waits for you.** By default, only two things: a rule from a [project's own files](vacuum.md#project-files) that would reach other projects, and merged claims that [leave out some of their words](defrag.md#whats-kept). [Approvals](reference.md#approvals) can make more of them wait. Anything waiting applies on its own after a day, except those project rules.

**The rest settles itself:**

- **What you write wins** over what an agent noted, and the newer of two things you wrote wins over the older.
- **Rules** change only by what you write, and what agents you [let set rules](connecting-agents.md#what-a-client-may-do) say.
- **What you delete** from your own files goes from knowr too.
- **A contradiction** between agents' notes keeps both claims, marked as disputed, and after a day the newer one stays.
- **An older fact** that arrives late is kept as history, and an older file doesn't overwrite a claim from a newer one.
- **Lines that tell an agent what to do** are skipped with a note, unless they're your own rules.

**Nothing is final.** `knowr recent` lists what applied, and `knowr undo` undoes it, claims it replaced or removed included.

**Only people review.** That happens in the web UI or an interactive terminal, never over MCP or the network API, so an agent can't approve its own changes by accident.

## Keeping it current

When a claim is new, knowr checks it against the claims closest to it in meaning, wherever they are, and updates or removes the ones it makes outdated. So a change to one line in your CLAUDE.md also reaches what your agents noted about it. Agents often add to their notes without taking out what's over, so knowr also checks an agent's notes in one file against each other when they're from different days.

Once a day, a [defrag](defrag.md) gathers what's about one subject, merges claims that say the same, and organizes big pages.

`knowr lint` checks the space: stale claims, claims whose source file has since changed or been deleted, sources that are missing or don't back their claim, duplicates, broken links, and old changes. `knowr lint --worksheet` turns the findings that need judgment into queued changes, which a distill run resolves like any other: a claim gets new sources where the newest version of its file still says it, is replaced where it says something new, is removed where it was wrong, and gets an end date (`until`) where it was true and has ended. A claim with an end date is kept as history, and lint leaves it alone.

## Spaces, pages, and claims

A space is a git repo you can read, edit, and back up like any other:

```
~/knowr/spaces/me/     the first space
  .knowr/              its ID, config.yaml, approvals.yaml, and optional secret rules
  raw/2026/12/         every source, unchanged, with a JSON envelope
  pages/               Markdown pages, in a folder for each kind:
    reference/         one page per subject: a project, a device, a person,
                       with a folder of subpages beside it when it's big
    policy/            rules and preferences that apply everywhere
    procedure/         steps that belong to no one subject
    status/            what's true now, for no one subject
```

The [rest of the data folder](reference.md#the-data-folder) holds knowr's own settings.

A subject's page holds everything about it, with its own rules, steps, and current state in the sections `Rules`, `Steps`, and `Status`. Agents working in a project get that page's rules at the start of each session, along with the policy pages.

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

## Queued sources
- raw/2026/12/2026-12-10-memory-dev-setup-5b0e7f21.md (claude-code auto-memory, queued, received 2026-12-10), lines 3-4: "... / ..."

More: pages/reference/projects.md (2 matches)
```

An agent that knows nothing about a space can call `ask` with no query to get its **standing rules**: in a project, that project's own rules, then what you wrote in your instruction files, then the other claims on its `policy` pages, within half the budget, and then its **topic map**: its folders, pages, and sections, with claim counts, dates, and keywords, then its queued sources, newest first, one line each. Keywords come from each page's frontmatter and from the words most particular to it, so a broad query such as "python tooling dependencies environments" lands on the right pages. The map is on by default; set `map.enabled: false` in a space's `.knowr/config.yaml` to turn it off.

## Words knowr uses

| Word | Means |
|---|---|
| **Source** | Text knowr was given: something you or an agent told it, or a file the vacuum collected. Kept as it arrived. |
| **Claim** | One statement knowr holds as true, with its sources and earlier versions |
| **Page** | Everything about one subject, made of claims |
| **Space** | A separate set of pages and sources, in its own git repo, with an ID that never changes and a name that can. The first is `me`. |
| **Distill** | A model or an agent turning sources into claims |
| **Worksheet** | What it's given: the source, with related pages and claims |
| **Operation** | One change to a page in its answer, such as adding or replacing a claim |
| **Change** | A source and its operations, which apply, wait, or are undone together |
| **Dispute** | Claims that contradict each other, until one side wins |
| **Archive** | Setting a claim or page aside, so searches and agents leave it out |
| **Defrag** | Gathering, merging, and organizing the claims that are there |
| **Vacuum** | What collects the memory files your agents keep |
| **Standing rules** | The claims on `policy` pages, and those from your own instruction files, which agents get at the start of each session. What an agent said, or keeps in its memory files, is one only if [you let it set rules](connecting-agents.md#what-a-client-may-do). |
