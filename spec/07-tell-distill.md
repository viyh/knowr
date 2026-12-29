# tell and distill

Pushing a source and interpreting it are separate steps. Pushing is cheap and makes the source searchable at once. Interpreting it into claims can happen later, in batches, by whichever agent is best suited.

## tell: push

`tell(space, source, note)` returns at once:
1. Intake checks and stores the source on a new change branch with status `queued` ([06-sources.md](06-sources.md)).
2. The source is indexed. From then on, `ask` returns matching lines from it under "Queued sources" ([10-ask.md](10-ask.md)).
3. The receipt:

```json
{
  "schema": "knowr.receipt/0",
  "source": "raw/2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md",
  "change": "c7c2m9q4h",
  "status": "queued",
  "queued": 3
}
```

`queued` is the number of queued changes in the space, so agents and people can see when a distill run is due.

## distill: interpret

- `distill(space)` returns a worksheet for the oldest queued change that isn't a defrag or a check; `distill(space, change)` picks one. A waiting change already has operations and waits for review, so it gets no worksheet.
- The agent fills in operations and calls `distill(space, worksheet, operations)`.
- knowr validates the operations ([08-operations.md](08-operations.md)). If they fail, it returns the errors, and the agent may resubmit up to `max_submissions` times. On the last try, operations that still fail are left out, skip notes that still fail are cleared or dropped, lines still missed are listed, and the rest is kept, with a note, or waiting for review when the `wait.left_out` setting is on ([08-operations.md](08-operations.md#validation)); if that leaves nothing, the change stays `queued` and shows up in review.
- knowr applies valid operations as one commit on the change branch and evaluates the approval rules ([09-review.md](09-review.md)). The change is then `applied` or `waiting`.

Any agent can distill at any time: the one that pushed, a stronger model later, or a person through the CLI. The source stays in the space whatever happens to its operations, so nothing is lost.

## Unattended distilling

`knowr distill --watch` distills each queued change as it arrives, with the model chosen with `knowr model use` ([04-store.md](04-store.md#models)), through the service's API like any other client. The approval rules decide what waits for review, as for every distill run.

- **Every interval** (`--interval`, or else `distill.interval` in `/data/config.yaml`, 60 seconds by default), it lists the queued changes and distills them one at a time, oldest first, with defrags ([13-index-lint.md](13-index-lint.md#defrag)) after the rest. The service gives the watcher `distill.interval` in its answer to each report, so a change takes effect without a restart.
- **A hosted model** gets only the spaces picked for it ([04-store.md](04-store.md#models)). The watcher asks the service which each round, lists no other space's changes, and asks again before each change, so a space that's no longer picked is left at once.
- **A retry** sends the last answer and its problems and asks for only the fixes: each corrected operation by its index, or null to leave one out. The watcher works them into the last answer before submitting it again, so a long answer isn't written again for a few problems. For lines the answer missed, it also asks for new operations in `add` and lines to skip in `skip`, which go after the last answer's own, and for claim text that's too long, it asks for the claims to split off in `add`. A whole new answer is accepted too. A fix for an operation the last answer doesn't have is left out. When the fixes stay unusable, the last answer is submitted again as it was, so the last try can still keep what passes.
- **A split worksheet** (one with `parts`) is asked for a part at a time: each request shows only that part's lines, with the pages earlier parts create, and the answers are joined into one submission, with the first summary. A retry goes to each part that has problems, with that part's answer and its problems numbered as in that answer; missed lines go to the parts they're in. An answer that stops at the output limit has its part's lines split in two, or the whole worksheet's when it has no parts, and each half is asked for on its own.
- **A change whose tries run out** isn't tried again until it changes or someone clicks **Try again** in the web UI, which puts it first, and its log line gives the last problems or why the last answer was unusable. The watcher remembers that in memory, so after a restart each such change gets one more go.
- **Failed runs are saved** with `--keep-failed DIR`: each reply and each submission's problems go to `DIR/<change>.json`, readable only by its owner, so a person can see why without running the distill run again. The file goes once the change distills, and only the newest 20 are kept. Replies can quote the source, secrets included, so they never go in the logs.
- **A change that changes or closes while it's distilled,** such as when a newer version of its file arrives, is left: the watcher checks before each request to the model and logs it, and it isn't a problem. What replaced it is distilled like any other change.
- **A model that fails** (unreachable, an error, no answer in time) ends the round, and the change it failed on goes last in the next, so one that always fails can't hold up the rest. A problem that repeats is logged once.
- **`daily_limit`** caps the requests the watcher sends a model in a day, by the local date. Once it's used up, distilling waits until the next day; a change cut off partway is tried again then. The count starts over when the watcher restarts.
- **Logs** have one line per change: its status, tries, operations, and time, and the approval rules' reasons. Never a source, a claim, or a problem's text, which can quote them.
- **When another model is chosen,** the service tells the watcher to restart with its next report. It finishes the change in progress, exits with 75, and Docker starts it with the new one. If the model can't be used yet, because its key can't be read or the host runner isn't running, the watcher says so, distills nothing, and checks again every interval.
- **While it's paused** (`knowr pause distill`), whichever model is chosen, it lists changes but distills none. It asks before each change, so a pause takes effect after the one in progress, and one that starts paused distills nothing first.
- It stops cleanly on SIGTERM, after the change in progress. When `models.yaml` changes, or on `knowr restart distill`, it exits with 75 so Docker starts it again.
- `knowr start`, or `scripts/knowr-distill [NAME]`, runs it in its own container ([02-deploy.md](02-deploy.md#unattended-distilling-opt-in)).

## Worksheet

```json
{
  "schema": "knowr.worksheet/0",
  "worksheet": "w3k9d2m7q",
  "space": "me: Personal knowledge: home systems, projects, and how I work.",
  "prompt": "distill/0.11",
  "today": "2026-12-12",
  "sources": [
    {
      "ref": "s1",
      "raw": "raw/2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md",
      "origin": "tell via mcp (claude-code 2.1.345)",
      "note": null,
      "text": "1: Rotated the build box host key today.\n2: KEX is now mlkem768x25519-sha256.\n"
    }
  ],
  "pages": [
    {"path": "pages/reference/ssh.md", "kind": "reference", "title": "SSH", "sections": ["Keys", "Key exchange"]}
  ],
  "other_pages": ["pages/reference/boat.md: Boat", "pages/policy/writing.md: Writing rules"],
  "claims": [
    {"id": "kp2r8tc", "page": "pages/reference/ssh.md", "section": "Key exchange", "text": "The build box uses curve25519-sha256 for key exchange.", "strength": "agent", "from": null, "until": null, "recorded": "2026-11-02"}
  ],
  "truncated": false
}
```

- **`worksheet`** is `w` plus 8 Crockford base32 characters. It pins the base commit, so operations are checked against the space as the agent saw it. The service keeps worksheets in memory; one lost to a restart is simply asked for again.
- **`today`** is the day the sources were received, so "today" and "yesterday" in them mean what the sender meant, however long the distill run waits.
- **`sources`** are numbered by line as `ask` numbers them. **`origin`** says how each arrived, and for the vacuum, which file it came from. For an instruction file in a project's subfolder, or an `AGENTS.override.md`, **`note`** says that it holds only in that folder or for Codex, that each new claim names it, and that a claim without that limit isn't replaced or disputed.
- **A new version of a file already distilled** also has `earlier`, the newest earlier version on main; `changed`, the line ranges that are new or different; and `removed`, the earlier version's lines that are gone, numbered as they were. Blank lines don't count. The agent writes operations only for the changed lines, so an edit to a long file costs a few operations, not the whole file again. An earlier version still waiting in a change is passed over, since its claims aren't in the space yet, and a source that records a deletion gets none of these, since the claims of a deleted file are dealt with once everything is distilled ([09-review.md](09-review.md#what-a-person-takes-out)).
- **`pages`** list each page's sections as heading paths (`Keys > Rotation`), the form `add_claim` takes.
- **`other_pages`** lists the space's other pages, each as its path and title, up to 500, so a claim can go on its subject's page even when nothing on that page matches the source. It doesn't count against the budget. In a device's own space, a project whose shared space the device shares with ([16-sharing.md](16-sharing.md)) and that has no page yet is listed too, first, as `pages/reference/kiln-app.md: kiln-app`. knowr makes that page with the first claim that goes on it.
- **`prompt`** names the version of the distill prompt ([08-operations.md](08-operations.md)). Its text is in the `distill` tool's description, and `knowr prompt distill` prints it, so worksheets don't repeat it.
- **The operations schema** is the `distill` tool's input schema over MCP; `knowr schema operations` prints it.
- A vacuum change's worksheet holds several sources (`s1`, `s2`, ...).
- **`parts`** appears when the lines to write operations for (a source's `changed` lines, or all of it) come to more than `worksheet_budget` tokens. Each part is a list of line ranges (`{"source": "s1", "from": 1, "to": 40}`) of at most the budget and at least half of it, ending before a new source, a heading, or after a blank line where it can; a single line larger than the budget is a part of its own. The submission may then have `max_operations` for each part. An agent can answer the whole worksheet at once, or a part at a time and submit the parts' operations together.

## Choosing context (deterministic)

1. Claims the source names by ID, then pages whose paths appear in the source, with all their claims. A `lint` source names each claim's page only to say where it is, so its pages don't count.
2. Claims that cite an earlier version of the same origin (files the vacuum sent before), in three groups: those whose cited lines this source changes or removes, then those whose cited lines were already gone from the version before it, then the rest. Cited lines are followed from the version a claim cites to the version before the source. Within each group, claims are ranked by BM25.
3. Claims ranked by BM25 and by meaning together, as `ask` ranks them ([10-ask.md](10-ask.md)), then page titles and headings ranked by BM25. For meaning, each line to write operations for is compared, after the heading above it, up to 400 lines, and a claim counts when it's as close to one of them as a search needs. Without a search model, or before the index has read the claims, the ranking is by BM25 alone.

BM25 queries the changed and removed lines of a new version of a file, and the whole text of any other source.

Context is added in that order until `worksheet_budget` tokens are used, and `truncated` is set if anything was left out. When the budget leaves out claims from steps 1 and 2, the distill run records it as a reason on the change, "the worksheet's budget left out N claims tied to its sources", which `review`, `show`, and `recent` show, and which `wait.truncated` can make wait ([09-review.md](09-review.md)). A claim brings its page along. Sources are always whole and don't count against the budget; the vacuum keeps each batch's sources within it, and a larger source gets `parts`. Tokens are estimated as characters divided by 4.
