# Policy and review

## Policy

After each digest, knowr decides, records the decision in the page commit (`Knowr-Policy`), and merges at once what policy allows, adding `Knowr-Decision: auto`. Everything else is held for review. By default nearly everything merges, including changes to claims a person approved: knowr keeps its best current version of the truth on its own. A person reads what merged with `knowr recent` and undoes a mistake with `knowr revert`, and review is for the few changes an agent can't settle, such as a conflict it flagged.

The trailer is `merged (<reasons>)` when policy merges a proposal and `held (<reasons>)` when it holds one. If the merge itself fails, such as on a conflict with main, the proposal is held as `held (the automatic merge failed: <why>)`. Reasons name the page, its kind, and the rule's action, or the hold, such as `supersedes kp2r8tc (reviewed) with agent input`. A merged proposal's reasons start with the notes policy made, such as `redacts a secret`, and end with the rule that let it merge.

`.knowr/policy.yaml`:

```yaml
version: 0

defaults:
  action: auto
  stale_after: 180d

hold:
  conflict: true
  stronger_claim: false
  retraction: false
  personal_data: false
  share: false
  late_fact: true
  instruction: true
  secret: false
  left_out: false
  truncated: false

own_instructions: [user-instructions, user-rules, auto-memory]

personal_data:
  allow: []

undated_since: source

rules:
  - kind: status
    stale_after: 30d
  - kind: knowledge
    stale_after: 365d
  - kind: [process, policy]
    stale_after: 365d
```

