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

- Space names are lowercase `a-z0-9-`, at most 32 characters. The first start creates `me`; `knowr space create <name>` adds others (M5).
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
  max_operations: 50
  max_submissions: 3
  vacuum_action: review

channels:
  mcp: agent
  http: agent
  cli: agent
  vacuum: imported
```

- `description` says what belongs in the space. Worksheets include it, so the agent can skip input that's out of scope.
- `map` controls the topic map ([10-ask.md](10-ask.md)). `enabled: false` turns it off, along with automatic keywords and the summary. `keywords` is how many automatic keywords each page and section gets (0 for none). `summary` adds a line about the space to the MCP server instructions.
- `tell.vacuum_action` decides what happens to vacuumed input once it's digested: `review` holds it for a person, and `policy` lets the space's rules decide ([09-policy-review.md](09-policy-review.md)).
- `channels` sets the trust each channel's inputs get ([06-inputs.md](06-inputs.md)).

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
owner: sam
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

