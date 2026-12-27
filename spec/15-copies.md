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

## Links

A link is what a knowr gets copies over. Each is in `links.yaml` in the data folder: an ID (`l_` and 12 letters and digits), the other knowr's address, when it was made, and whether rules in its copies are rules here too (`rules`, off by default). Its token is in `link-<ID>.key` beside it, and its certificate authority, if it has one, in `link-<ID>.crt`, both with mode 0600. A link is kept only once its knowr has taken the token.

Every minute, knowr asks each linked knowr which spaces it gives, then for each one's copy. The other knowr never calls back.

- **A space it keeps itself** is never copied, which happens when a data folder was copied to a second computer. The link reports it.
- **An answer that isn't a copy of the space asked for** changes nothing. knowr checks it against the schema, and that each page's path is one, that no page or claim is there twice, that text is on one line, and that each source is in its list. One over 256 MiB is refused.

## The index of a copy

Each copy is one DuckDB file in `copies/<link>/` in the cache folder, so it isn't in backups of the data folder. A volume of its own holds them ([02-deploy.md](02-deploy.md#one-container)), so they're still there after an update while the other knowr is away. At a start, copies from a link that's gone are deleted. It has the tables and views of a space's own index, and searches read it the same way. Its sources have random names that mean nothing anywhere else, and there's no git repo behind it.

- **A new copy makes a new file,** which takes the place of the one before in one step once it's complete. Reads get the one before until then, and nothing that left the space stays in the file.
- **Vectors** of claims that stayed are brought over, and the search model reads up to 256 new ones first. More are read in the background, and searches match words, and the claims read so far, meanwhile.
- **After an update that changes the index's tables,** the index is filled again from the copy, which is in the file too. One in a format that the new version can't read is fetched again.

## Taking away

| What happens | The copies |
|---|---|
| The other knowr refuses the token | All of the link's are deleted, with their indexes and vectors |
| It no longer gives a space, or answers 403 or 404 for one | That one is deleted |
| The link is removed | All of its are deleted, with its token |
| A source is erased, or a claim changes or goes | The next copy doesn't have it |
| It can't be reached, its certificate isn't trusted, or something in front of it answers | They stay |

Only an answer in knowr's own form counts, so an error page from a proxy takes nothing away. A device that never connects again keeps what it had.
