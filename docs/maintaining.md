# Maintaining knowr

## Check that it's working

The web UI's **Health** page shows each part's status, live. From a terminal:

```bash
docker logs knowr
docker logs knowr-distill
docker logs knowr-vacuum
```

The last two exist only if you started [unattended distilling](distill.md#leave-it-running) and [the vacuum](vacuum.md). These logs never hold passwords, tokens, or what a source says.

## See what was used

knowr keeps an access log in `logs/access` in the data folder: one line of JSON for everything it's asked or does, with when, by which client, and the claims and pages it touched. It never has what was asked or answered. It's kept for a year (`logs.keep`), a file for each day.

- **To look through it,** open **Activity** in the web UI. It starts with what agents and people did in the last 7 days. Choose a longer period, an action, a client, a space, or only what was refused or failed, or search for a page, a claim, a session, or a client. The chart shows how many records match over that period. Click a line for everything that was kept of it.
- **To tell clients apart,** each has [an ID of its own](connecting-agents.md#each-agents-id-and-token), next to its name. Each line also has the user it belongs to.
- **To find what's out of date,** open **Pages** and sort by **Least used**. Each page and claim also says when it was last used. That goes back only as far as the log does, so give a new log a few weeks. knowr never archives anything because it isn't used.

Any tool that reads JSON Lines can search it too. With [DuckDB](https://duckdb.org/), this lists the claims that agents and people used most:

```bash
duckdb -c "SELECT claim, count(*) AS uses, max(time) AS last FROM (SELECT unnest(claims) AS claim, time FROM read_json('$HOME/knowr/logs/access/*/*/*.jsonl') WHERE action = 'ask' AND trigger IN ('call', 'prompt') AND outcome = 'ok') GROUP BY claim ORDER BY uses DESC LIMIT 20"
```

Leaving out the `session` and `auto` triggers leaves out session starts and what knowr does on its own. `knowr schema access` describes every field.

**To see questions and answers too,** such as to find out why a search missed something, turn on **Debug log** on the Configuration page's General tab, or set `logs.debug`. It keeps them in `logs/debug` for a week (`logs.keep_debug`), each with the `id` of its line in the access log, and Activity shows and searches them. It holds your prompts and quotes your notes, so turn it off when you're done.

## Update

This gets the newest version and starts it with the options you had. It does the same for the vacuum and distilling, if they're running, and for the `knowr` command itself:

```bash
knowr update
```

- **If the new version doesn't start,** it shows the end of the log and goes back to the version you had.
- **A change being distilled finishes first,** which can take a few minutes.
- **A hosted model with no spaces picked distills nothing,** and one chosen in an older version has none. After the update, [pick the spaces it's sent](distill.md#pick-what-a-hosted-model-is-sent).
- **Pages that devices shared with a space made by `knowr space create`** stay in it as they are, since devices don't share pages with that kind of space. To take them out, [erase the source](using-knowr.md#erase-a-source-for-good) that their claims name. Then [share the pages](spaces.md#share-pages) with a space that `knowr sharing create` makes.
- **If a device with a knowr of its own shares pages with another one,** update the one that keeps the shared space first, or both together. Until it's updated, an older one may refuse what the device shares, and doesn't hear that it stopped sharing something. The Health page on the device says so.
- **It changes nothing** if knowr is up to date, or was started with an option it can't repeat, which it names. Docker Compose has its own way to update.
- **To change to another image,** such as the latest development build, add `--image viyh/knowr:develop`.
- **To go back to an older version,** see [below](#go-back-to-an-older-version).
- **If agents have no port to connect to,** it opens 8765 on this computer, or the one you name with `--agent-port PORT`.

If `knowr update` can't do it, get the new version and [replace the container](#change-a-port-or-another-option):

```bash
docker pull viyh/knowr
```

### Go back to an older version

`knowr update --image` with an older version's tag starts that one with the same data. It doesn't start if a file has something it doesn't know, and says which. To use that version anyway, [restore](#back-up-and-restore) a copy of your data from when you last ran it.

## Start and stop

```bash
knowr stop
knowr start
```

`knowr stop` stops all three containers, and they stay stopped until `knowr start`, even if Docker restarts. `knowr start` starts knowr, the vacuum if it has folders, and distilling if a model is chosen, and says what isn't running and why. Run it again after choosing a model in the web UI, or adding a folder for the vacuum or a model's key. If a watcher starts for the first time, it asks you to sign in.

## Change a port or another option

Docker sets these when it makes a container, so replace it. Your data stays in `~/knowr`, with your users and clients. **If you started knowr without `-v ~/knowr:/data`, [move your data to a folder](#move-your-data-to-a-folder) first,** since this removes it.

```bash
knowr stop
docker rm -v knowr
docker run --rm viyh/knowr knowr install --port 9767 --agent-port 9765 | sh
knowr start
```

The last line starts the vacuum and distilling again. After changing the port for agents, run `knowr connect AGENT --apply` again for each one. For an option that `install` doesn't have, use [your own `docker run`](getting-started.md#without-the-installer) in its place. To turn the web UI off, add `-e KNOWR_UI_PORT=` to that, and leave out `-p`.

## Back up and restore

Everything that can't be rebuilt is in `~/knowr`. Turn on [read-only mode](#keep-anything-from-changing) while you copy it, so nothing changes partway. Agents still get answers:

```bash
knowr read-only on
cp -Rp ~/knowr ~/knowr-backup
knowr read-only off
```

- **To restore,** stop knowr, put the copy back at `~/knowr`, and start it. It starts in read-only mode, as it was when you copied it, so turn that off.
- **To move to another computer,** copy the folder to `~/knowr` there, [install knowr](getting-started.md#1-install-knowr), and connect your agents there.
- **Keep copies private.** The folder holds everything knowr knows, hashes of passwords and tokens, and any API keys you put there in `.key` files.

Each space is a git repo, so you can also push `~/knowr/spaces/me` to a private remote. It has your pages, sources, and that space's ID and settings, but not your models, users, or clients.

## Keep anything from changing

In read-only mode, questions and searches work, and nothing can be added or changed. An administrator turns it on and off with `knowr read-only on` and `knowr read-only off`, or on the web UI's Health page:

- **It's on once the command returns:** whatever was being written has finished.
- **What waits:** the vacuum, distilling, and knowr's own upkeep. They go on by themselves once it's off. A change that was being distilled is distilled again.
- **What's refused:** adding notes, reviewing, and changing settings, users, clients, or devices. An agent that tries to add something is told why, and knowr doesn't keep what it sent.
- **What still works:** signing in and out, `knowr setup --reset`, and restarting or updating knowr.
- **It stays on until you turn it off,** even after a restart. Every page of the web UI says so while it's on.

## Move your data to a folder

If you started knowr without `-v`, your data is in a volume that belongs to the container. Copy it out **before** you remove the container:

```bash
docker stop knowr
docker cp knowr:/data ~/knowr
docker rm -f -v knowr
```

On Linux, make the files yours, with `sudo chown -R "$(id -u):$(id -g)" ~/knowr`. Then [install knowr](getting-started.md#1-install-knowr), which uses that folder.

## Keep claims current

- **`knowr lint`** lists stale claims, claims whose file has changed or gone, broken links, and changes that have been open too long. `knowr lint --worksheet` hands the ones that need judgment to the model that distills.
- **[Archive](using-knowr.md#archive-what-you-dont-need)** what's finished, so searches and agents leave it out.
- **[Defrag](defrag.md)** gathers scattered claims and merges repeated ones. It runs on its own once a day if a model distills.

## Rename a space, or choose your default

A space has a name, and an ID that never changes. **Configuration > General** renames the space you're in, or:

```bash
knowr space rename me notes
```

- **What stays:** who can use it, its history, and the vacuum and distilling, which go on by its ID.
- **What to change:** links with the old name, and `--space` in any command or script you keep. An ID works there too, and lasts: `knowr space id notes` prints it.

Your **default space** is the one you use in the web UI and with `knowr` when you name none. It starts as `me`. **Account**, in the user menu at the top right, changes it, or `knowr space default work`. It doesn't change [what your agents and the vacuum use](spaces.md#where-agents-ask-and-tell).

If you copy a space's folder, knowr goes on with the one it knew and leaves the copy alone, and the Health page says so. To make the copy a space of its own, delete its `.knowr/space.yaml`.

## Rebuild the index

knowr keeps its search index current by itself, and rebuilds it when it's missing or damaged. To do it by hand:

```bash
knowr index --rebuild
```

## Remove knowr

1. Remove it from each agent you connected, along with any [hooks](connecting-agents.md#hooks) you added:

   ```bash
   claude mcp remove --scope user knowr
   codex mcp remove knowr
   agy mcp remove knowr
   copilot mcp remove knowr
   ```

   For Claude Desktop, take `knowr` out of its config file.
2. Remove the containers. If your data isn't in a folder, [copy it out](#move-your-data-to-a-folder) first:

   ```bash
   docker rm -f knowr-vacuum knowr-distill
   docker rm -f -v knowr
   docker volume rm knowr-copies
   ```

   The last one has the copies of other devices' spaces, if there are any.

3. Delete `~/.local/bin/knowr`, and `~/.config/knowr`, which holds your agents' tokens.

Your spaces stay in `~/knowr`, as Markdown in git, until you delete it.

knowr never changes your memory files. Outside its data folder, it changes only its own command, `~/.local/bin/knowr`, the tokens in `~/.config/knowr`, and an agent's settings when you say yes to `knowr connect --apply`.
