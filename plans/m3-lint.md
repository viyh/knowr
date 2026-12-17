# M3 finish: lint that finds stale claims, and a way to fix them

Approved 2026-12-16. Where this plan and the spec differ, the spec wins, and the difference is a bug in one of them.

## What went wrong

Found 2026-12-16, on a copy of the space:

- **pages/knowr/setup.md is a day out of date.** It still says the containers run `knowr:0` and gives the old build-based rebuild with `TZ` and `host-gateway`. The current facts (`viyh/knowr`, the pull-based update, no `--add-host`) landed on changelog.md as new claims, and setup.md's claims were never replaced.
- **Cause: context step 2 adds claims in page order, not by relevance.** Claims that cite an earlier version of the same file go in alphabetically by page until `worksheet_budget` (6,000 tokens) runs out.
  - The status memory for knowr had about 20 versions in a day, and over a hundred current claims cite its earlier versions, spread over eight pages.
  - At 6,000 tokens a worksheet for it stops after the first three of those pages (`truncated: true`). setup.md sorts last, so Qwen never saw its claims after they were made. It can't replace a claim it isn't shown, so it adds a new one.
  - With a 20,000-token budget, setup.md is in the worksheet. So the cause is the order, not Qwen.
- **The truncation is invisible.** The worksheet sets `truncated`, but neither the proposal's notes nor `review`, `show`, or `recent` mention it.
- **lint finds nothing anywhere in the space.** `stale` only checks age (180 days by default, 365 for knowledge and process pages). A claim from yesterday whose source has moved on passes.
- **A prototype check flags about 5% of current claims.** It flags claims none of whose cited lines are still in the newest version of their file. All are on knowr's own pages, about half of them on the changelog.
  - Some are wrong now: setup.md's image and procedure, and contradicting test counts and milestone states on milestones.md.
  - Others are still true but no longer backed by their source.
- **Why only knowr's pages:** knowr's status memory is by far the most-edited memory. Other memories have had a few versions each, so the claims that cite them still fit the budget. Any memory edited as often would drift the same way.

## Goal

- **A new version of a file shows the model the claims its changes affect first.** Claims that cite lines it changes or removes always reach the worksheet.
- **A worksheet that leaves context out says so,** on the proposal and on the review screen.
- **lint finds claims whose source has moved on.** `lint --worksheet` turns findings that need judgment into proposals that the digest watcher handles like any other, under the same policy and review.
- **The space's current findings get cleaned up that way,** and `lint` comes back clean.

## Design choices

- **Context step 2, ranked.** For an input that's a new version of a file:
  1. claims whose cited lines this input changes or removes, and claims whose cited lines were already gone from the earlier version;
  2. then the other claims that cite earlier versions, ranked by BM25 against the changed and removed lines.

  Step 3 (BM25 over the whole space) then queries the changed and removed lines too, not the whole file. A new file still uses its whole text.
- **Mapping cited lines forward.** A claim cites the version it was made from, often several versions back. Its lines are carried forward to the earlier version through difflib's equal blocks, as lint's `_refreshed` already does. One shared helper serves the worksheet and lint.
- **Truncation is recorded.** When the budget leaves out claims on pages an input names or claims citing earlier versions of its file, the digest records a policy reason, "the worksheet's budget left out N claims tied to its inputs", which `review`, `show`, and `recent` print. It doesn't hold the proposal by default; `hold.truncated` (default false) is there for anyone who wants it held.
- **Claims an input names by ID come first** in any worksheet's context.
- **New lint code `source-changed`.** A current claim, none of whose sources' cited lines survive unchanged in the newest merged version of the same origin. It's deterministic and fits the table in spec 13. It skips deleted origins, which `origin-deleted` covers, and inputs with no versions, such as tells.
- **`lint --worksheet` makes proposals, not a new kind of worksheet.**
  - It groups the findings that need judgment (`source-changed`, `origin-deleted`, `stale`, `duplicate`, and `grounding`) by the file the claims cite and opens pending proposals on the `lint` channel, at most 25 claims each, plus one for claims with no versioned file.
  - The proposal stores a small input: the flagged claims with their text and findings, and the task. Its envelope's `refers` names the newest version of the file, which the worksheet shows as another input (`i2`), already on main, so re-sourced claims cite the real file and stay checkable. Nothing from the file is copied.
  - A lint input names each claim's page only to say where it is, so its pages don't pull their other claims into context.
  - The model answers with the operations it already knows: give a claim new sources, replace it, retract it where it was wrong or duplicates another, or end it with `valid_until` where it was true and has ended (a field `supersede_claim` gains). Lint skips claims with an end date.
  - Skipping the input's own task lines as instructions doesn't raise the `instruction` hold.
  - The watcher digests these proposals, the policy decides, and `review` shows them.
