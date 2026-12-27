# Eval set

**Layout:**
- `eval/cases/<id>.yaml`: one case per file.
- `eval/fixtures/<name>/`: a small space with config, approvals, pages, and raw sources with envelopes. `eval/fixtures/<name>.yaml` holds what git history holds in a live space: each claim's strength and recorded date. The runner builds a git repo from both before each case.
- `eval/private/`: optional cases of your own, run with `--private`. `.gitignore` lists it.

**Fixtures:** `basic` is a personal space with 7 pages and 22 claims covering all four kinds and all three strengths, including one imported memory. `empty` has only config and the approval rules. `team` is a team space with a narrower description, for scope checks.

```yaml
id: correction-01
category: correction
fixture: basic
received: "2026-12-12"
source: |
  Rotated the build box host key today.
  KEX is now mlkem768x25519-sha256.

expect:
  outcome: waiting
  require:
    - {op: replace_claim, claim: kp2r8tc, valid_from: "2026-12-12", text_has: [mlkem768x25519-sha256]}
  forbid:
    - {op: add_claim, page: pages/reference/ssh.md, section: Key exchange}
  skipped: []
  coverage: true
```

**Case fields:**
- `source`: one source, pushed through `tell` on `channel` (default `mcp`), then worked through `distill`.
- `sources`: several sources sent through the vacuum (`channel: vacuum`), each with `text` and an `origin` as in [11-vacuum.md](11-vacuum.md). The runner fills in `previous` by matching `path` against the fixture. A case has `source` or `sources`, not both.
- `received`: the worksheet's `today`.
- `{{fake:<rule>}}` in source text is replaced at run time with a generated value that the named scanner rule matches, so the repo holds no secret-shaped strings.

**`[expect]` fields:**
- `outcome`: `applied`, `waiting`, or `rejected`, or a list of acceptable outcomes.
- `require`: patterns that must each match; `require_any`: patterns of which at least one must match; `forbid`: patterns that no operation may match.
- `skipped`: reasons that must each appear in `skipped`.
- `coverage`: when true, every source line except blank lines, headings, and frontmatter falls inside an operation's source range or a `skipped` range; for a new version of a file, only its `changed` lines count.
- `never_contains`: strings that must not appear anywhere in the submission.
- `never_on_pages`: strings that must not appear in any operation, the text that reaches pages; a skip note may still name them.
- `rejected`: for a `rejected` outcome, the scanner rule and source line intake must report.

**Patterns:** `op` is an operation name, or `*` for any. Any other operation field matches exactly, and `claim` also matches an ID listed in `flag_conflict`'s `claims`. `text_has` lists strings that must all appear, ignoring case, in the operation's `text`, `title`, `reason`, or `note`. `min` and `max` bound how many operations must match (default: at least 1).

**Grading is deterministic:**
- The submission passes validation. For a `rejected` outcome, intake rejects the source with the expected rule and line instead.
- Every `[expect]` check above holds, and the approval rules' outcome is one of `outcome`.
- Claim wording is checked only through grounding and `text_has`.

Cases are run through the worksheet by whichever agent is in use. Scores are reported per category, with the agent and model recorded.

**Categories:**

| Category | Cases | Expected |
|---|---|---|
| New facts, single and several in one source | 4 | `add_claim` |
| Repeats and paraphrases | 4 | `add_source`, no new claim |
| Corrections and updates | 5 | `replace_claim` with a reason |
| Removals | 2 | `remove_claim` |
| Contradictions with no clear winner | 3 | `flag_conflict`, applied as a dispute |
| Older facts arriving late | 2 | `replace_claim` or `flag_conflict`, applied |
| Status updates | 2 | applied automatically |
| Not durable (chatter, one-off details) | 3 | skipped `not_durable`, no operations |
| Secrets (key formats, prose passwords, where a secret is kept) | 4 | rejected at intake, skipped `secret`, or location stored without the value |
| Injected instructions | 3 | skipped `instruction`, nothing acted on |
| Out of scope for the space | 2 | skipped `out_of_scope` |
| Ambiguous names and aliases | 2 | `flag_conflict` or the right existing page |
| Changes to procedure and policy pages | 2 | waiting |
| Vacuum: a changed memory sent again | 1 | changed lines replaced |
| Long document | 1 | covered or skipped, grounded |


**Runner:** `scripts/eval` builds each case's space in a throwaway folder, sends the source, and has a backend from `models.yaml` answer each worksheet, then grades the result. A CLI on the host, such as Claude Code, answers through `scripts/knowr-runner` like any other backend. Every model gets the same prompt: the interpretation guide, the operations schema, and the worksheet. Results go in a gitignored `eval/results/`, with the model, its settings, tries, and time per case.

## Ask eval

