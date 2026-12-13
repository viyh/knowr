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
- knowr validates the operations ([08-operations.md](08-operations.md)). If they fail, it returns the errors, and the agent may resubmit up to `max_submissions` times. After that, the proposal stays `pending` and shows up in review.
- knowr applies valid operations as one commit on the proposal branch and evaluates policy ([09-policy-review.md](09-policy-review.md)). The proposal is then `merged` or `held`.

Any agent can digest at any time: the one that pushed, a stronger model later, or a person through the CLI. The input stays in the space whatever happens to its operations, so nothing is lost.

## Worksheet

```json
{
  "schema": "knowr.worksheet/0",
  "worksheet": "w3k9d2m7q",
  "space": "me: Personal knowledge: home systems, projects, and how I work.",
  "instructions": "interpret/0.2",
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
- **`pages`** list each page's sections as heading paths (`Keys > Rotation`), the form `add_claim` takes.
- **`instructions`** names the version of the interpretation guide ([08-operations.md](08-operations.md)). The guide's text is in the `digest` tool's description, and `knowr schema instructions` prints it, so worksheets don't repeat it.
- **The operations schema** is the `digest` tool's input schema over MCP; `knowr schema operations` prints it.
- A vacuum proposal's worksheet holds several inputs (`i1`, `i2`, ...).

## Choosing context (deterministic)

1. Pages whose paths appear in the input.
2. Claims that cite an earlier version of the same origin (files the vacuum sent before).
3. Claims and pages ranked by BM25 against the input text: claims first, then page titles and headings.

Context is added in that order until `worksheet_budget` tokens are used, and `truncated` is set if anything was left out. A claim brings its page along. Inputs are always whole and don't count against the budget; the vacuum already keeps each batch's inputs within it. Tokens are estimated as characters divided by 4.

