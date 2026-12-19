# Commands and settings

## Commands

Run these with the host script `./scripts/knowr`, or inside the container with `docker exec -it knowr knowr`. MCP clients get `ask`, `tell`, and `digest` as tools, over stdio or at `/mcp` on the port.

| Command | Does | From |
|---|---|---|
| `knowr ask [QUERY] [--map] [--page P] [--budget N] [--as-of DATE]` | Search, fetch a page or raw input, or show the topic map; with `--as-of`, the claims as they stood on a date | M1, M2 |
| `knowr tell [FILE\|-] [--note TEXT] [--confirm-personal-data]` | Push an input and print its receipt | M1 |
| `knowr token create\|list\|revoke\|generate` | Manage network tokens; `revoke --member NAME` revokes every token of a member | M1, M5 |
| `knowr mcp` | MCP over stdio, for local clients | M1 |
| `knowr connect CLIENT [--http]` | Print the commands or config that connect Claude Code, Claude Desktop, Codex, or agy | M5 |
| `knowr connect CLIENT --url URL --member NAME` | Print the setup that connects a member's client to a team's knowr | M5 |
| `knowr hook claude-code` | Print context for a Claude Code hook: the topic map at session start, and the notes that match each prompt | M1 |
| `knowr space list` | List spaces and their descriptions | M1 |
| `knowr space create NAME [--description TEXT] [--team]` | Make a space; a team space holds what looks like personal data for review | M5 |
| `knowr share (CLAIM... \| --text TEXT) --to SPACE [--from SPACE] [--url URL]` | Send chosen claims or text to another space, here or on another knowr, after a personal-data check | M5 |
| `knowr index --rebuild` | Rebuild the index from git | M1 |
| `knowr schema NAME` | Print a JSON Schema (`envelope`, `operations`, `receipt`, `vacuum`, or `worksheet`), or `instructions`, the interpretation guide | M1 |
| `knowr digest [--proposal ID]` | Print a worksheet, or submit operations with `--worksheet ID --ops FILE` | M2 |
| `knowr digest --model NAME [--proposal ID \| --all]` | Digest pending proposals with a model backend from `models.yaml` | M2 |
| `knowr digest --model NAME --watch [--every-space]` | Keep digesting as proposals arrive, in one space or every space | M4, M5 |
| `knowr model list` | List the model backends in `models.yaml` | M2 |
| `knowr review [--as NAME]` | Accept, reject, or send back pending and held proposals, in an interactive terminal | M2 |
| `knowr recent [--since 7d]` | List what merged lately, with counts and anything worth a look | M4 |
| `knowr show PROPOSAL` | Show one proposal, open or merged, as review does | M4 |
| `knowr revert PROPOSAL --reason TEXT` | Undo a merged proposal in a new commit; `--redo` digests its input again | M4 |
| `knowr revert --member NAME [--since 7d] --reason TEXT` | Undo what one member's agents merged lately, newest first | M5 |
| `knowr member list\|set NAME --priority N\|remove NAME` | Members' priorities in disputes | M5 |
| `knowr recheck [--dry-run]` | Decide held proposals again after the policy changes, merging what now passes | M4 |
| `knowr lint` | Check for stale claims, claims whose source has moved on, missing or ungrounded sources, duplicates, broken links, and old proposals | M3 |
| `knowr lint --worksheet` | Open proposals for the findings that need judgment, for a digest to resolve | M3 |

Commands that work on a space take `--space S`; the default is `me`. Over HTTP and MCP, a request that names no space uses the token's own: its only space, or `me` if it can read it. The full list is in [spec/12-interfaces.md](../spec/12-interfaces.md).

## Settings

`config.yaml` in the data folder holds settings for the whole instance, and knowr creates it on first start. For now it has one:

- **`timezone`:** the time zone for the dates and times knowr records and shows, such as when an input arrived and when a claim was made. knowr uses the first of: `TZ` on the run command (`-e TZ=America/Los_Angeles`), `timezone` in this file, your computer's zone if you mount it (`-v /etc/localtime:/etc/localtime:ro`, which works under Colima and on Linux), and UTC. It logs the zone it uses when it starts (`docker logs knowr`), and the vacuum and digest watchers take it from knowr.

A setting knowr can't use stops the start, and the log names the file and the problem. Each space has its own settings in `.knowr/config.yaml` (the search budget, the topic map, and how vacuumed inputs are handled) and `.knowr/policy.yaml` (what merges on its own and what waits for review). The data folder also holds `models.yaml`, for [model backends](digesting.md), and `tokens.yaml`, for [network tokens](security.md#network-access-and-tokens).

## Removing knowr

```bash
claude mcp remove --scope user knowr
docker rm -f knowr-vacuum knowr-digest
docker rm -f -v knowr
```

The second line removes the vacuum and digest watchers, if you started them. `-v` removes the container's own volumes: its socket folder, its index cache, and your data if you started knowr without `-v ~/knowr:/data`. With the folder, your spaces stay in `~/knowr`, as git repos, until you delete it. Nothing outside it was ever changed.