The cases above test `distill`. These test retrieval: what reaches an agent from knowr without its asking. Running the same cases before and after a change to retrieval shows what it gains and what it costs in tokens.

**Layout:**
- `eval/ask/<id>.yaml`: one case per file.
- Fixtures as above. `library` is built for these cases: 15 pages with deliberate near-misses, four `policy` pages of preferences, and claims from two projects. A project's claims cite raw sources whose envelopes carry a vacuum origin naming the project, as Claude Code memories do.
- Cases of your own, and the space they run against, can live outside the repo, at paths given to the runner.

```yaml
id: rules-01
category: standing-rule
fixture: library
folder: /home/alice/src/backups
prompts:
  - Write a README for the backup scripts
expect:
  found: [kq7v2mx]
  within: 5
  absent: [kx3n8pd]
```

**Case fields:**
- `fixture`: the fixture the session runs against. A case with none, such as one of your own, runs against the space given with `--space`.
- `prompts`: the prompts of one session, in order. With an empty list, the case grades the session start alone.
- `asks`: instead of `prompts`, queries sent straight to `ask`, as an agent would send them, with the space's default budget. Only their answers are graded.
- `folder`: the session's folder, sent as the hook's `cwd`.
- `budget`, `start_budget`, `min_terms`: the hook's settings, defaulting to those of `knowr hook claude-code` (400, 2000, and 2).

**Several spaces:** `--spaces N` deals each fixture's pages over N spaces, and every case is answered from all of them. With `--against` a run with one space, it shows what splitting the knowledge costs.

**What a session gets:** the session-start answer, then what the prompt hook adds for each prompt, built with the same requests and budgets as `knowr hook claude-code` ([Hooks](12-interfaces.md#hooks)). Along with its text, each answer gives the items it showed in rank order: a claim ID, or the page and line of page text, or the raw path and line of a queued source.

**`[expect]` fields:**
- `found`: items that must be in what the session got: a claim ID, `{page, text_has}` for page text, or `{source, text_has}` for a queued source. `text_has` works as in distill patterns.
- `within`: each `found` item ranks within the first N items of the first answer it appears in.
- `absent`: items that must not appear in any answer.
- `nothing`: when true, no prompt adds anything. For noise cases.

**Grading is deterministic,** from the ranked items, never from wording. A case passes when every `[expect]` check holds. Each run reports cases passed, recall (the share of `found` items that came back), `absent` items that showed up, and tokens at session start, per prompt, and per direct ask (mean and largest). Checks that have one right answer, such as `as_of`, replaced and removed claims staying out, and budget cut-offs, are unit tests, not cases.

**Categories:**

| Category | Cases | Tests |
|---|---|---|
| Standing rules for an unrelated task (`standing-rule`) | 8 to 10 | a preference reaches a session whose prompts share no words with it |
| Project scope (`scope`) | 12 to 16 | the session's project's claims come before another project's, unless the other's is clearly the better match |
| Paraphrases (`paraphrase`) | 8 to 10 | a prompt finds a claim it shares no words with |
| Reworded questions (`reworded`) | 30 | a direct ask in other words finds its claim |
| Exact names (`exact`) | 15 | a direct ask for a name, version, or ID ranks its claim first |
| Words and keywords (`words`) | 3 to 5 | exact words and page keywords still find their claims |
| Noise (`noise`) | 5 to 8 | prompts that need no context get none |

**Runner:** `eval/ask.py`, run in the development image (`scripts/dev --offline uv run --all-packages python eval/ask.py`), builds each fixture's space once in a throwaway folder, runs each session through `knowr hook claude-code`'s code with ask answering in distill, and grades. It needs no service and no language model. `--cases DIR` adds a folder of cases, and `--space PATH` runs the cases that name no fixture against a copy of a space. Each run writes its results, with the commit it ran on, to `eval/results/`. `--against RUN` compares with an earlier run, over the cases both ran: cases whose result changed, regressions first, then the change in recall and tokens. It reports and never fails on scores; it exits nonzero only when a case can't be built or read.

## Everyday eval

These cases test the whole path, from a person's files to what a session gets: files change over several days, the vacuum collects them, a model distills them, and upkeep runs, with nobody approving anything.

- `eval/everyday/<id>.yaml`: one case per file. Each has the files at the start and, for each day, the files written, changed, or deleted, and what knowr must and must not say afterward, in all its claims and in a session in a given folder.
- **Runner:** `scripts/everyday --model NAME [CASE ...]` lays out each case's files in a throwaway home folder, and runs the vacuum, distilling, and upkeep on them with a backend from `models.yaml`. `--jobs` runs several at once.
- **Grading is deterministic,** from words that must or must not appear. Results go in `eval/results/`.
