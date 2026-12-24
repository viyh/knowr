# Commands and settings

## Starting knowr

```bash
docker run -d --name knowr -v ~/knowr:/data -p 127.0.0.1:8767:8767 viyh/knowr
```

`-v` keeps your data in `~/knowr`, and `-p` lets this computer, and no other, open the web UI. If you give the container another name, add `-e KNOWR_CONTAINER=NAME` too, so the commands knowr shows you use it.

**On Linux,** Docker keeps each folder's real owner, so make the folder first and run knowr as yourself:

```bash
mkdir -p ~/knowr
docker run -d --name knowr --user "$(id -u):$(id -g)" -v ~/knowr:/data -p 127.0.0.1:8767:8767 viyh/knowr
```

**The scripts** named in these docs, such as `./scripts/knowr-vacuum`, are in this repo:

```bash
git clone https://github.com/viyh/knowr.git && cd knowr
```

## Commands

Run these inside the container with `docker exec -it knowr knowr`, or with the host script `./scripts/knowr`, which does that for you.

To type just `knowr` anywhere, link the script into a folder on your `PATH`. Run these in your copy of the repo, then open a new terminal. If `~/.local/bin` is already on your `PATH`, skip the last line.

On macOS, with zsh:

```zsh
mkdir -p ~/.local/bin
ln -s "$PWD/scripts/knowr" ~/.local/bin/knowr
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile
```

On Linux, with bash:

```bash
mkdir -p ~/.local/bin
ln -s "$PWD/scripts/knowr" ~/.local/bin/knowr
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
```

MCP clients get `ask`, `tell`, and `process` as tools, over stdio or at `/mcp` on the port.

