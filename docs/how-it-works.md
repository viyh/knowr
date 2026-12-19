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

## What happens to an input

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

By default nothing waits for you: `knowr recent` lists what merged, and `knowr revert` undoes a mistake. That includes replacing or retracting claims you approved: knowr keeps its best current version on its own, and each retraction is noted in `knowr recent`. What used to wait settles itself. A contradiction keeps both claims, marked as disputed, until a third source or a day settles it (or, on a [team](teams.md), the member with the higher priority). An older fact arriving late is kept as history, and lines that read as instructions to an agent are skipped with a note. Each of these can be made to wait for a person instead in `policy.yaml`, and anything held still resolves itself after a day (`hold_expires`). Review happens only in the CLI, in an interactive terminal, so an agent can't approve its own changes by accident.

`knowr lint` checks the space: stale claims, claims whose source file has since changed or been deleted, sources that are missing or don't back their claim, duplicates, broken links, and old proposals. `knowr lint --worksheet` turns the findings that need judgment into pending proposals, which a digest resolves like any other: a claim gets new sources where the newest version of its file still says it, is replaced where it says something new, is retracted where it was wrong or duplicates another, and gets an end date (`until`) where it was true and has ended. A claim with an end date is kept as history, and lint leaves it alone.

## Spaces, pages, and claims

A space is a git repo you can read, edit, and back up like any other:

```
~/knowr/
  config.yaml          settings, such as the time zone
  tokens.yaml          hashed network tokens
  spaces/
    me/                the default space
      .knowr/          config.yaml, policy.yaml, and optional secret rules
      raw/2026/12/     every input, unchanged, with a JSON envelope
      pages/python.md  Markdown pages, with optional frontmatter
```

Pages are plain Markdown, and knowr never edits the prose people write. It adds, replaces, and removes **claims**: single-line list items whose footnote cites a source.

```markdown
## Packages

- Always install Python packages with uv.[^kq7m2xa]

[^kq7m2xa]: raw/2026/12/2026-12-12-memory-python-tools-3f9a2c1d.md#L1 | from 2026-12-12 | supersedes kp2r8tc: moved from pip to uv
```

Each claim has a strength: `reviewed` (a person approved it), `agent`, or `imported` (from the vacuum). When a fact changes, the new claim supersedes the old one, and git keeps the history. You can also edit pages directly with any editor and commit; knowr picks the changes up.

## Finding things: ask and the topic map

`ask` ranks claims, page text, titles, headings, and keywords, groups the results by page, and stops at a token budget:

```
ask "python packages" (budget 2000, used 310)

## pages/python.md: Python (knowledge)
### Packages
- Always install Python packages with uv. [kq7m2xa, agent, from 2026-12-12]

## Unreviewed inputs
- raw/2026/12/2026-12-10-memory-dev-setup-5b0e7f21.md (claude-code auto-memory, pending, received 2026-12-10), lines 3-4: "... / ..."

More: pages/projects.md (2 matches)
```

An agent that knows nothing about a space can call `ask` with no query to get its **topic map**: its folders, pages, and sections, with claim counts, dates, and keywords, then its unreviewed inputs, newest first, one line each. Keywords come from each page's frontmatter and from the words most particular to it, so a broad query such as "python tooling dependencies environments" lands on the right pages. The map is on by default; set `map.enabled: false` in a space's `.knowr/config.yaml` to turn it off.
