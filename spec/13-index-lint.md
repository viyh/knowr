# Index and maintenance

## Maintenance: `knowr lint`

All checks are deterministic. Each finding has a code, a page or claim, and a message:

| Code | Finds |
|---|---|
| `claim-syntax` | References without definitions, definitions without references, malformed footnotes, duplicate IDs, and references outside a single-line list item |
| `frontmatter` | Page frontmatter that isn't valid YAML or doesn't match its schema; the page is read with defaults |
| `page-folder` | A page under `pages/` that isn't in one of the four kinds' folders, so it's read as reference |
| `encoding` | A page that isn't valid UTF-8; unreadable bytes are replaced |
| `source-missing` | A cited raw file isn't on main |
| `source-range` | A cited line range is outside the file |
| `grounding` | A claim (often after a direct edit) has checkable tokens missing from its sources, those in `keeps` included |
| `source-changed` | A claim none of whose cited lines are still in the newest version of its file, for files the vacuum sent as versions. Claims that also cite a source with no versions, or a file whose newest version records its deletion, aren't checked. Sources in `keeps` aren't followed. |
| `stale` | No new source for longer than `stale_after` (the page's, else the approval rules') since the claim was recorded. A newer version of a cited file on main that keeps the cited lines unchanged counts as a new source. |
| `duplicate` | Identical normalized claim text on different pages |
| `broken-link` | A relative Markdown link to a missing file |
| `origin-deleted` | A source file the vacuum sent is gone |
| `unprocessed-old` | An unprocessed or waiting change whose oldest source arrived more than `lint.old_after` ago (14 days by default) |

`knowr lint --worksheet` turns the findings that need judgment (`source-changed`, `origin-deleted`, `stale`, `duplicate`, and `grounding`) into unprocessed changes on the `lint` channel, which a processing run resolves like any other, under the same approval rules and review:

- One change for each file the flagged claims cite, at most 25 claims each, and one for claims with no versioned file. Claims an open lint change already lists are left out.
- The source lists each claim with its text and finding. Its envelope's `refers` names the newest version of the file, unless the vacuum reported it deleted, and the worksheet shows that version as another source (`s2`), already on main, for claims to cite. Nothing is copied.
- The agent gives a claim new sources in `s2` where it still says the same, or replaces it with what `s2` says now. A claim `s2` no longer says is removed only if it was wrong; one that was true and has ended (an earlier setup, a past event) is replaced with the same text and a `valid_until`, which lint skips from then on. A claim left as it was is flagged again by the next lint.
- A claim found to duplicate another is removed, and the other kept; it isn't ended.
- The source's first lines are knowr's task for the agent. Skipping them as instructions doesn't raise the `wait.instruction` setting.
- The source's trust is `channels.lint` (`agent` by default); a change citing `s2` also takes `s2`'s trust, the lower of the two.

## Index (DuckDB, rebuildable)

Built by replaying main's first-parent history (an apply counts at the apply commit) and reading open change branches:

- `raw_source`: path, blob, SHA-256, received at, channel, trust, origin fields, change, status.
- `page`: path, kind, title, owner, stale_after, keywords, number of claims, text, and the commit and date of its last change.
- `section`: page, position, heading path, lines, and number of claims.
- `keyword`: page, section, term, weight, and whether it came from frontmatter or was computed. Computed keywords are stored as the most common original word for each stem. Empty when the map is off.
- `fact_claim_version`: claim ID, page, section, text, valid from/until, recorded from/to, status, replaced by, reason, strength, commit. Each change on main closes the claim's open row and opens a new one. Status is `current`, or, once the claim leaves main, `replaced` or `removed` (by a `Knowr-Remove` trailer, which gives the reason, or by an edit).
- `claim_source`: claim ID, raw path, line from/to, and whether it's for something kept from the claim it replaced, for current claims.
- `doc`: what's searched, one row per claim, section of uncited text, page title, heading, page's frontmatter keywords, and line of an unprocessed source. A claim's row also has its passage: its page's title, its headings, and its text, which is what the search model reads.
- `vector`: a passage and its vector. It holds one model's vectors, and they're made again when the model changes. Only passages with no vector yet are read, so a renamed page or heading has its claims read again. Vectors of passages no claim has are deleted. Empty when no model is used.
- `change`: ID, worksheet, branch, status, approval action and reason, created and decided timestamps, operation counts.
- `event`: timestamp, type, details. Covers intake, validation failures, applied and waiting changes, review decisions, `ask` calls with their size in tokens, and refused requests (token name only, never its value).

The full-text index covers the `doc` table. knowr rebuilds it in the same transaction as each update, so writes show up in searches at once and an update that fails leaves the index as it was. Each space has its own database file in `/var/cache/knowr`, outside `/data` ([02-deploy.md](02-deploy.md)). knowr brings it up to date before each read: it replays only the new commits when main has moved forward, and rebuilds it from git when it's missing, damaged, from another version of knowr, or when main's history was rewritten.