| Command | Does |
|---|---|
| `knowr ask [QUERY] [--map] [--page P] [--budget N] [--as-of DATE]` | Search, fetch a page or raw source, or show the standing rules and topic map; with `--as-of`, the claims as they stood on a date |
| `knowr tell [FILE\|-] [--note TEXT] [--confirm-personal-data]` | Push a source and print its receipt |
| `knowr token create\|list\|revoke\|generate` | Manage network tokens; `revoke --member NAME` revokes every token of a member (unstable) |
| `knowr mcp` | MCP over stdio, for local clients |
| `knowr connect CLIENT [--http]` | Print the commands or config that connect Claude Code, Claude Desktop, Codex, or agy |
| `knowr connect CLIENT --url URL --member NAME` | Print the setup that connects a member's client to a team's knowr (unstable) |
| `knowr hook <claude-code\|codex\|agy>` | Print context for an agent's hook: the standing rules and topic map at session start, and the notes that match each prompt |
| `knowr space list` | List spaces and their descriptions |
| `knowr space create NAME [--description TEXT] [--team]` | Make a space; a team space redacts what looks like personal data (`--team` is unstable) |
| `knowr share (CLAIM... \| --text TEXT) --to SPACE [--from SPACE] [--url URL]` | Send chosen claims or text to another space, here or on another knowr, after a personal-data check (unstable) |
| `knowr index --rebuild` | Rebuild the index from git |
| `knowr schema NAME` | Print a JSON Schema (`envelope`, `operations`, `receipt`, `vacuum`, `preset`, or `worksheet`), or `instructions`, the interpretation guide |
| `knowr process [--change ID]` | Print a worksheet, or submit operations with `--worksheet ID --ops FILE` |
| `knowr process --model NAME [--change ID \| --all]` | Process unprocessed changes with a model backend from `models.yaml` |
| `knowr process --watch [--every-space]` | Keep processing as changes arrive, with the model chosen with `knowr model use`, in one space or every space (`--every-space` is unstable) |
| `knowr model list` | List the model backends in `models.yaml`, and which one processes |
| `knowr model use [NAME]` | Choose the model that processes unattended, or show it |
| `knowr model use --search [NAME]` | Choose the [model that searches](search.md) by meaning, or show it |
| `knowr review [--as NAME]` | Approve, reject, or send back unprocessed and waiting changes, in an interactive terminal |
| `knowr ui` | Print a link that signs a browser in to the [web UI](#web-ui) |
| `knowr recent [--since 7d]` | List what applied lately, with counts and anything worth a look |
| `knowr show CHANGE` | Show one change, open or applied, as review does |
| `knowr undo CHANGE --reason TEXT` | Undo an applied change in a new commit; `--redo` processes its source again |
| `knowr undo --member NAME [--since 7d] --reason TEXT` | Undo what one member's agents applied lately, newest first (unstable) |
| `knowr member list\|set NAME --priority N\|remove NAME` | Members' priorities in disputes (unstable) |
| `knowr recheck [--dry-run]` | Decide waiting changes again after the approval rules change, applying what now passes |
| `knowr pause vacuum\|process [--folder NAME]` | Make the vacuum, one folder of it, or processing wait until it's resumed, even after a restart |
| `knowr resume vacuum\|process [--folder NAME]` | Let what's paused go on |
| `knowr restart vacuum\|process` | Restart a watcher, which also has a model try failed changes again |
| `knowr lint` | Check for stale claims, claims whose source has moved on, missing or ungrounded sources, duplicates, broken links, and old changes |
| `knowr lint --worksheet` | Open changes for the findings that need judgment, for a processing run to resolve |

Commands that work on a space take `--space S`; the default is `me`. Over HTTP and MCP, a request that names no space uses the token's own: its only space, or `me` if it can read it. The full list is in [spec/12-interfaces.md](../spec/12-interfaces.md).

## Web UI

A local web page to add something new, review what's waiting, see and undo what applied, settle disputes, browse and search every page, and check knowr's health. How to use it is explained in the page itself.

**Its port.** The web UI is at port 8767, which nothing outside the container can reach until you publish it, as [the command above](#starting-knowr) does. Publish it on `127.0.0.1` only. For another port, give the same number in all three places: `-e KNOWR_UI_PORT=9767 -p 127.0.0.1:9767:9767`. To turn the web UI off, start knowr with `-e KNOWR_UI_PORT=`.

If knowr is already running without the port published, remove the container first (`docker rm -f knowr`) and start it again with the options you used before plus `-p`. Your data stays in `~/knowr` if you started it with `-v ~/knowr:/data`; if you didn't, copy it out first with `docker cp knowr:/data ~/knowr`.

**Sign in.** There's no password. This prints a link; open it in a browser on the same machine:

```bash
docker exec knowr knowr ui
```

- The link works once, within 10 minutes. Run the command again for a new one, or to sign in another browser.
- A browser stays signed in for 30 days, or as long as you set, or until you sign out. **Sign out all browsers**, on the Configuration page, ends every one.
- Anyone who can run `docker exec` can sign in, which is the same access the CLI has. More is in [Security](security.md#security).

**Start on Home.** It shows what needs you, such as changes waiting for approval, disputes, and changes a model couldn't finish; what's happening now, including sources that aren't processed yet; and what changed last. In an empty space it lists first steps instead.

**Narrow a search.** Above the results you can keep only claims or unprocessed sources, one type of page, or what's from the last day to the last year. **Exact** finds only text with exactly what you typed, as quotes do. **Related** also finds claims [by meaning](search.md), and is on until you turn it off. Turning one on turns the other off.

**Check on it.** The Health page shows whether everything is working, updated live: which model searches and how many claims it has read, what the model is processing, what the vacuum sent, which agents are connected, how much CPU and memory knowr uses, how much memory the model uses in Ollama, and recent activity. It needs no setup, and it starts over when knowr restarts. You can also choose the models that search and process, pause, resume, and restart processing and the vacuum, pause one of the vacuum's folders, disconnect a local agent's session, and revoke a token. **Connect an agent**, under Connections, shows the command for the agent you pick.

**Help agents find a page.** Its keywords are other words for what it covers, such as broader topics and other names. Change them at the top of the page; each save is a commit in the space's git repo.

**Change settings.** The Configuration page has every setting below, the models that can process or search, and the folders the vacuum collects. It edits the same files you can edit yourself, and keeps your comments. A change that loosens a check, or sends text or a key somewhere new, says so and asks first. It can also restart knowr, which takes a few seconds.

## Settings

Each of these can be changed on the web UI's Configuration page or in its file. `config.yaml` in the data folder holds settings for the whole instance, and knowr creates it on first start:

- **`timezone`:** the time zone for the dates and times knowr records and shows, such as when a source arrived and when a claim was made. knowr uses the first of: `TZ` on the run command (`-e TZ=America/Los_Angeles`), `timezone` in this file, your computer's zone if you mount it (`-v /etc/localtime:/etc/localtime:ro`, which works under Colima and on Linux), and UTC. It logs the zone it uses when it starts (`docker logs knowr`), and the vacuum and process watchers take it from knowr. A change takes effect when knowr restarts.
- **`process.model`:** the model in `models.yaml` that [processes unattended](processing.md#processing-unattended). `knowr model use` and the web UI set it, and leave the rest of the file as it is.
- **`process.interval`:** how often it checks for changes to process, such as `60s`, the default, or `5m`. A change takes effect within seconds, unless the watcher was started with `--interval`, which is used instead.
- **`web_ui.sign_in_lasts`:** how long a browser stays signed in to the web UI, such as `12h`, `30d`, the default, or `8w`. It applies to each browser from its next sign-in; to end the current ones, use **Sign out all browsers**.
- **`search.enabled` and `search.model`:** whether searches use a [search model](search.md), and which one: `built-in`, the default, or one in `models.yaml`.

A setting knowr can't use stops the start, and the log names the file and the problem. Each space has its own settings in `.knowr/config.yaml` (the search budget, the topic map, how changes are processed, how vacuumed sources are handled, and when lint lists an open change) and `.knowr/approvals.yaml` (what applies on its own and what waits for review). `.knowr/secrets.yaml`, which is optional, adds secret formats to look for and values to allow. Saving a space's settings in the web UI commits them to its git repo; if you edit the files yourself, commit them too.

The data folder also holds `models.yaml`, for models that [process](processing.md) and [search](search.md), `vacuum.yaml`, for [the vacuum's folders](vacuum.md), `tokens.yaml`, for [network tokens](security.md#network-access-and-tokens), and `sessions.json`, for signed-in browsers.

## Removing knowr

```bash
claude mcp remove --scope user knowr
docker rm -f knowr-vacuum knowr-process
docker rm -f -v knowr
```

The second line removes the vacuum and process watchers, if you started them. `-v` removes the container's own volumes: its socket folder, its index cache, and your data if you started knowr without `-v ~/knowr:/data`. With the folder, your spaces stay in `~/knowr`, as git repos, until you delete it. Nothing outside it was ever changed.