- **A new source is grounded.** `add_source` is checked like new claim text: the cited lines must have the claim's checkable tokens, apart from dates, so a claim can't be pinned to a line that says something else.
- **`lint --worksheet` runs only when someone runs it,** from the CLI, like `review`. Running it on a schedule can come later.

## Steps

Each step ends with something that runs and has tests, run in Docker through `scripts/dev`. Tests use fixtures and fake backends, never real data or a real model.

### 0. A failing test

A fixture space where one file's claims spread over pages that sort before and after the claims that cite its changed line, with a small `worksheet_budget`. The test asserts that those claims are in the worksheet. It fails today.

### 1. Ranked context and the truncation note

- The ranking and the shared line-mapping helper, as above.
- The note on the proposal, and in `review`, `show`, and `recent`.
- The `hold.truncated` policy switch.
- **Check:** the eval set with Qwen, before and after, with no score lost. On a copy of the space, the worksheet for a recent version of knowr's status memory shows setup.md's claims at the default budget.

### 2. Ship it

Commit, push, run the image workflow, pull `viyh/knowr`, and recreate the three containers. These are your steps. No "Updating" doc: knowr is pre-MVP with no users yet (decision 2026-12-17).

### 3. `source-changed`

- The lint code and its tests.
- **Check:** on a copy of the space it finds the same claims as the prototype, and nothing on pages whose sources haven't changed.

### 4. `lint --worksheet`

- The proposals described above, with tests for each finding code.
- `knowr show` and `review` show which finding put each claim in the worksheet.
- **Check:** on a copy of the space, the proposal for knowr's status memory holds setup.md's claims, and Qwen replaces the wrong ones and re-sources the true ones.

### 5. Clean up the live space

You run `knowr lint --worksheet`, the watcher digests the proposals, and you review what's held. Afterward `knowr lint` should be clean, or every finding left should have a reason.

### 6. Acceptance

- In a throwaway container: a memory edited 20 times keeps its pages current, and lint stays clean.
- The spec changes below are made.

## Decisions (2026-12-16)

1. **Two status memories feed one project:** keep the status memory Claude Code keeps for the projects folder (`knowr.md`); the knowr folder's own `knowr-status.md` is deleted.
2. **`hold.truncated`:** off by default.
3. **lint --worksheet on a schedule:** later; it runs only from the CLI for now.
4. **Model for the step 5 cleanup:** Qwen, through the watcher, at most 3 rounds; if more than about 20 claims are still flagged after that, one claude pass, on the user's OK.
5. **Keeping a claim whose source moved on (history such as an old rebuild note):** end it with a date. `supersede_claim` takes an optional `valid_until`, the lint worksheet tells the agent to end rather than retract a claim that was true and has ended, and lint skips claims with an end date.
6. **Eval case vacuum-01:** its expectation was wrong, not the changed-lines rule. It no longer requires `add_source` for an unchanged line, and eval coverage counts only a new version's `changed` lines (spec/14-eval.md).

## Risks

- **Ranking by changed lines could hide claims that a whole-file BM25 would have found,** for example when a memory is rewritten top to bottom. Tier 2 and step 3 still fill the rest of the budget, and the eval run in step 1 is the check.
- **`source-changed` could be noisy for memories reworded often.** The prototype found under 100, but it's a single day of history. Rewording without changing facts still leads to a re-source, which is cheap.
- **Proposals that refer to a raw file already on main are new.** The index, `revert`, and the late-fact check assume each proposal brings new inputs, and step 4's tests have to cover each.

## Spec changes this plan needs

- **07-tell-digest.md, "Choosing context":** step 2 ranked as above; step 3 queries the changed and removed lines for a new version; truncation is recorded on the proposal.
- **09-policy-review.md:** `hold.truncated`; the `lint` channel's proposals under the policy.
- **13-index-lint.md:** the `source-changed` code in the table; `lint --worksheet` replaces "Later, ..." with how it works.
- **12-interfaces.md:** `knowr lint [--space S] [--worksheet]`.
