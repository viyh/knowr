# Approval rules and review

## Approval rules

After each distill run, knowr decides, records the decision in the page commit (`Knowr-Approvals`), and applies at once what the approval rules allow, adding `Knowr-Decision: auto`. By default two things wait for a person, in any space: a rule from a project's own files that would reach other projects (`project_rules`), and claims merged into one that leaves out some of their words (`merge`). Otherwise knowr keeps its best current version of the truth on its own, and each case resolves itself ([Resolving on its own](#resolving-on-its-own)). A person reads what applied with `knowr recent` and undoes a mistake with `knowr undo`. A space can still make changes wait by turning `wait` settings or `review` rules on; anything waiting resolves itself after `apply_after`, but for `project_rules`.

The trailer is `applied (<reasons>)` when the approval rules apply a change and `waiting (<reasons>)` when they make one wait. If the apply itself fails, such as on a conflict with main, the change waits as `waiting (applying it automatically failed: <why>)`. Reasons name the page, its kind, and the rule's action, or the `wait` setting, such as `replaces kp2r8tc (reviewed) with agent text`. An applied change's reasons start with the notes the approval rules made, such as `redacts a secret`, and end with the rule that let it apply.

`.knowr/approvals.yaml`:

```yaml
version: 0

defaults:
  action: auto
  stale_after: 180d

wait:
  conflict: false
  stronger_claim: false
  removal: false
  late_fact: false
  instruction: false
  secret: false
  left_out: false
  truncated: false
  share: false
  merge: true
  project_rules: true

apply_after: 1d

disputes:
  lead: 1
  settle_after: 1d
  lower_priority: dispute

late_facts: history

personal_data:
  mode: allow
  kinds: {}
  allow: []

own_instructions: [user-instructions, user-rules, auto-memory]

your_files: [user-instructions, user-rules, project-instructions, project-rules]

undated_since: source

rules:
  - kind: status
    stale_after: 30d
  - kind: reference
    stale_after: 365d
  - kind: [procedure, policy]
    stale_after: 365d
```

