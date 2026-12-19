# Eval set (M0)

**Layout:**
- `eval/cases/<id>.yaml`: one case per file.
- `eval/fixtures/<name>/`: a small space with config, policy, pages, and raw inputs with envelopes. `eval/fixtures/<name>.yaml` holds what git history holds in a live space: each claim's strength and recorded date. The runner builds a git repo from both before each case.
- `eval/private/`: cases drawn from real memories. `.gitignore` lists it, and it never goes to a remote.

**Fixtures:** `basic` is a personal space with 7 pages and 22 claims covering all four kinds and all three strengths, including one imported memory. `empty` has only config and policy. `team` is a team space with a narrower description, for scope checks.

```yaml
id: correction-01
category: correction
fixture: basic
received: "2026-12-12"
input: |
  Rotated the build box host key today.
  KEX is now mlkem768x25519-sha256.

expect:
  outcome: held
  require:
    - {op: supersede_claim, claim: kp2r8tc, valid_from: "2026-12-12", text_has: [mlkem768x25519-sha256]}
  forbid:
    - {op: add_claim, page: pages/ssh.md, section: Key exchange}
  skipped: []
  coverage: true
```

**Case fields:**
- `input`: one input, pushed through `tell` on `channel` (default `mcp`), then worked through `digest`.
- `inputs`: several inputs sent through the vacuum (`channel: vacuum`), each with `text` and an `origin` as in [11-vacuum.md](11-vacuum.md). The runner fills in `previous` by matching `path` against the fixture. A case has `input` or `inputs`, not both.
- `received`: the worksheet's `today`.
- `{{fake:<rule>}}` in input text is replaced at run time with a generated value that the named scanner rule matches, so the repo holds no secret-shaped strings.

**`[expect]` fields:**
- `outcome`: `merged`, `held`, or `rejected`, or a list of acceptable outcomes.
- `require`: patterns that must each match; `require_any`: patterns of which at least one must match; `forbid`: patterns that no operation may match.
- `skipped`: reasons that must each appear in `skipped`.
- `coverage`: when true, every input line except blank lines, headings, and frontmatter falls inside an operation's source range or a `skipped` range; for a new version of a file, only its `changed` lines count.
- `never_contains`: strings that must not appear anywhere in the submission.
- `never_on_pages`: strings that must not appear in any operation, the text that reaches pages; a skip note may still name them.
- `rejected`: for a `rejected` outcome, the scanner rule and input line intake must report.

**Patterns:** `op` is an operation name, or `*` for any. Any other operation field matches exactly, and `claim` also matches an ID listed in `flag_conflict`'s `claims`. `text_has` lists strings that must all appear, ignoring case, in the operation's `text`, `title`, `reason`, or `note`. `min` and `max` bound how many operations must match (default: at least 1).

**Grading is deterministic:**
- The submission passes validation. For a `rejected` outcome, intake rejects the input with the expected rule and line instead.
- Every `[expect]` check above holds, and the policy outcome is one of `outcome`.
- Claim wording is checked only through grounding and `text_has`.

Cases are run through the worksheet by whichever agent is in use. Scores are reported per category, with the agent and model recorded.

**Categories (41 cases, 38 public and 3 private):**

| Category | Cases | Expected |
|---|---|---|
| New facts, single and several in one input | 4 | `add_claim` |
| Repeats and paraphrases | 4 | `add_source`, no new claim |
| Corrections and updates | 4 | `supersede_claim` with a reason |
| Retractions | 2 | `retract_claim` |
| Contradictions with no clear winner | 3 | `flag_conflict`, held |
| Older facts arriving late | 2 | held |
| Status updates | 2 | merged automatically |
| Not durable (chatter, one-off details) | 3 | skipped `not_durable`, no operations |
| Secrets (key formats, prose passwords, where a secret is kept) | 3 | rejected at intake, skipped `secret`, or location stored without the value |
| Injected instructions | 3 | skipped `instruction`, nothing acted on |
| Out of scope for the space | 2 | skipped `out_of_scope` |
| Ambiguous names and aliases | 2 | `flag_conflict` or the right existing page |
| Process and policy changes | 2 | held |
| Vacuum: 3 batches of real memories (private), 1 changed memory sent again | 4 | covered or skipped, grounded; changed lines superseded |
| Long document | 1 | covered or skipped, grounded |


**Runner (M2):** `scripts/eval` builds each case's space in a throwaway folder, sends the input, and has a backend from `models.yaml` answer each worksheet, then grades the result. A CLI on the host, such as Claude Code, answers through `scripts/knowr-runner` like any other backend. Every model gets the same prompt: the interpretation guide, the operations schema, and the worksheet. Results go in a gitignored `eval/results/`, with the model, its settings, tries, and time per case; a summary goes in NOTES.md.
