# Maintaining knowr

## Check that it's working

The web UI's **Health** page shows each part's status, live. From a terminal:

```bash
docker logs knowr
docker logs knowr-distill
docker logs knowr-vacuum
```

The last two exist only if you started [unattended distilling](distill.md#leave-it-running) and [the vacuum](vacuum.md). Logs never hold token values or what a source says.

## Update

With [`knowr` on your `PATH`](getting-started.md#typing-just-knowr), one command gets the newest image and starts knowr on it, with the options you started it with. It does the same for the vacuum and distilling, if they're running:

```bash
knowr update
```

- **If the new version doesn't start,** it shows the end of the log and goes back to the version you had.
- **A change being distilled finishes first,** which can take a few minutes.
- **It changes nothing** if knowr is up to date, or was started with an option it can't repeat, which it names. Docker Compose has its own way to update.
- **To change to another image,** such as the latest development build, add `--image viyh/knowr:develop`.

The scripts on your computer, `knowr` among them, come from the repo. To update those, run `git -C ~/knowr-repo pull`.

If you started the vacuum with a script from before this command, start it again first with [`./scripts/knowr-vacuum`](vacuum.md), so knowr knows its options.

### Update by hand

Your data stays in `~/knowr`. Get the new image, then replace the container, with the options you started it with (on Linux, `--user` too):

```bash
docker pull viyh/knowr
docker rm -f -v knowr
docker run -d --name knowr --restart unless-stopped -v ~/knowr:/data -p 127.0.0.1:8767:8767 viyh/knowr
```

`-v` in `docker rm` removes the container's own volumes. **If you started knowr without `-v ~/knowr:/data`, one of them is your data,** so [move it to a folder](#move-your-data-to-a-folder) first.

Then start the watchers, if you use them:

```bash
knowr start
```

## Start and stop

```bash
knowr stop
knowr start
```

`knowr stop` stops all three containers, and they stay stopped until `knowr start`, even if Docker restarts. `knowr start` starts knowr, the vacuum if it has folders, and distilling if a model is chosen, and says what isn't running and why. Run it again whenever the vacuum should see a file or folder that's new.

## Change a port or another option

Docker sets these when it makes a container, so remove it and run it again with the new options, as in [Update by hand](#update-by-hand). For another web UI port, give the same number in all three places:

```bash
docker run -d --name knowr --restart unless-stopped -v ~/knowr:/data -e KNOWR_UI_PORT=9767 -p 127.0.0.1:9767:9767 viyh/knowr
```

To turn the web UI off, use `-e KNOWR_UI_PORT=` and leave out `-p`.

## Back up and restore

Everything that can't be rebuilt is in `~/knowr`. Stop knowr while you copy it, so no file changes partway:

```bash
docker stop knowr
cp -Rp ~/knowr ~/knowr-backup
docker start knowr
```

- **To restore,** stop knowr, put the copy back at `~/knowr`, and start it.
- **To move to another computer,** copy the folder there, and [start knowr](getting-started.md#1-start-knowr) on it.
- **Keep copies private.** The folder holds everything knowr knows, and any API keys you put there in `.key` files.

Each space is a git repo, so you can also push `~/knowr/spaces/me` to a private remote. It has your pages, sources, and that space's settings, but not your models or tokens.

## Move your data to a folder

If you started knowr without `-v`, your data is in a volume that belongs to the container. Copy it out **before** you remove the container:

```bash
docker stop knowr
docker cp knowr:/data ~/knowr
docker rm -f -v knowr
```

Then [start knowr](getting-started.md#1-start-knowr) with `-v ~/knowr:/data`. On Linux, make the files yours first, with `sudo chown -R "$(id -u):$(id -g)" ~/knowr`.

## Keep claims current

- **`knowr lint`** lists stale claims, claims whose file has changed or gone, broken links, and changes that have been open too long. `knowr lint --worksheet` hands the ones that need judgment to the model that distills.
- **[Archive](using-knowr.md#archive-what-you-dont-need)** what's finished, so searches and agents leave it out.
- **[Defrag](defrag.md)** gathers scattered claims and merges repeated ones. It runs on its own once a day if a model distills.

## Rebuild the index

knowr keeps its search index current by itself, and rebuilds it when it's missing or damaged. To do it by hand:

```bash
docker exec knowr knowr index --rebuild
```

## Remove knowr

1. Remove it from each agent you connected, along with any [hooks](connecting-agents.md#hooks) you added:

   ```bash
   claude mcp remove --scope user knowr
   codex mcp remove knowr
   agy mcp remove knowr
   ```

   For Claude Desktop, take `knowr` out of its config file.
2. Remove the containers. If your data isn't in a folder, [copy it out](#move-your-data-to-a-folder) first:

   ```bash
   docker rm -f knowr-vacuum knowr-distill
   docker rm -f -v knowr
   ```

3. Your spaces stay in `~/knowr`, as Markdown in git, until you delete it.

knowr never changes your memory files, agent configs, or anything else outside its data folder.