- **Matching:** a rule can match on `kind` and on `path` (a glob such as `pages/*/work/**`). For each page a change touches, the last matching rule wins, as in CODEOWNERS. A `reference` page's `Rules`, `Steps`, and `Status` sections match as `policy`, `procedure`, and `status` when their claims change, as well as the page itself. Across pages, the strictest action wins: `review` over `auto-if-additive` over `auto`.
- **`auto`:** apply if validation passes.
- **`auto-if-additive`:** apply only if every operation is `create_page`, `add_claim`, or `add_source`.
- **`review`:** wait for a person, until `apply_after`.
- **`wait`, whatever the rules say:** each is off (`false`, the default for all but `merge` and `project_rules`: the case resolves on its own, with a note) or on (`true`: the change waits for a person, until `apply_after`):
  - `conflict`: any `flag_conflict`. Off, it becomes a dispute.
  - `stronger_claim`: any `replace_claim` of a claim stronger than the source's trust (any agent's source against a reviewed claim). One that cites a newer version of a file the claim came from doesn't count, since the file's author updated it. Off by default.
  - `removal`: any `remove_claim` from a source weaker than `reviewed`. Off by default.
  - `late_fact`: a `replace_claim` whose `valid_from` is earlier than the target claim's `valid_from` (an older fact arriving late). Off, `late_facts` decides. For a target claim with no `valid_from`, `undated_since` picks the date: `source`, the default, takes its newest source's, each source dated by when the file was last modified if the vacuum saw it ([11-vacuum.md](11-vacuum.md)), or else by when knowr received it, and falls back to the day the claim was recorded when no source date is known; `recorded` always takes the day it was recorded, which after a backlog applies can be much later than the fact.
  - `instruction`: any `skipped` entry with reason `instruction`, since the source may be trying to steer an agent. Off, the lines are skipped and the rest applies with a note. Skips in a `lint` source don't count, since knowr wrote its task lines ([13-index-lint.md](13-index-lint.md)).
  - `secret`: any `skipped` entry with reason `secret`. The value never reaches a page either way. Off by default.
  - `left_out`: operations left out, or skip notes cleared, on the last try because they failed their checks, or lines still neither cited nor skipped ([07-tell-distill.md](07-tell-distill.md)). Operations left out of a defrag don't count, since their claims stay as they are. Off by default.
  - `truncated`: a worksheet whose budget left out claims on pages its sources name or citing earlier versions of their files ([07-tell-distill.md](07-tell-distill.md#choosing-context-deterministic)). Off by default.
  - `share`: any source that came on channel `share`. Off by default.
  - `merge`: claims merged into one that leaves out some of their words ([13-index-lint.md](13-index-lint.md#defrag)). On by default.
  - `project_rules`: any change to a `policy` page with a source from a project's own files (origin tool `projects`, [11-vacuum.md](11-vacuum.md#projects)), since every agent gets policy pages in every project; or to the `Rules` section of a page whose file isn't named for that project's folder, since another project's sessions get those. Claims from those files that a defrag moves or merges count the same way. A project's rules normally go on its own page ([Project rules](#project-rules)), so this holds the ones that would still reach others. On by default. It waits until a person decides: `apply_after` doesn't apply it.
- **`apply_after`:** how long a waiting change waits, as `30m`, `6h`, or `1d` (the default). Upkeep then applies it whatever it waited for, but for `project_rules`, its reasons kept as notes, under `waited past apply_after`; one whose apply fails goes back to be distilled again.
- **`personal_data`:** what happens at intake to text that looks like personal data ([03-security.md](03-security.md#personal-data)). `mode` is `redact`, `approve`, or `allow` (the default; a space made with `--team` gets `redact`), `kinds` sets a mode for `email`, `phone`, `ip`, `home_path`, or `local_name`, and `allow` lists regular expressions whose full matches don't count, such as a team's own email domain (`'.*@crew\.example'`).

- **Unstable:** the team surface may change or go without notice: `disputes.lead` and `disputes.lower_priority`, `late_facts`, `personal_data.kinds` and `personal_data.allow`, the `wait.share` setting, and the team features in [03-security.md](03-security.md#teams) (users, roles, and priorities, sharing, team spaces, `undo --user`, `connect --name`, `distill --every-space`). The behavior they tune stays; their defaults are what every space gets. The `wait` settings, `apply_after`, `disputes.settle_after`, and `personal_data.mode` are stable.

- **Your own instructions:** files you write as instructions to agents, such as a CLAUDE.md or an agent's memories, read as instructions by design. When lines are skipped as instructions only from sources whose origin label `own_instructions` lists (as the vacuum names them, [11-vacuum.md](11-vacuum.md)), the change applies with a note, whatever `instruction` says; no claim may cite the lines either way. The default lists `user-instructions`, `user-rules`, and `auto-memory`; an empty list treats them like any other source.
- **Your files:** `your_files` lists the origin labels of the files a person writes. A claim is a person's when one of its sources is such a file or has trust `owner`, or when a person last wrote its text on the page and committed it; every other claim is an agent's. [Resolving on its own](#resolving-on-its-own) and [What a person takes out](#what-a-person-takes-out) depend on it.
- **Vacuum:** what the vacuum sends waits while `tell.vacuum_action` is `review`; with `rules`, the default, the rules decide ([04-store.md](04-store.md)).
- **No operations:** a submission with no operations touches no pages, so it applies (recording the raw source on main) unless a `wait` setting applies.
- **Strength:** a claim applied after a person approves it is `reviewed`. A claim applied automatically takes its source's trust (`agent` or `imported`; `owner` gives `reviewed`), so a person's reviewed claims always outrank it. A claim a person adds by editing main directly is `reviewed`. Later changes to a claim, such as an edit or a new source, keep its strength, and so does a claim an undo puts back.

## Resolving on its own

Before the operations are applied, knowr rewrites the ones whose case would wait for a person, unless that case's `wait` setting is on.

**Support.** Each side of a dispute has support: the weight of each user behind it, counted once, where a user is behind a claim if they or one of their clients sent one of its sources, and a user's weight is their `priority` plus 1, never below 0 ([03-security.md](03-security.md#teams)). A side wins once its support is `disputes.lead` (default 1) ahead of every other's. When one user is behind every side, as in a personal space, a side has support 1 if a person wrote one of its sources and 0 if not, so a side that a person wrote wins at once over one that only agents noted, however many did. Sources in a claim's `keeps` don't count.

- **What a person wrote stands.** In a space with one user, an agent's source doesn't replace, remove, or dispute a person's claim: the operation is left out with a note. It can still add to one: a `replace_claim` that keeps every word of it applies, and keeps the claim's sources.
- **The newer of two things a person wrote** replaces the older.

- **A conflict becomes a dispute.** A `flag_conflict` with text is weighed against the claims it names: the source's side is its senders and sources. If either side wins, the source replaces the claim or is left out; otherwise it's added next to the claim, marked `disputes <id>` in its footnote ([05-claims.md](05-claims.md)), and `ask` and worksheets show both as disputed. One that names two claims and no text removes the losers if one claim wins, or else marks the newer as disputing the others. One that names a claim and no text, so there's nothing to weigh, applies as a note.
- **New support settles a dispute.** An `add_source` for one side adds its senders to that side, and the side wins once it's far enough ahead: the others are removed and its `disputes` goes. A user already behind the side adds nothing, so no one settles their own dispute by telling knowr again.
- **A lower-priority user changing a higher-priority user's claim:** `disputes.lower_priority` decides: `dispute` (the default) weighs the change as a conflict, `replace` lets it replace the claim, and `note` leaves it out with a note.
- **A late fact:** `late_facts` decides: `history` (the default) adds the older fact as a past version, ending (`until`) the day the current claim began, and leaves the current claim as it is; `dispute` weighs it as a conflict.
- **An older source:** a `replace_claim` whose sources are all older than the claim's newest one is left out, with a note, or weighed as a conflict when `late_facts` is `dispute`. A `remove_claim` like that is left out. A source's age is when its file was last modified, or else when knowr received it.
- **A person can settle one sooner,** in the web UI: they keep or remove each claim in it, all or none of them included, with `Knowr-Decision: settled by <name>`. Keeping all of them only ends the dispute. The request names every claim it keeps and removes, so a dispute that changed since it was shown is refused.
- **Time settles the rest.** Upkeep, every 5 minutes (`KNOWR_UPKEEP_INTERVAL` seconds), settles each dispute older than `disputes.settle_after` (default `1d`): the side with more support stays, or on a tie the claim whose newest source is newer (or else the one recorded later), and the other is removed, with `Knowr-Decision: auto`. A dispute with a claim that's gone, because it was replaced or removed, ends at the next upkeep with nothing removed, in a commit on main, `knowr: end disputes`, and the web UI doesn't show it. A claim replaced or removed in a change isn't disputed by the same change.
- **Each settled dispute is a change of its own:** one commit on main with a change ID, no sources, and a `Knowr-Settled: <claim> <page>` for each claim that stayed. It's listed, shown, and undone like any other change.

Each rewrite adds a note to the change's reasons, such as `a new claim disputes kp2r8tc` or `kept an older fact about kp2r8tc as history, until 2026-11-02`.

### Who sets rules

A claim can be a standing rule ([10-ask.md](10-ask.md)) when one of its sources, other than those in its `keeps`, can set rules, or when a person approved it or wrote its text on the page. These sources can:

- a file a person writes (`your_files`), and anything with trust `owner`;
- what a person who signed in tells knowr, but not over MCP, where it's an agent that tells it;
- what a client with the `rules` permission tells knowr ([03-security.md](03-security.md#clients)), from when it has it (`sets_rules` in the envelope, [06-sources.md](06-sources.md));
- any other file the vacuum collects, such as an agent's memory, when that agent may set rules as the file arrives. That's a client of the vacuum's user with the `rules` permission in the space, whose `tool` is the file's and whose `computer` is the vacuum's. When either is unknown, the file can't. knowr goes by whose file it is, not by which program wrote it.

Any other claim on a `policy` page, or in a `Rules` section, is an ordinary one: searches find it, and no session starts with it. A rule changes, and gets its words, only from sources that can set rules:

- Any other source's `replace_claim`, `remove_claim`, or `flag_conflict` leaves the rule as it is. Text that says something the rule doesn't is added beside it.
- When a source that can set rules repeats or updates a claim that can't be one, and the text has words from that claim that the cited lines don't, the cited lines' own words become a new claim, and the other stays as it is.
- A merge of the two adds no word to the rule, or else both stay as they are. A check doesn't change a rule for a claim that can't be one, and a dispute between them goes to the rule.

### Project rules

A rule from a project's own files holds only in that project, and a rule from any other file a person writes holds everywhere:

- An `add_claim` from a project's files on a `policy` page, or in the `Rules` of a page that isn't the project's, goes to the `Rules` of the project's own page instead: the page named for its folder, or a new `reference` page.
- A project's change to a rule that isn't its own leaves that rule as it is, and adds the project's to its own page.
- A project's file that repeats another project's own rule gets the rule on its own page, worded for it, so a change in one project leaves the other as it was.
- A general file's change to a project's own rule leaves that rule as it is, and adds the general one to the page of general rules.

### What a person takes out

A line that a person deletes from one of their files takes its claims with it. Upkeep does this once no source waits to be distilled, while `tell.deleted` is `remove` ([04-store.md](04-store.md)):

- **A claim goes** when the newest version of its file no longer says any of the lines it cites that a person wrote. A line counts as still there when that file, or another file a person writes, has its words, whatever its list mark, heading level, wrapping, or case. A deleted file says nothing. An agent's note that repeats the line doesn't keep the claim, and a line gone from an agent's own file removes nothing.
- **A claim with only some of its lines left** is checked ([13-index-lint.md](13-index-lint.md#checks)) if it says more than those lines do.
- **A rule on a `policy` page that only one project's own file still says** moves to that project's page.
- It's one change on main, with a `Knowr-Remove` line for each claim, listed and undone like any other. A claim brought back by an undo stays, and so does one a person wrote on the page themselves.

## What applied, and undoing it

- `knowr recent [--since 7d]` lists the changes that applied in that time (hours, days, or weeks), settled disputes included, newest first, but for checks that changed nothing: the change, when, the files its sources came from, counts of new pages and claims added, replaced, removed, and given new sources, and a flag for anything worth a look: a note the approval rules made (a skipped secret, operations left out), replaced or removed claims, or an undo.
- `knowr show <change> [--source]` shows one change on the review screen, open or applied. An applied one shows how it applied, the notes the approval rules made, and how to undo it, or the undo that did.
- `knowr undo <change> --reason TEXT [--redo]` undoes an applied change in a new commit on main, so history keeps both:
  - claims it added go (recorded as removed, with the reason), claims it replaced, edited, gave new sources, or removed come back as they were, claims it moved go back to their page and section, a heading it added goes once nothing is left under it, and a page it created goes once it has no claims left;
  - a claim changed since by a later change or a person, or moved on to another page, is left as it is and named in the output and the commit;
  - for a settled dispute, the claims it removed come back, the claims that stayed aren't touched, and the dispute with those stays closed; a dispute whose claims were all kept, or between claims that were all removed, is open again, for another `disputes.settle_after`;
  - the commit records `Knowr-Undo: <change>` and `Knowr-Decision: undone by <name>: <reason>`;
  - its source stays on main and isn't distilled again. With `--redo`, the source moves from main to a new change, to be distilled again; that's refused when a claim was left as it is, since the claim would cite a source that's gone, and when the change has no sources.
- A change can be undone once.

## Archiving

A person can archive a claim, or a page. It stays where it is, with its sources and history, and everything that works with current claims leaves it out: `ask`, standing rules, the topic map, hooks, counts, the sidebar, worksheets, lint, defrag, and disputes.

- `knowr archive TARGET` takes a claim's ID or a page's path, and a page's subpages go with it. `knowr unarchive TARGET` brings back a claim, or every archived claim on a page and its subpages.
- It marks each claim's footnote with `archived` and the day ([05-claims.md](05-claims.md)). A page whose claims are all archived is archived, with its other text.
- Each is a change of its own: one commit on main with a change ID, no sources, and `Knowr-Decision: archived by <name>` or `unarchived by <name>`. It's listed, shown, and undone like any other change.
- **A new source that says the same** adds a new claim, as if the archived one weren't there, and the archived one stays archived. If the claim goes on an archived page, the page is back, with only the new claim showing.
- **No operation reaches an archived claim,** so an agent can't change it or bring it back.
- **A dispute** with an archived claim waits: it isn't shown or settled until the claim is back.
- **Dates:** a claim keeps the date it was recorded, archived or brought back.
- **Seeing it:** `ask` with `archived` ([10-ask.md](10-ask.md)), the Archived filters in the web UI, and the Archived part of a page.
- An archived claim whose files are no longer collected is removed like any other ([11-vacuum.md](11-vacuum.md)).

## Erasing

A person can erase a source for good. Everything else keeps its text in git; erasing takes it out.

- `knowr erase SOURCE` takes a source's path. It shows what would go and asks for the word `erase`, so it needs an interactive terminal; `--dry-run` only shows. The web UI does the same on a source.
- **What goes:** the source, and for a file's version, every older version of it. The rest follows from those:
  - **Claims that cite them,** with everything those claims said before. If a kept version of the file still has the lines a claim cites, the claim stays and cites that version. A claim that also came from another source goes too, and that source is distilled again.
  - **Checks and defrags** that quote an erased line.
  - **Open and rejected changes** with only erased sources. A distilled change that rests on an erased claim is queued again.
  - **Commit messages** that may quote any of it, which keep only what they counted.
  - **Remote-tracking branches,** failed runs, and the index, which is rebuilt.
- **What it refuses:** the newest version of a file that's still collected, since the vacuum would send it again; a version that a newer one still waits behind; a source knowr wrote itself; a git folder with local changes, another worktree, an annotated tag, or a stash; and any erase while a model is working on a change of that space.
- **The history is rewritten.** Every commit from the first with something to erase gets a new ID. The new history is written beside the old one and checked: nothing erased is in it, and every other claim is as it was. Then all branches move in one step, and the old objects are deleted.
- **Interrupted before the branches move,** it changes nothing. Interrupted after, knowr finishes it when it starts, or within its next round of upkeep. `.git/knowr-erase.json` marks one under way.
- **What was shown is what goes:** the request carries a key made from it, and is refused if it would now take out something else.
- It's recorded as a change of its own, with counts and `Knowr-Decision: erased by <name>`, and nothing about what was erased. It can't be undone.
- **What it names but leaves:** other sources and pages with some of the same lines.
- **What it can't reach:** backups, clones and remotes, other spaces, and what a model's provider was sent.
- **The logs stay as they are** ([12-interfaces.md](12-interfaces.md#access-log)). The access log keeps the IDs of what was erased and the paths of its pages, never its text. The debug log can quote it until its files go, so if there are any, erasing says which day that is.

## Review

- `knowr review` shows queued and waiting changes one at a time, oldest first, each as a block with:
  - the distill run's summary and why it's waiting, with a line saying that waiting isn't an error unless a reason says something failed;
  - where each source came from, and what the change would change, in counts;
  - notes from the distill run: lines skipped (by source line number; lines skipped as not durable share one note), conflicts, operations left out, and lines missed;
  - each source, numbered as claims cite it, folded past 15 lines (`f` shows it whole), with redactions shown;
  - the changes by page: each claim added, replaced (with what it said and why), given new sources, edited, moved (with where it was), merged (with what each claim said), archived, brought back, or removed (with why), under its section, with the source lines it cites.
- Headings are bold, and claims added, replaced, and removed are green, yellow, and red, unless `NO_COLOR` is set.
- **Actions:** approve (apply), reject (with a reason; the branch moves to `knowr/rejected/<id>`), distill again (a waiting change is queued again), or skip. A queued change's worksheet can be printed, so a session can fill it in.
- `knowr recheck [--dry-run]` decides each waiting change again under the approval rules and config as they are now, after either changes. It works from what the page commit records (the operations' names, the lines skipped, the pages and their kinds, and the reasons that depended on claims as they stood), so nothing is distilled again. One that now passes applies as `auto`; one still waiting gets its new reasons. `--dry-run` only lists what would change.
- The web UI ([12-interfaces.md](12-interfaces.md#web-ui)) shows the same things and does the same actions: approve, reject, redo, and undo, recorded as done by `owner`. It also archives and brings back claims and pages, and erases sources. It settles disputes, which the CLI doesn't.
- Review, recent, show, undo, archive, unarchive, erase, and recheck aren't offered over MCP or the network API. The CLI does them all, where review and erase require an interactive terminal, and the web UI does all but recheck, for a browser that signed in.

That's friction against an agent approving its own changes by accident, not a security boundary. An agent with a shell on the same machine could still run the CLI or edit git directly. There's no review by separate identities over the network.
