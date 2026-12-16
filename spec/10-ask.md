# ask

**Request:**
- `space`: defaults to the token's only space, or `me` locally.
- `query`: text to search for. Words are matched separately and ranked, so agents should add synonyms and related terms ("key algorithms cryptography ciphers signatures"). Leave it empty for a map of the whole space.
- `page`: a page path to fetch whole, instead of a query. A raw input's path works too, and returns the input with its origin.
- `map`: return matching pages and sections instead of passages (below).
- `budget`: in tokens (characters divided by 4), from 1 to 100,000; defaults to `default_budget`. It covers everything below the answer's first line.
- `as_of`: a date, to see what knowr knew then. This works from the index's history: the claims that were current at the end of that day in the service's time zone, grouped by page and section, each tagged with what has become of it since (`superseded by kxxxxxx on DATE`, `retracted on DATE`, `removed on DATE`, or `reworded on DATE`). The full-text index holds only the present, so claims are ranked by how many of the query's words they contain; with no query, every claim then is listed, by page. `as_of` doesn't combine with `page` or `map`, and unreviewed inputs aren't shown.

**How it answers:**
1. BM25 over claims, uncited text, page titles and headings, and page keywords. Frontmatter keywords count double. A match on a page's title or keywords, or on a heading, counts for everything under it, so asking about a page's subject brings in that page.
2. Results are grouped by page in score order, and in page order within a page. Each claim shows its ID, strength, and dates: `from` and `until` when the footnote gives them, otherwise the date it was recorded. Recorded and received dates are in the service's time zone ([02-deploy.md](02-deploy.md)).
3. If `include_pending` is on, matching lines from pending and held inputs follow in their own section, labeled as unreviewed, with their origin and the date they were received. An input that a newer one from the same origin replaces (the newer one's `previous` names it) is left out, so a file that changed shows only its latest version; `--page` still fetches the older one by its path. A deletion record from the vacuum is left out too, and since it names the file's last version, a deleted file isn't shown at all ([11-vacuum.md](11-vacuum.md)).
4. Results stop at the budget, followed by a "More" line listing what matched but didn't fit: each page with its number of matches ("2 more matches" for a page that's partly shown), and unreviewed inputs.

No model is involved; the calling agent reasons over the briefing.

```
ask "build box key exchange" (budget 2000, used 310)

## pages/ssh.md: SSH (knowledge)
### Key exchange
- The build box uses mlkem768x25519-sha256 for key exchange. [kq7m2xa, agent, from 2026-12-12]

## Unreviewed inputs
- raw/2026/12/2026-12-10-memory-ssh-key-pq-5b0e7f21.md (claude-code auto-memory, pending, received 2026-12-10), lines 3-4: "... / ..."

More: pages/hosts.md (2 matches)
```

## Topic map

A map shows what a space covers, so an agent that knows nothing about it can find its way. It needs no model, and each space can turn it off (`map` in the config, [04-store.md](04-store.md)).

- **No query:** `ask` returns the space's table of contents: its description, counts of pages, claims, and unreviewed inputs, then folders, pages, and their sections. Pages show their kind, number of claims, date of last change, and keywords; sections show their number of claims and keywords. If that doesn't fit the budget, sections are dropped first, then pages are summarized by folder with counts, then folders that don't fit are counted in a "More" line. Unreviewed inputs follow in the budget that's left, newest first: each with its path, origin, status, and date received, and its frontmatter `description` or else its first line, cut at 120 characters. Inputs that don't fit are counted in a "More" line by the project they came from, else their folder, else the channel for inputs that were told. Replaced versions and deleted files aren't listed.
- **A query with `map`:** the same entries, but only those that match, ranked by their best results, each with the words it matched. A page lists the words matched by its title, keywords, and text before its first heading; a section lists the words matched by its heading, claims, and text. Matching pending inputs are counted at the end.
- **Keywords:** each page and section lists its frontmatter `keywords` first, then up to `map.keywords` automatic ones: the words most particular to it compared with the rest of the space (TF-IDF over the full-text index, without stop words, numbers, or one-letter words, each shown as its most common original word). A page's automatic keywords leave out the words of its title and frontmatter keywords, and a section's leave out the words of its heading. They're computed when the index is built and never written to git. Only frontmatter keywords are searched; automatic ones are drawn from text that's searched already.
- **Summary at connect:** with `map.summary` on, the MCP server instructions end with one line per space: its description and its largest folders with page counts, about 100 tokens.
- The agent then fetches what it needs with `page` or a narrower query.

```
ask --map "key algorithms cryptography ciphers signatures" (budget 2000, used 140)

pages/policy/crypto.md: Cryptography (policy, 5 claims, changed 2026-12-05), matched: cryptography, signatures
  keywords: post-quantum, tls, x25519mlkem768, p-384, signatures
  - Key exchange (2 claims), matched: key
  - Signatures (3 claims), matched: signatures, key
pages/ssh.md: SSH (knowledge, 6 claims, changed 2026-12-12), matched: cryptography
  keywords: cryptography, remote access, host keys, mlkem768x25519-sha256
  - Key exchange (2 claims), matched: key

Unreviewed inputs: 1 match
```
