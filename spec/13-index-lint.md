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
| `stale` | No new source for longer than `stale_after` (the page's, else the policy's) since the claim was recorded. A newer version of a cited file on main that keeps the cited lines unchanged counts as a new source. |
| `duplicate` | Identical normalized claim text on different pages |
| `broken-link` | A relative Markdown link to a missing file |
| `origin-deleted` | A source file the vacuum sent is gone |
| `pending-old` | A pending or held proposal whose oldest input arrived more than 14 days ago |

Later, `knowr lint --worksheet` will turn the findings that need judgment (`stale`, `duplicate`, `grounding`) into a worksheet that an agent can work through with `digest`.

## Index (DuckDB, rebuildable)

Built by replaying main's first-parent history (a merge counts at the merge commit) and reading open proposal branches:

- `raw_input`: path, blob, SHA-256, received at, channel, trust, origin fields, proposal, status.
- `page`: path, kind, title, owner, stale_after, keywords, number of claims, text, and the commit and date of its last change.
- `section`: page, position, heading path, lines, and number of claims.
- `keyword`: page, section, term, weight, and whether it came from frontmatter or was computed. Computed keywords are stored as the most common original word for each stem. Empty when the map is off.
- `fact_claim_version`: claim ID, page, section, text, valid from/until, recorded from/to, status, superseded by, reason, strength, commit. Each change on main closes the claim's open row and opens a new one. Status is `current`, or, once the claim leaves main, `superseded`, `retracted` (a `Knowr-Retract` trailer), or `removed` (deleted by an edit).
- `claim_source`: claim ID, raw path, line from/to, for current claims.
- `doc`: what's searched, one row per claim, section of uncited text, page title, heading, page's frontmatter keywords, and line of a pending input.
- `proposal`: ID, worksheet, branch, status, policy action and reason, created and decided timestamps, operation counts.
- `event`: timestamp, type, details. Covers intake, validation failures, merges, holds, review decisions, `ask` calls with their size in tokens, and refused requests (token name only, never its value).

The full-text index covers the `doc` table. knowr rebuilds it in the same transaction as each update, so writes show up in searches at once and an update that fails leaves the index as it was. Each space has its own database file in `/var/cache/knowr`, outside `/data` ([02-deploy.md](02-deploy.md)). knowr brings it up to date before each read: it replays only the new commits when main has moved forward, and rebuilds it from git when it's missing, damaged, from another version of knowr, or when main's history was rewritten.

