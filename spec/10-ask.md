# ask

**Request:**
- `space`: defaults to the token's only space, or `me` locally.
- `query`: text to search for. Words are matched separately and ranked, so agents should add synonyms and related terms ("key algorithms cryptography ciphers signatures"). Leave it empty for a map of the whole space.
- `page`: a page path to fetch whole, instead of a query.
- `map`: return matching pages and sections instead of passages (below).
- `budget`: in tokens; defaults to `default_budget`.
- `as_of`: a date, to see what knowr knew then. This works from the index's history.

**How it answers:**
1. BM25 over claims, uncited text, page titles and headings, and page keywords. Frontmatter keywords count extra.
2. Results are grouped by page in score order. Each claim shows its ID, strength, and dates.
3. If `include_pending` is on, matching lines from pending and held inputs follow in their own section, labeled as unreviewed.
4. Results stop at the budget, followed by a "More" line listing pages that matched but didn't fit.

No model is involved; the calling agent reasons over the briefing.

```
ask "build box key exchange" (budget 2000, used 310)

## pages/ssh.md: SSH (knowledge)
### Key exchange
- The build box uses mlkem768x25519-sha256 for key exchange. [kq7m2xa, agent, from 2026-12-12]

## Unreviewed inputs
- raw/2026/12/2026-12-10-memory-ssh-key-pq-5b0e7f21.md (claude-code memory, pending), lines 3-4: "..."

More: pages/hosts.md (2 matches)
```

## Topic map

A map shows what a space covers, so an agent that knows nothing about it can find its way. It needs no model, and each space can turn it off (`map` in the config, [04-store.md](04-store.md)).

- **No query:** `ask` returns the space's table of contents: folders, pages, and their sections, each with its kind, number of claims, date of last change, and keywords. If that doesn't fit the budget, sections are dropped first, then pages are summarized by folder with counts.
- **A query with `map`:** the same entries, but only those that match, ranked by their best results, each with the words it matched. Matching pending inputs are counted at the end.
- **Keywords:** each page and section lists its frontmatter `keywords` first, then up to `map.keywords` automatic ones: the words most particular to it compared with the rest of the space (TF-IDF over the full-text index, without stop words, each shown as its most common original word). They're computed when the index is built and never written to git.
- **Summary at connect:** with `map.summary` on, the MCP server instructions end with one line per space: its description and its largest folders with page counts, about 100 tokens.
- The agent then fetches what it needs with `page` or a narrower query.

```
ask --map "key algorithms cryptography ciphers signatures" (budget 2000, used 140)

pages/policy/crypto.md: Cryptography (policy, 5 claims, changed 2026-12-05)
  keywords: post-quantum, tls, x25519mlkem768, p-384, signatures
  - Key exchange (2 claims), matched: key
  - Signatures (3 claims), matched: signatures, key
pages/ssh.md: SSH (knowledge, 6 claims, changed 2026-12-12)
  keywords: cryptography, remote access, host keys, mlkem768x25519-sha256
  - Key exchange (2 claims), matched: key, cryptography

Unreviewed inputs: 1 match
```
