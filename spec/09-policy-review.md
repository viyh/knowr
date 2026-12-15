# Policy and review

## Policy

After each digest, knowr decides, records the decision in the page commit (`Knowr-Policy`), and merges at once what policy allows, adding `Knowr-Decision: auto`. Everything else is held for review.

The trailer is `merged (<reason>)` when policy merges a proposal and `held (<reasons>)` when it holds one. If the merge itself fails, such as on a conflict with main, the proposal is held as `held (the automatic merge failed: <why>)`. Reasons name the page, its kind, and the rule's action, or the always-held condition, such as `supersedes kp2r8tc (reviewed) with agent input`.

`.knowr/policy.yaml`:

```yaml
version: 0

defaults:
  action: review
  stale_after: 180d

rules:
  - kind: status
    action: auto
    stale_after: 30d
  - kind: knowledge
    action: auto-if-additive
    stale_after: 365d
  - kind: [process, policy]
    action: review
    stale_after: 365d
```

- **Matching:** a rule can match on `kind` and on `path` (a glob such as `pages/work/**`). For each page a proposal touches, the last matching rule wins, as in CODEOWNERS. Across pages, the strictest action wins: `review` over `auto-if-additive` over `auto`.
- **`auto`:** merge if validation passes.
- **`auto-if-additive`:** merge only if every operation is `create_page`, `add_claim`, or `add_source`.
- **`review`:** hold for a person.
- **Always held, whatever the rules say:**
  - any `flag_conflict`;
  - any `supersede_claim` or `retract_claim` of a claim stronger than the input's trust (any agent input against a reviewed claim);
  - a `supersede_claim` whose `valid_from` is earlier than the target claim's `valid_from`, or than its recorded date if it has none (an older fact arriving late);
  - any `skipped` entry with reason `secret`;
  - input from the vacuum, while `vacuum_action` is `review`.
- **No operations:** a submission with no operations touches no pages, so it merges (recording the raw input on main) unless one of the always-held conditions applies.
- **Strength:** a claim merged after a person approves it is `reviewed`. A claim merged automatically takes its input's trust (`agent` or `imported`; `owner` gives `reviewed`). A claim a person adds by editing main directly is `reviewed`. Later changes to a claim, such as an edit or a new source, keep its strength.

## Review

- `knowr review` shows pending and held proposals one at a time, oldest first, each as a block with:
  - the digest's summary and why policy held it;
  - where each input came from, and what the proposal would change, in counts;
  - notes from the digest: lines skipped, conflicts, and operations left out;
  - each input, numbered as claims cite it, folded past 15 lines (`i` shows it whole), with redactions shown;
  - the changes by page: each claim added, replaced (with what it said and why), given new sources, edited, or removed (with why), under its section, with the input lines it cites.
- Headings are bold, and claims added, replaced, and removed are green, yellow, and red, unless `NO_COLOR` is set.
- **Actions:** accept (merge), reject (with a reason; the branch moves to `knowr/rejected/<id>`), or skip. A pending proposal's worksheet can be printed, so a session can fill it in.
- Review isn't offered over MCP or the network API. Only the CLI does it, and the CLI requires an interactive terminal.

That's friction against an agent approving its own changes by accident, not a security boundary. An agent with a shell on the same machine could still run the CLI or edit git directly. The real boundary is a git host with branch protection and separate identities, which comes with team mode (M5).