- **Matching:** a rule can match on `kind` and on `path` (a glob such as `pages/work/**`). For each page a proposal touches, the last matching rule wins, as in CODEOWNERS. Across pages, the strictest action wins: `review` over `auto-if-additive` over `auto`.
- **`auto`:** merge if validation passes.
- **`auto-if-additive`:** merge only if every operation is `create_page`, `add_claim`, or `add_source`.
- **`review`:** hold for a person.
- **Holds, whatever the rules say:** each is on (`true`, the proposal waits for a person) or off (`false`, it merges with a note):
  - `conflict`: any `flag_conflict`. On by default.
  - `stronger_claim`: any `supersede_claim` of a claim stronger than the input's trust (any agent input against a reviewed claim). One that cites a newer version of a file the claim came from doesn't count, since the file's author updated it. Off by default.
  - `retraction`: any `retract_claim` from input weaker than `reviewed`. Off by default.
  - `late_fact`: a `supersede_claim` whose `valid_from` is earlier than the target claim's `valid_from` (an older fact arriving late). On by default. For a target claim with no `valid_from`, `undated_since` picks the date: `source`, the default, takes its newest source's, each source dated by when the file was last modified if the vacuum saw it ([11-vacuum.md](11-vacuum.md)), or else by when knowr received it, and falls back to the day the claim was recorded when no source date is known; `recorded` always takes the day it was recorded, which after a backlog merges can be much later than the fact.
  - `instruction`: any `skipped` entry with reason `instruction`, since the input may be trying to steer an agent. On by default. Skips in a `lint` input don't count, since knowr wrote its task lines ([13-index-lint.md](13-index-lint.md)).
  - `secret`: any `skipped` entry with reason `secret`. The value never reaches a page either way. Off by default.
  - `left_out`: operations left out, or skip notes cleared, on the last try because they failed their checks ([07-tell-digest.md](07-tell-digest.md)). Off by default.
  - `truncated`: a worksheet whose budget left out claims on pages its inputs name or citing earlier versions of their files ([07-tell-digest.md](07-tell-digest.md#choosing-context-deterministic)). Off by default.
  - `personal_data`: an input, or text the operations or summary would add, that looks like personal data ([03-security.md](03-security.md#personal-data)); lint inputs don't count. The reason names the kinds found, never the values. The check runs only while the hold is on. Off by default, and on in a space made with `--team`.
  - `share`: any input that came on channel `share`. Off by default.
- **`personal_data.allow`:** regular expressions; a match one of them matches in full doesn't count, such as a team's own email domain (`'.*@crew\.example'`).
- **Your own instructions:** files you write as instructions to agents, such as a CLAUDE.md or an agent's memories, read as instructions by design. When lines are skipped as instructions only from inputs whose origin source `own_instructions` lists (as the vacuum names them, [11-vacuum.md](11-vacuum.md)), the proposal merges with a note, whatever `instruction` says; no claim may cite the lines either way. The default lists `user-instructions`, `user-rules`, and `auto-memory`; an empty list holds them like any other input.
- **Vacuum:** input from the vacuum is held while `tell.vacuum_action` is `review`; with `policy`, the default, the rules decide ([04-store.md](04-store.md)).
- **No operations:** a submission with no operations touches no pages, so it merges (recording the raw input on main) unless a hold applies.
- **Strength:** a claim merged after a person approves it is `reviewed`. A claim merged automatically takes its input's trust (`agent` or `imported`; `owner` gives `reviewed`), so a person's reviewed claims always outrank it. A claim a person adds by editing main directly is `reviewed`. Later changes to a claim, such as an edit or a new source, keep its strength, and so does a claim a revert puts back.

## What merged, and undoing it

- `knowr recent [--since 7d]` lists the proposals that merged in that time (hours, days, or weeks), newest first: the proposal, when, the files its inputs came from, counts of new pages and claims added, replaced, removed, and given new sources, and a flag for anything worth a look: a note policy made (a skipped secret, operations left out), replaced or removed claims, or a revert.
- `knowr show <proposal> [--input]` shows one proposal on the review screen, open or merged. A merged one shows how it merged, the notes policy made, and how to undo it, or the revert that did.
- `knowr revert <proposal> --reason TEXT [--redo]` undoes a merged proposal in a new commit on main, so history keeps both:
  - claims it added go (recorded as retracted, with the reason), claims it replaced, edited, gave new sources, or removed come back as they were, a heading it added goes once nothing is left under it, and a page it created goes once it has no claims left;
  - a claim changed since by a later proposal or a person is left as it is and named in the output and the commit;
  - the commit records `Knowr-Revert: <proposal>` and `Knowr-Decision: reverted by <name>: <reason>`;
  - its input stays on main and isn't digested again. With `--redo`, the input moves from main to a new proposal, to be digested again; that's refused when a claim was left as it is, since the claim would cite an input that's gone.
- A proposal can be reverted once.

## Review

- `knowr review` shows pending and held proposals one at a time, oldest first, each as a block with:
  - the digest's summary and why policy held it, with a line saying that held isn't an error unless a reason says something failed;
  - where each input came from, and what the proposal would change, in counts;
  - notes from the digest: lines skipped (by input line number; lines skipped as not durable share one note), conflicts, and operations left out;
  - each input, numbered as claims cite it, folded past 15 lines (`i` shows it whole), with redactions shown;
  - the changes by page: each claim added, replaced (with what it said and why), given new sources, edited, or removed (with why), under its section, with the input lines it cites.
- Headings are bold, and claims added, replaced, and removed are green, yellow, and red, unless `NO_COLOR` is set.
- **Actions:** accept (merge), reject (with a reason; the branch moves to `knowr/rejected/<id>`), or skip. A pending proposal's worksheet can be printed, so a session can fill it in.
- `knowr recheck [--dry-run]` decides each held proposal again under the policy and config as they are now, after either changes. It works from what the page commit records (the operations' names, the lines skipped, the pages and their kinds, and the reasons that depended on claims as they stood), so nothing is digested again. One that now passes merges as `auto`; one still held gets its new reasons. `--dry-run` only lists what would change.
- Review, recent, show, revert, and recheck aren't offered over MCP or the network API. Only the CLI does them, and review requires an interactive terminal.

That's friction against an agent approving its own changes by accident, not a security boundary. An agent with a shell on the same machine could still run the CLI or edit git directly. The real boundary is a git host with branch protection and separate identities, which comes with team mode (M5).
