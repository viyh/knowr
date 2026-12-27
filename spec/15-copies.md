# Copies

A knowr can have read-only copies of spaces that a knowr on another device keeps. It answers from them when the other one is away. One knowr keeps each space: it takes in its sources, distills them, and changes its claims. A copy only follows.

## What's in a copy

`GET /v0/s/{space}/copy` returns one, as [`copy.schema.json`](../src/knowr/schemas/copy.schema.json) describes. It's made from the space's index ([13-index-lint.md](13-index-lint.md#index-duckdb-rebuildable)) for each request.

- **The space:** its ID, name, and description, its `ask.default_budget` and `map` settings, and the labels of the files a person writes.
- **Each current claim:** its ID, text, page, section, strength, the date it was recorded, its valid time, the current claims it disputes, and whether a person wrote it on the page.
- **Each page with a current claim:** its path, title, keywords, and the date it changed.
- **Each source a claim comes from:** its author's name, tool, device, label, trust, dates, whether it can set rules, and the name of its project's folder. The claims name it by its place in a list.

**What's never in one:** a source's text, path, or name, line numbers, notes, queued sources, archived claims, what a claim said before or why it changed, and text on a page that isn't a claim.

- A project is named by its folder alone, without the folders it's in. Claude Code names a project by its whole path with a dash for every slash, so where its folder's name starts can't be told from that. It's named only when a project collected under its path is the same one, and is left out otherwise.
- A file on the device that keeps the space has no device in the index. In a copy, it has that device.

## Fetching

- **The permission** is `copy`, and only a client of type `copy` can have it. It can fetch copies of its spaces and list them, and nothing else ([03-security.md](03-security.md#clients)). Its user needs to be able to ask.
- **Unchanged copies aren't sent.** The answer's `ETag` is a hash of the copy, and a request whose `If-None-Match` names it gets 304. A change that a copy has no part of, such as a new source, doesn't change it.
- **Over the network,** it's HTTPS with TLS 1.3. A link can trust a certificate authority of its own, as well as the usual ones.

## The index of a copy

Each copy is one DuckDB file in `copies/<link>/` in the cache folder, so it isn't in backups of the data folder, and a new container without a volume there fetches it again. It has the tables and views of a space's own index, and searches read it the same way. Its sources have random names that mean nothing anywhere else, and there's no git repo behind it.

- **A new copy makes a new file,** which takes the place of the one before in one step once it's complete. Reads get the one before until then, and nothing that left the space stays in the file.
- **Vectors** of claims that stayed are brought over, and the search model reads up to 256 new ones first. More are read in the background, and searches match words, and the claims read so far, meanwhile.
- **After an update that changes the index's tables,** the copy is fetched again.
