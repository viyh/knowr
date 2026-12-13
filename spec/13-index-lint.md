# Index and maintenance

## Maintenance: `knowr lint` (M3)

All checks are deterministic. Each finding has a code, a page or claim, and a message:

| Code | Finds |
|---|---|
| `claim-syntax` | References without definitions, definitions without references, malformed footnotes, duplicate IDs, and references outside a single-line list item |
| `frontmatter` | Page frontmatter that isn't valid YAML or doesn't match its schema; the page is read with defaults |
| `encoding` | A page that isn't valid UTF-8; unreadable bytes are replaced |
| `source-missing` | A cited raw file isn't on main |
| `source-range` | A cited line range is outside the file |
| `grounding` | A claim (often after a direct edit) has checkable tokens missing from its sources |
| `stale` | No new source for longer than `stale_after` since the claim was recorded |
| `duplicate` | Identical normalized claim text on different pages |
| `broken-link` | A relative Markdown link to a missing file |
| `origin-deleted` | A source file the vacuum sent is gone |
| `pending-old` | A pending or held proposal older than 14 days |

`knowr lint --worksheet` turns the findings that need judgment (`stale`, `duplicate`, `grounding`) into a worksheet that an agent can work through with `digest`.

## Index (DuckDB, rebuildable)

Built by replaying git history on main and reading open proposal branches:

- `raw_input`: path, SHA-256, received at, channel, trust, origin fields, proposal, status.
- `page`: path, kind, title, owner, stale_after, keywords, last commit.
- `keyword`: page, section, term, weight, and whether it came from frontmatter or was computed. Computed keywords are stored as the most common original word for each stem. Empty when the map is off.
- `fact_claim_version`: claim ID, page, section, text, valid from/until, recorded from/to, status, superseded by, reason, strength, commit.
- `claim_source`: claim ID, raw path, line from/to.
- `proposal`: ID, worksheet, branch, status, policy action and reason, created and decided timestamps, operation counts.
- `event`: timestamp, type, details. Covers intake, validation failures, merges, holds, review decisions, `ask` calls with their size in tokens, and refused requests (token name only, never its value).

The full-text index covers claims, uncited text (by section), page titles and headings, page keywords, and pending inputs. It's created with `incremental = 1` (which needs a `NOT NULL` id column), so writes show up in searches at once. Each space has its own database file in `/var/cache/knowr`, outside `/data`; knowr rebuilds it from git when it's missing ([02-deploy.md](02-deploy.md)).

