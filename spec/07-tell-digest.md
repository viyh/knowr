# tell and digest

Pushing an input and interpreting it are separate steps. Pushing is cheap and makes the input searchable at once. Interpreting it into claims can happen later, in batches, by whichever agent is best suited.

## tell: push

`tell(space, input, note)` returns at once:
1. Intake checks and stores the input on a new proposal branch with status `pending` ([06-inputs.md](06-inputs.md)).
2. The input is indexed. From then on, `ask` returns matching lines from it under "Unreviewed inputs" ([10-ask.md](10-ask.md)).
3. The receipt:

```json
{
  "schema": "knowr.receipt/0",
  "input": "raw/2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md",
  "proposal": "p7c2m9q4h",
  "status": "pending",
  "pending": 3
}
```

`pending` is the number of pending proposals in the space, so agents and people can see when a digest is due.

## digest: interpret

- `digest(space)` returns a worksheet for the oldest pending proposal; `digest(space, proposal)` picks one. A held proposal already has operations and waits for review, so it gets no worksheet.
- The agent fills in operations and calls `digest(space, worksheet, operations)`.
- knowr validates the operations ([08-operations.md](08-operations.md)). If they fail, it returns the errors, and the agent may resubmit up to `max_submissions` times. On the last try, operations that still fail are left out, skip notes that still fail are cleared, and the rest is kept, held for review ([08-operations.md](08-operations.md#validation)); if that leaves nothing, the proposal stays `pending` and shows up in review.
- knowr applies valid operations as one commit on the proposal branch and evaluates policy ([09-policy-review.md](09-policy-review.md)). The proposal is then `merged` or `held`.

Any agent can digest at any time: the one that pushed, a stronger model later, or a person through the CLI. The input stays in the space whatever happens to its operations, so nothing is lost.

## Unattended digests (M4)

`knowr digest --model NAME --watch` digests each pending proposal as it arrives, with a backend from `models.yaml` ([04-store.md](04-store.md#model-backends)), through the service's API like any other client. The policy decides what waits for review, as for every digest.

- **Every interval** (`--interval`, 60 seconds by default), it lists the pending proposals and digests them one at a time, oldest first.
- **A retry** sends the last answer and its problems and asks for only the fixes: each corrected operation by its index, or null to leave one out. The watcher merges them into the last answer before submitting it again, so a long answer isn't written again for a few problems. A whole new answer is accepted too. A fix for an operation the last answer doesn't have is left out. When the fixes stay unusable, the last answer is submitted again as it was, so the last try can still keep what passes.
- **A split worksheet** (one with `parts`) is asked for a part at a time: each request shows only that part's lines, with the pages earlier parts create, and the answers are joined into one submission, with the first summary. A retry goes to each part that has problems, with that part's answer and its problems numbered as in that answer. An answer that stops at the output limit has its part's lines split in two, or the whole worksheet's when it has no parts, and each half is asked for on its own, since asking the same model again for a shorter answer tends to get the same one.
- **A proposal whose tries run out** isn't tried again until it changes, and its log line gives the last problems or why the last answer was unusable. The watcher remembers that in memory, so after a restart each such proposal gets one more go.
- **Failed digests are saved** with `--keep-failed DIR`: each reply and each submission's problems go to `DIR/<proposal>.json`, readable only by its owner, so a person can see why without running the digest again. The file goes once the proposal digests, and only the newest 20 are kept. Replies can quote the input, secrets included, so they never go in the logs.
- **A backend that fails** (unreachable, an error, no answer in time) ends the round, and the proposal it failed on goes last in the next, so one that always fails can't hold up the rest. A problem that repeats is logged once.
- **`daily_limit`** caps the requests the watcher sends a backend in a day, by the local date. Once it's used up, digests wait until the next day; a proposal cut off partway is tried again then. The count starts over when the watcher restarts.
- **Logs** have one line per proposal: its status, tries, operations, and time, and the policy's reasons. Never an input, a claim, or a problem's text, which can quote them.
- It stops cleanly on SIGTERM, after the proposal in progress. When `models.yaml` changes, it exits with 75 so Docker starts it again with the new file.
- `scripts/knowr-digest NAME` runs it in its own container ([02-deploy.md](02-deploy.md#unattended-digests-opt-in)).

## Worksheet

```json
{
  "schema": "knowr.worksheet/0",
  "worksheet": "w3k9d2m7q",
  "space": "me: Personal knowledge: home systems, projects, and how I work.",
  "instructions": "interpret/0.4",
  "today": "2026-12-12",
  "inputs": [
    {
      "ref": "i1",
      "raw": "raw/2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md",
      "origin": "tell via mcp (claude-code 2.1.345)",
      "note": null,
      "text": "1: Rotated the build box host key today.\n2: KEX is now mlkem768x25519-sha256.\n"
    }
  ],
  "pages": [
    {"path": "pages/ssh.md", "kind": "knowledge", "title": "SSH", "sections": ["Keys", "Key exchange"]}
  ],
  "claims": [
    {"id": "kp2r8tc", "page": "pages/ssh.md", "section": "Key exchange", "text": "The build box uses curve25519-sha256 for key exchange.", "strength": "agent", "from": null, "until": null, "recorded": "2026-11-02"}
  ],
  "truncated": false
}
```

- **`worksheet`** is `w` plus 8 Crockford base32 characters. It pins the base commit, so operations are checked against the space as the agent saw it. The service keeps worksheets in memory; one lost to a restart is simply asked for again.
- **`today`** is the day the inputs were received, so "today" and "yesterday" in them mean what the sender meant, however long the digest waits.
- **`inputs`** are numbered by line as `ask` numbers them. **`origin`** says how each arrived, and for the vacuum, which file it came from.
- **A new version of a file already digested** also has `earlier`, the newest earlier version on main; `changed`, the line ranges that are new or different; and `removed`, the earlier version's lines that are gone, numbered as they were. Blank lines don't count. The agent writes operations only for the changed lines, so an edit to a long file costs a few operations, not the whole file again. An earlier version still waiting in a proposal is passed over, since its claims aren't in the space yet, and an input that records a deletion gets none of these, since a deleted file's claims stay as they are.
- **`pages`** list each page's sections as heading paths (`Keys > Rotation`), the form `add_claim` takes.
- **`instructions`** names the version of the interpretation guide ([08-operations.md](08-operations.md)). The guide's text is in the `digest` tool's description, and `knowr schema instructions` prints it, so worksheets don't repeat it.
- **The operations schema** is the `digest` tool's input schema over MCP; `knowr schema operations` prints it.
- A vacuum proposal's worksheet holds several inputs (`i1`, `i2`, ...).
- **`parts`** appears when the lines to write operations for (an input's `changed` lines, or all of it) come to more than `worksheet_budget` tokens. Each part is a list of line ranges (`{"input": "i1", "from": 1, "to": 40}`) of at most the budget and at least half of it, ending before a new input, a heading, or after a blank line where it can; a single line larger than the budget is a part of its own. The submission may then have `max_operations` for each part. An agent can answer the whole worksheet at once, or a part at a time and submit the parts' operations together.

## Choosing context (deterministic)

1. Claims the input names by ID, then pages whose paths appear in the input, with all their claims. A `lint` input names each claim's page only to say where it is, so its pages don't count.
2. Claims that cite an earlier version of the same origin (files the vacuum sent before), in three groups: those whose cited lines this input changes or removes, then those whose cited lines were already gone from the version before it, then the rest. Cited lines are followed from the version a claim cites to the version before the input. Within each group, claims are ranked by BM25.
3. Claims and pages ranked by BM25: claims first, then page titles and headings.

BM25 queries the changed and removed lines of a new version of a file, and the whole text of any other input.

Context is added in that order until `worksheet_budget` tokens are used, and `truncated` is set if anything was left out. When the budget leaves out claims from steps 1 and 2, the digest records it as a reason on the proposal, "the worksheet's budget left out N claims tied to its inputs", which `review`, `show`, and `recent` show, and which the policy's `hold.truncated` can hold ([09-policy-review.md](09-policy-review.md)). A claim brings its page along. Inputs are always whole and don't count against the budget; the vacuum keeps each batch's inputs within it, and a larger input gets `parts`. Tokens are estimated as characters divided by 4.

