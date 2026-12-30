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
| `stale` | No new source for longer than `stale_after` (the page's, else the approval rules' for what its section counts as) since the claim was recorded. A newer version of a cited file on main that keeps the cited lines unchanged counts as a new source. |
| `duplicate` | Identical normalized claim text on different pages, which a [defrag](#defrag) merges |
| `broken-link` | A relative Markdown link to a missing file |
| `origin-deleted` | A source file the vacuum sent is gone |
| `queued-old` | A queued or waiting change whose oldest source arrived more than `lint.old_after` ago (14 days by default) |

`knowr lint --worksheet` turns the findings that need judgment (`source-changed`, `origin-deleted`, `stale`, and `grounding`) into queued changes on the `lint` channel, which a distill run resolves like any other, under the same approval rules and review:

- One change for each file the flagged claims cite, at most 25 claims each, and one for claims with no versioned file. Claims an open lint change already lists are left out.
- The source lists each claim with its text and finding. Its envelope's `refers` names the newest version of the file, unless the vacuum reported it deleted, and the worksheet shows that version as another source (`s2`), already on main, for claims to cite. Nothing is copied.
- The agent gives a claim new sources in `s2` where it still says the same, or replaces it with what `s2` says now. A claim `s2` no longer says is removed only if it was wrong; one that was true and has ended (an earlier setup, a past event) is replaced with the same text and a `valid_until`, which lint skips from then on. A claim left as it was is flagged again by the next lint.
- The source's first lines are knowr's task for the agent. Skipping them as instructions doesn't raise the `wait.instruction` setting.
- The source's trust is `channels.lint` (`agent` by default); a change citing `s2` also takes `s2`'s trust, the lower of the two.

## Defrag

A defrag puts everything about one subject in one place: a main page, and subpages when it's big ([04-store.md](04-store.md#pages)). knowr finds what to look at, the model that distills decides what goes where, and knowr moves the claims. It has four stages, and each starts once the changes of the one before are distilled:

| Stage | What it looks at | What can happen |
|---|---|---|
| Gather | An outline of up to 150 pages | The pages about one subject join its main page |
| Gather, strays | Claims at least 4 of whose 5 closest claims are about one other subject, up to 40 for each subject | They move to that subject's main page |
| Merge | Groups of 2 to 6 claims at least `defrag.similar` alike (cosine similarity), or identical but for case, spaces, and a final period | They become one claim, or a dispute |
| Organize | Pages with more than `defrag.page_size` claims, except `policy` pages, up to 150 claims at a time | Their claims move to subpages and better sections |

Closeness comes from the vectors of every current claim's text, page and headings left out, so where a claim is doesn't count. Without a search model, there are no strays, only identical claims are merged, and outlines leave out what's near.

**Fragmentation** is the share of claims more than half of whose 5 closest claims are about one other subject. A main page and its subpages are one subject. It isn't known until the search model has read every claim.

**A run** opens a queued change for each thing a stage looks at, at most `defrag.limit` in each stage, on the `defrag` channel. Its source says what to look at, trust is always `agent`, and it's never a duplicate. Claims in a dispute aren't strays and aren't merged. While changes of a run are queued, no more are opened, and one with nothing left to look at is closed, by upkeep or when its worksheet is asked for: its pages have gone, or all of its claims have, or all but one of those it compares. What a run looked at isn't raised again, with these exceptions:

- All the pages are gathered again when one of them wasn't there the last time, or at least 20% of its claims are newer. A page made by organizing another counts as there.
- A page is organized again when at least 20% of its claims haven't been looked at there. The stage goes on until no page is left.

Runs start:

- on their own, with upkeep, when `defrag.enabled` is on, at least `defrag.interval` after the last one, a model that distills is chosen and isn't paused, no other source waits to be distilled, and the search model, when there is one, has read every claim;
- with `knowr defrag`, or **Defrag now** on the web UI's Health page.

Each later stage of a run also waits for a chosen model that isn't paused, and for the search model to have read every claim.

The watcher distills them after every other change. A worksheet has the claims to look at in full, the sections of their subjects' pages, and the paths of the other pages. A gather's has an outline of each page instead: its title, sections, and number of claims, the 3 claims most like the rest of the page, the 3 files most of its claims come from, up to 3 subjects its claims are near, and in `apart`, the pairs of pages that a person kept apart by rejecting or undoing a join. The prompt is the defrag prompt (`src/knowr/prompts/defrag.md`, `knowr prompt defrag`), version `defrag/0.4`, and `answer_with` names the operations an answer can have. `distill` over MCP, and `knowr distill` without `--model`, pass over a run's changes unless one is named. `knowr distill --model` takes them in turn. The operations are in [`defrag-operations.schema.json`](../src/knowr/schemas/defrag-operations.schema.json):

| Operation | Stage | Fields | Effect |
|---|---|---|---|
| `join_pages` | Gather | `title`, `pages` | One subject, with all its pages. |
| `move_claims` | Strays, organize | `claims`, `page`, `section` | The claims move with their IDs, text, sources, and dates as they are. |
| `merge_claims` | Merge | `claims`, `text` | One claim stays, a rule before any other, then the strongest, with `text`, every source of the others, and the earliest `valid_from`. The others are replaced by it. |
| `dispute_claims` | Merge | `claims` (two), `note` | A dispute between them ([09-review.md](09-review.md#resolving-on-its-own)). |
| `create_page` | Organize | as in [08-operations.md](08-operations.md#operations) | A new page, which claims must move to in the same answer. |

**Joining pages** needs no model. Each subject that a gather finds with more than one page gets a change of its own, which can wait, be rejected, or be undone without the others:

- A page's claims go to a section named for the page, or to `Rules`, `Steps`, or `Status` when it's a `policy`, `procedure`, or `status` page or that's the section they're in.
- A joined page's subpages become subpages of the main page, but the claims of a `policy` subpage go to a `reference` main page's `Rules`.
- The main page is the `reference` page with the subject's name, by file name or title, or else a new one. A subject whose pages are all `policy` pages gets a `policy` page. A page alone in its subject stays as it is.
- knowr works out the answer to a join, whoever submits one. A section over 120 characters loses its lowest headings, and claims that can't move stay on their page.
- A claim without sources stays where it is.

Checks, besides the ones for every page change:

- A gather files every page it lists under exactly one subject, and never joins pages in `apart`. A subpage of more than 10 claims stays one. An answer with pages of one file name in different subjects is sent back once. Pages can't join under a name that only says what kind of page it is, such as "Policy" or "General".
- Only claims the worksheet lists can change, and each is moved once and merged once at most.
- An answer that leaves a page over `defrag.page_size` is sent back once, with the page's topics of more than 10 claims, unless it moved claims and none of the topics is that big. If the next answer still leaves it over the size, knowr moves the biggest of those topics to subpages itself, until it isn't. Rules, steps, status, and a section such as "Notes" stay, and so does a page's only topic.
- A new subpage has more than 10 claims and is right in its main page's folder. Something always stays on the main page.
- A rule stays a rule: strays and organizing move a claim from a main page's `Rules` only to another main page's `Rules`. When an answer moves rules anywhere else along with other claims, the rules stay where they are. Organizing puts nothing on a `policy` page.
- A merged text has every name, number, date, and path of its claims, and every word that limits one (such as "not", "only", or "unless"), and adds no word that none of them has. Common function words and word endings don't count.
- Claims that end on different dates, that are in a dispute, or that have no sources can't be merged.
- Claims on `policy` pages aren't strays, and strays never move to one.
- A merge that leaves out any other word is sent back once to put it in. If it still does, it waits for a person when the `wait.merge` setting is on ([09-review.md](09-review.md#approval-rules)).
- A check that removes a claim is sent back once when the claim has checkable tokens ([08-operations.md](08-operations.md#validation)) that the newer claim, or what the person took out, doesn't, to keep what still holds.

An answer that's sent back once is sent back only when it's the worksheet's first, passes every other check, and isn't the last try.

On the last try, operations that still fail are left out, and their claims stay as they are. A page or heading left with nothing on it goes. Undoing a defrag puts every claim back where it was, except one that has moved on or changed since.

## Checks

A check compares claims that are close in meaning, so an outdated one doesn't stay beside a newer one. Upkeep opens checks while `check.enabled` is on, once no source waits to be distilled, a model that distills is chosen, and it isn't paused; a defrag waits until none is left. A change the model gave up on doesn't hold up either one. Each is a queued change on the `check` channel, with trust `agent`, and at most `check.limit` are opened at a time. One with fewer than two claims left to compare is closed, as a [defrag](#defrag) is, and so is one with no claim left to check against what a person took out.

**What's checked:**

- A claim with up to 7 others at least `check.similar` alike (cosine similarity), or `check.same_page` for those on its page. A claim that changed is compared by what it says now and by what it said before, so a note that repeats the old version is found. Words that a check trimmed from an agent's claim don't count as said before: a newer fact outdated them, and other claims may still say how it was. Two claims that were in a check or a merge together aren't compared again, and a claim that's replaced counts as new. These aren't compared: rules for different places (two projects, one project and everywhere, or one project and just a folder or an agent in it), claims in a dispute, and claims that the newest version of one file both says. Two claims from an agent's notes in one file are, when they're from different days, since agents add to their notes without taking out what's over. A claim's day is the date it gives itself (`from`), or else the day it was written.
- A claim that says more than the lines still in a person's file, or on the pages that devices share if it's only from those ([16-sharing.md](16-sharing.md)), with the lines they took out (`Taken out`) and the ones it cites that are still there (`Still there`).
- Agents' claims alike enough to one that went because a person took it out, by the lower of the two settings, and recorded before that, up to 8, with what was taken out.

Without a search model, only the second kind is checked.

**The worksheet** has each claim in full, with what it said before its last two changes (`was`, without what a check trimmed), the date it was `written`, `by` whom (`person` or `agent`), its files, and the date it gives itself (`from`), if any. The prompt is the defrag prompt, and the operations are:

| Operation | Fields | Effect |
|---|---|---|
| `remove_claim` | `claim`, `by`, `reason` | The claim goes. `by` is the claim that shows it's outdated, or null when a person took its text out. |
| `replace_claim` | `claim`, `text`, `by`, `reason` | The claim is replaced by the part of it that still holds, with its own sources. When that part says nothing by itself, the claim goes instead. |

When it isn't clear that a claim is outdated, it stays.

- A replacement has no word its claim doesn't have, and keeps each command in backticks whole.
- A claim isn't removed when the lines still there have at least half of its words.
- An agent's claim never outdates a person's, and an older claim never outdates a newer one by the same kind of author. Two agents' claims that both have `from` go by it, and any others by `written`.
- A claim on a `policy` page doesn't outdate one on another kind of page, unless at least half of the words that would go are in what it said before it changed.
- Rules for different places both stay: two projects, a project and everywhere, or a project and just a folder or an agent in it.

## Index (DuckDB, rebuildable)

Built by replaying main's first-parent history (an apply counts at the apply commit) and reading open change branches:

- `raw_source`: path, blob, SHA-256, received at, channel, trust, origin fields, change, status, whether it can set rules.
- `every_page`: path, kind, title, owner, stale_after, keywords, number of claims, text, the commit and date of its last change, and whether it's archived. `page` is a view of the ones that aren't.
- `section`: page, position, heading path, lines, and number of claims.
- `keyword`: page, section, term, weight, and whether it came from frontmatter or was computed. Computed keywords are stored as the most common original word for each stem. Empty when the map is off.
- `fact_claim_version`: claim ID, page, section, text, valid from/until, recorded from/to, status, replaced by, reason, strength, commit, when it was recorded, not counting times it was archived or brought back, and when a person wrote its text on the page, if they did. Each change on main to a claim's text, sources, or dates closes its open row and opens a new one; a claim that only moves to another page or section keeps its row and the date it was recorded. Status is `current`, `archived`, or, once the claim leaves main, `replaced` or `removed` (by a `Knowr-Remove` trailer, which gives the reason, or by an edit). `trimmed` says whether a check replaced it.
- `current_claim`: a view of the `fact_claim_version` rows that are current and still open, which everything that reads claims as they are now uses. `kept_claim` has the archived ones too.
- `claim_source`: claim ID, raw path, line from/to, and whether it's for something kept from the claim it replaced, for current and archived claims.
- `every_doc`: what's searched, one row per claim, section of uncited text, page title, heading, page's frontmatter keywords, and line of a queued source. A claim's row also has its passage: its page's title, its headings, and its text. The search model reads the passage, for searches, and the text alone, to compare claims. `doc` is a view of the rows that aren't archived.
- `vector`: a passage, a claim's text alone, or what a claim said before it changed, and its vector. It holds one model's vectors, and they're made again when the model changes. Only passages with no vector yet are read, so a renamed page or heading has its claims read again. Vectors of passages no claim has are deleted. Empty when no model is used.
- `change`: each open change's ID, the commit its branch is at, its status, and when that commit was made.

The full-text index covers the `every_doc` table. knowr rebuilds it in the same transaction as each update, so writes show up in searches at once and an update that fails leaves the index as it was. Each space has its own database file in `/var/cache/knowr`, outside `/data` ([02-deploy.md](02-deploy.md)). knowr brings it up to date before each read: it replays only the new commits when main has moved forward, and rebuilds it from git when it's missing, damaged, from another version of knowr, or when main's history was rewritten.

