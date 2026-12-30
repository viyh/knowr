# ask

**Request:**
- `space`: its name or ID; without one, the caller's own default ([04-store.md](04-store.md#spaces)).
- `query`: text to search for. Words are matched separately and ranked, and claims are also matched by meaning (below). Each call should ask about one topic, in plain words ("how container images are tagged"). Leave it empty for a map of the whole space.
- `page`: a page path to fetch whole, instead of a query. Its first lines name the rest of its subject: its subpages, or for a subpage, its main page ([04-store.md](04-store.md#pages)). A raw source's path works too, and returns the source with its origin.
- `map`: return matching pages and sections instead of passages (below).
- `budget`: in tokens (characters divided by 4), from 1 to 100,000; defaults to `default_budget`. It covers everything below the answer's first line.
- `as_of`: a date, to see what knowr knew then. This works from the index's history: the claims that were current at the end of that day in the service's time zone, grouped by page and section, each tagged with what has become of it since (`replaced by kxxxxxx on DATE`, `removed on DATE`, `archived on DATE`, or `reworded on DATE`). The full-text index holds only the present, so claims are ranked by how many of the query's words they contain; with no query, every claim then is listed, by page. `as_of` doesn't combine with `page` or `map`, and queued sources aren't shown.
- `archived`: with a query or `page`, also show what's archived, tagged `archived` ([09-review.md](09-review.md#archiving)). Without it, an archived page is refused, and a page is returned without its archived claims.
- `agent`: the session's agent, `claude-code`, `codex`, `agy`, or `copilot`, so the standing rules it loads itself come last (below). Hooks send it. Without it, knowr goes by the program that asks, then by its client's name: whichever starts like one of these agents' own names.
- `folder`: the folder an agent's session is in, as an absolute path, so what belongs to its project ranks higher (below). Hooks send it. It works with a query or alone, not with `page`, `map`, or `as_of`.

**How it answers:**
1. BM25 over claims, uncited text, page titles and headings, and page keywords. Everyday words such as "the", "looks", and "don't" don't count. Frontmatter keywords count double. A match on a page's title or keywords, or on a heading, counts for everything under it, so asking about a page's subject brings in that page.
2. Results are grouped by page in score order, and in page order within a page. Each claim shows its ID, strength, and dates: `from` and `until` when the footnote gives them, otherwise the date it was recorded. A claim in an open dispute also says `disputed with` and the IDs of the claims on the other side. Recorded and received dates are in the service's time zone ([02-deploy.md](02-deploy.md)).
3. If `include_queued` is on, matching lines from queued and waiting sources follow in their own section, labeled as queued, with their origin and the date they were received. A source that a newer one from the same origin replaces (the newer one's `previous` names it) is left out, so a file that changed shows only its latest version; `--page` still fetches the older one by its path. A deletion record from the vacuum is left out too, and since it names the file's last version, a deleted file isn't shown at all ([11-vacuum.md](11-vacuum.md)).
4. Results stop at the budget, followed by a "More" line listing what matched but didn't fit: each page with its number of matches ("2 more matches" for a page that's partly shown), and queued sources.
5. Last, "Not mentioned anywhere" lists up to 10 of the query's words that nothing in the space has. It's left out when `min_terms` is above 1 and when nothing matched.

No language model is involved; the calling agent reasons over the briefing.

```
ask "build box key exchange" (budget 2000, used 310)

## pages/reference/ssh.md: SSH (reference)
### Key exchange
- The build box uses mlkem768x25519-sha256 for key exchange. [kq7m2xa, agent, from 2026-12-12]

## Queued sources
- raw/2026/12/2026-12-10-memory-build-box-5b0e7f21.md (claude-code auto-memory, queued, received 2026-12-10), lines 3-4: "... / ..."

More: pages/reference/hosts.md (2 matches)
```

## Searching by meaning

A query also finds claims that say the same thing in other words. A search model turns each claim and query into a vector, and close vectors have close meanings.

- **The model:** by default the one in the image, MongoDB's mdbr-leaf-ir, which runs on the CPU, never uses the network, and reads English. An `embeddings` model in `models.yaml` can be chosen instead, for every space ([04-store.md](04-store.md#models)).
- **What it finds:** the 20 claims closest to the query, down to the model's cutoff, or its `notes_cutoff` when `min_terms` is above 1, as for notes on a prompt. Those claims don't need `min_terms` words.
- **Cutoffs:** 0.25 and 0.40 for the model in the image. For another, knowr compares sample questions with sample passages, and puts the cutoffs 25% and 70% of the way from the average score of those that don't belong together to that of those that do. `cutoff` and `notes_cutoff` in the model's entry replace them.
- **Order:** claims and text with every word of the query come first, ranked by words. The rest are merged by their rank in each list, with meaning counting 8 times as much as words.
- **Weak matches:** a claim less than 70% as close to the query as the closest one is left out, even if there's room in the budget. When no claim reaches the cutoff, the cutoff takes the closest one's place. A claim with every word of the query stays, unless `min_terms` is above 1, and so do claims the model hasn't read yet, uncited text, and queued sources.
- **Tag:** a claim found only by meaning says `by meaning` in its tag, so an agent can tell a loose match from an exact one.
- **Words only:** uncited text, queued sources, `map`, and `as_of`.
- **While claims are read:** new claims are read in the background when there are more than 256, or when a server runs the model. Until then, `ask` finds by meaning the ones that have been read.
- **Without the model:** `ask` matches words only when `search.enabled` is off, there's no `KNOWR_SEARCH_MODEL` for the model in the image, or the model can't load or answer. In the last case, the log and the Health page say so, and a server isn't asked again for a minute.

## Several spaces

An agent on a device gets several spaces: the device's own, those shared with it, and its user's. With no space named, `ask` answers from all of them at once, in that order, within one budget. From one space, nothing below applies.

- **Which space:** each page's path has its space's name in front, in a heading, a map, and the "More" line: `## kiln-app: pages/reference/glazes.md: Glazes (reference)`.
- **Order:** closeness in meaning is compared across spaces, and so are the 20 closest claims and the limit for weak matches. How well words match can't be compared, so each space ranks its own matches by words, and the lists are merged by rank. Where ranks are equal, the claim closer in meaning comes first, and one that belongs to the session's project counts 1.25 times as close. With no search model, the higher score comes first. A map's pages are merged by rank too.
- **What the device shared itself** ([16-sharing.md](16-sharing.md)) is found in its own space, so a search leaves out the same in a shared one: a claim that's there only from that device. Everything stays when a space is named, or the device's own isn't asked. The map and a page leave nothing out.
- **"Not mentioned anywhere"** lists the words that none of the spaces has.
- **`page`** is looked up in each space. If more than one has it, the answer is an error that names them, and the request has to name one.
- **`as_of`** ranks the claims of every space together.
- **The session's project** is the nearest folder that any of the spaces knows. A source whose project is only a folder's name, with no path, can be from any folder with that name.
- **With no query,** the standing rules of every space come first. They keep the order below, and within each kind they go by space: the device's own, then shared ones by name, then the user's. When they're from more than one kind of space, the line above them says which hold: "Where two disagree, laptop1's hold over crew's, and those over alice's". Then comes each space's table of contents, sharing the budget that's left. What a small one doesn't need goes to the others.
- **A shared space that holds pages** ([16-sharing.md](16-sharing.md)) has no past claims, archived claims, or sources either, and what's in it is never a rule.
- **A copy** of a space that another device keeps has no past claims, archived claims, or sources. `as_of`, `archived`, and a source's path say so, and name the device that keeps it. Its rules are only notes unless they're allowed to be rules here. Once it's a week since the copy was last known to be current, an answer from it ends with its age: "kiln-app is a copy from 9 days ago; laptop1 keeps the space." That line is within the budget.
- **Settings:** the default budget is the first space's. `include_queued` and `map` are each space's own.

## The session's project

With `folder`, ask finds the session's project and ranks what belongs to it higher. It only reorders: nothing is added that didn't match, and nothing is hidden.

- **What belongs to a folder:** pages whose title or file name has the folder's name as whole words, claims with a source collected from that folder, and queued sources collected from it. A source's folder is its origin's `project`, compared the way Claude Code names a project's folder (every character but letters and digits as a dash).
- **Which folder:** the session's own, or the nearest one above it that anything belongs to. For a folder above, a name counts only when some page's title or file name is exactly it. When there's none, nothing changes.
- **With a query:** those items score 1.25 times as much, by words and by meaning, unless the query names a project collected from a folder beside this one.
- **With no query:** when the topic map has no room for every page, it lists up to 10 of the project's pages by name, before the folders, if they fit.

**In a public folder,** whose files other people can read, a session gets the standing rules and what belongs to its project, and nothing else. A prompt finds only the project's claims, text, and queued sources. The project is the session's folder, or one above it that's still in the public one, and a page belongs to it only if its title or file name is exactly the folder's. After the rules, a new session lists only the project's pages, up to 10 from each space, in place of the table of contents. Words found nowhere aren't named.

## Topic map

A map shows what a space covers, so an agent that knows nothing about it can find its way. It needs no model, and each space can turn it off (`map` in the config, [04-store.md](04-store.md)).

- **No query:** `ask` starts with the space's standing rules, grouped by page and section and tagged as passages are, under a line that says where they're from, such as "Standing rules, from this project's own page and the space's policy pages:". From several spaces, it also says which hold where two disagree ([below](#several-spaces)). Only claims that can be rules are among them ([09-review.md](09-review.md#who-sets-rules)). They come in this order, each kind in page order:
  1. In a session whose folder belongs to a project ([12-interfaces.md](12-interfaces.md)), the project's own rules: the claims in `Rules` sections that are on the page whose file is named for the project's folder, or that came from the project's files.
  2. What a person wrote: claims on any page that cite a file they write for every project or one of this project's own (a label in `user_files`), and those on `policy` pages that they told knowr themselves (trust `user`).
  3. The other claims on `policy` pages.
  4. The claims that cite instructions the session's agent loads itself, such as `~/.claude/CLAUDE.md` in Claude Code, from the device the session is on. The same file from another device is among those in 2.

  They get at most half the budget; rules that don't fit are counted by page in a "More" line, and if not even that fits, the rules are left out. Then it returns the space's table of contents, in the budget that's left: its description, counts of pages, claims, and queued sources, then folders, pages, and their sections. Pages show their kind, number of claims, date of last change, and keywords; sections show their number of claims and keywords. If that doesn't fit the budget, sections are dropped first, then pages are summarized by folder with counts, then folders that don't fit are counted in a "More" line. Queued sources follow in the budget that's left, newest first: each with its path, origin, status, and date received, and its frontmatter `description` or else its first line, cut at 120 characters. Sources that don't fit are counted in a "More" line by the project they came from, else their folder, else the channel for sources that were told. Replaced versions and deleted files aren't listed.
- **A query with `map`:** the same entries, but only those that match, ranked by their best results, each with the words it matched. A page lists the words matched by its title, keywords, and text before its first heading; a section lists the words matched by its heading, claims, and text. Matching queued sources are counted at the end.
- **Keywords:** each page and section lists its frontmatter `keywords` first, then up to `map.keywords` automatic ones: the words most particular to it compared with the rest of the space (TF-IDF over the full-text index, without stop words, numbers, or one-letter words, each shown as its most common original word). A page's automatic keywords leave out the words of its title and frontmatter keywords, and a section's leave out the words of its heading. They're computed when the index is built and never written to git. Only frontmatter keywords are searched; automatic ones are drawn from text that's searched already.
- **Summary at connect:** with `map.summary` on, the MCP server instructions end with one line per space: its description and its largest folders with page counts, about 100 tokens.
- The agent then fetches what it needs with `page` or a narrower query.

```
ask --map "container images registry tags builds" (budget 2000, used 140)

pages/policy/containers.md: Containers (policy, 5 claims, changed 2026-12-05), matched: container, tags
  keywords: docker, tags, base, digest, scanning
  - Registry (2 claims), matched: registry
  - Tags (3 claims), matched: tags, images
pages/reference/ci.md: CI (reference, 6 claims, changed 2026-12-12), matched: builds
  keywords: builds, pipelines, runners, cache
  - Publishing (2 claims), matched: images

Queued sources: 1 match
```
