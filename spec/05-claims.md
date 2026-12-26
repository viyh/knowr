# Claims

A claim is a single-line Markdown list item that ends with a knowr footnote reference. Its footnote definition sits in a footnote block at the end of the page:

```markdown
## Key exchange

- The build box uses mlkem768x25519-sha256 for key exchange.[^kq7m2xa]

[^kq7m2xa]: raw/2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md#L1-2 | from 2026-12-12 | replaces kp2r8tc: changed after the host key rotation
```

**Claim ID:** the footnote label: `k` followed by 6 lowercase Crockford base32 characters (`0-9`, `a-z` without `i`, `l`, `o`, `u`). knowr generates IDs, never the agent, at random. When it applies operations it checks each new ID against every ID in the space, on main and on open changes, and draws again on a clash, so two claims never share one.

**Footnote body:**

```
body     = sources *( " | " field )
sources  = source *( ", " source )
source   = raw-path "#L" line [ "-" line ]
field    = "from " date
         / "until " date
         / "archived " date
         / "keeps " sources
         / "disputes " claim-id *( "," claim-id )
         / "replaces " claim-id *( "," claim-id ) ": " reason
date     = YYYY-MM-DD
```

- `from` and `until` give valid time: when the claim is true in the world. Leaving them out means "since it was recorded, until replaced."
- `archived` is the day a person archived the claim ([09-review.md](09-review.md#archiving)).
- `replaces` names the claims that this one directly replaced, with the reason: one for a replacement, and for a merge, each claim merged into it, after any it had replaced before.
- `keeps` lists the sources of what the claim keeps from the one it replaced and its own sources don't say. They show where those words came from; they don't count as support in a dispute, or toward how new the claim's sources are.
- `disputes` names claims this one contradicts. Both stand until the dispute is settled; then the loser is removed and the winner's `disputes` goes ([09-review.md](09-review.md#resolving-on-its-own)).
- Recorded time, status, strength, and the commit that made a change come from git and the index. They're never written into the page.

**Rules:**
- One claim per list item, on one line. Editors can soft-wrap it.
- People may edit a claim's text directly; the index records that as a new version of the same claim, sourced to the commit.
- A footnote reference without a definition, or the reverse, is a lint finding, not an error at read time.

