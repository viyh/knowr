# Vacuum

The vacuum pulls existing memories and docs into a space. It's optional: pushing through `tell` works without it.

## How it runs

- It runs as a one-off container from the same image, started by the `knowr-vacuum` host script (in the repo's `scripts/` folder):

  ```bash
  knowr-vacuum claude-code
  ```

- **Narrow mounts:** the script mounts only what the vacuum may read, each one read-only, at the same relative path under `/sources/<name>`. For `claude-code` that means `~/.claude/CLAUDE.md`, `~/.claude/rules`, and each `~/.claude/projects/*/memory` folder. Transcripts, settings, credentials, skills, and plugins are never mounted, so the container can't see them. The allowlist inside the vacuum checks again.
- The script mounts only paths that exist, and always with `--mount`, never `-v`. Given a missing path, `-v` creates a folder there on the host; `--mount` refuses.
- A folder or `CLAUDE.md` reached through a symbolic link is skipped and reported, so a link can't widen what's mounted. So is a path that `--mount` can't express (one with a comma, quote, or newline).
- Inside a memory folder, subfolders are read too. A symbolic link, to a file or a folder, is reported as skipped, not read.
- Inside the container, the vacuum lists folders and opens files without following links, read-only, and reads only what the allowlist names.
- The vacuum runs as the same user as the service, which is the only user that can reach its socket. That user must be able to read the mounted files: on Linux, a file only its owner can read isn't readable from the container.
- Of knowr's own volumes, it mounts only the folder that holds the socket, read-only; the script finds it with `docker inspect`. The image's other volumes (`/data` and the cache) get empty, read-only tmpfs mounts, so the vacuum can't see knowr's data and Docker creates no volumes for it.
- Locally, its container has no network, a read-only root filesystem, and no Linux capabilities. It reaches knowr only through the socket.
- The script prints the `docker run` command it runs; `--print` prints it without running it.
- It's a client like any other. It pushes through the local socket, or through the HTTP API with a `write` token for a remote instance. Its channel is `vacuum`, so its inputs get trust `imported`.
- **Remote:** `knowr-vacuum claude-code --remote https://knowr.example --token-file FILE` gives the container network instead of the knowr container's volumes, and mounts the token file read-only at `/run/secrets/knowr-token`. It needs HTTPS with TLS 1.3. Inside the container, `KNOWR_URL` and `KNOWR_TOKEN_FILE` select this mode.
- The service container never mounts sources.
- **Changes:** re-running sends only new or changed files, compared by SHA-256 with the latest input from the same origin path, which the service lists: the one no later input names as `previous`. A changed file becomes a new raw input whose origin's `previous` points to the file's latest version on main (the service fills it in), and claims that cite that version are included in its worksheet.
- **Only the newest version waits:** when a new version of a file arrives, an older version still waiting to be digested is dropped from its proposal, which is digested again without it, and a proposal left with no inputs is closed as superseded (`knowr/rejected/<id>`, with `Knowr-Decision: superseded by <proposal>`). The service also does this when it starts, for versions that arrived before it did this.
- A file that was refused, for example because it holds a secret, is sent again on each run until it changes, since knowr keeps no record of refusals. Each run's summary names it with the rule and line.
- **Deletions:** a file sent before that the sources no longer have, because it was deleted or is now excluded, is recorded as deleted: the vacuum sends a short input whose origin has `deleted: true`, and the service points its `previous` at the file's last version on main, so `ask` shows neither ([10-ask.md](10-ask.md)); a version still waiting is dropped as above. Records of deleted files go in a proposal of their own, which merges once the older versions are dropped, with no digest, since there's nothing in it to digest. What's on main stays in git, readable by path. If the file comes back, it's sent as new, with no `previous`. A dry run lists what it would record. Claims that cite the file stay as they are, and in M3 they become a lint finding (`origin-deleted`).
- **Batches:** one proposal per project for presets that have projects, plus one for user-level files, otherwise one per source. Each is split where it would exceed `worksheet_budget` (estimated at 4 characters per token); a file larger than the budget gets a proposal of its own, and its worksheet is split into parts ([07-tell-digest.md](07-tell-digest.md#worksheet)).
- `--dry-run` lists what would be sent, batch by batch, and sends nothing.
- **No pages are created at vacuum time.** The inputs are searchable through `ask` as unreviewed inputs right away. Turning them into claims is a normal `digest`, which the space's policy decides, or a person reviews per batch while `vacuum_action` is `review` ([09-policy-review.md](09-policy-review.md)).

## Sources file

`vacuum.yaml`, passed with `knowr-vacuum --sources vacuum.yaml`:

```yaml
version: 0
space: me
sources:
  - name: claude-code
    preset: claude-code
    path: ~/.claude
  - name: notes
    path: ~/notes
    include: ["**/*.md"]
    exclude: ["drafts/**"]
    kind: knowledge
```

- `path` is on the host, absolute or starting with `~/`. The script mounts each source read-only at `/sources/<name>`: only the folders its preset allows, or the whole `path` for a source without a preset. It also mounts the file itself, read-only.
- The script can't parse YAML, so it asks the image which folders to mount (`knowr vacuum --sources - --mounts`, in a container with no network). That also checks the file before anything is mounted. `knowr schema vacuum` prints its schema.
- `preset` decides what to read and fills in origin details for a known tool. A preset source takes `exclude` to leave files out, but not `include`. Without a preset, `include` is required.
- **Excluded folders aren't mounted:** for a preset source, an exclude written as a folder's literal path followed by `/**`, such as `projects/-Users-me-Code-health/**`, keeps that folder out of the container. Other patterns leave out matching files when the vacuum reads them. A source without a preset mounts its whole `path`, and its excludes apply when reading.
- `include` and `exclude` are globs relative to `path`, where `**` matches any number of folders.
- A source without a preset gets origin `tool: files` and `source: <name>`. Files ending in `.txt` are sent as plain text.
- `kind` is a hint for the worksheet, kept in the origin. The agent decides.
- `knowr-vacuum <preset>` with no sources file uses the preset's default path (`~/.claude` for `claude-code`), or the folder given with `--path`.

## Watching

`--watch` keeps the vacuum running, so what agents write to their own memories reaches knowr without anyone running it by hand:

```bash
knowr-vacuum claude-code --watch
```

- The script starts a detached container named `knowr-vacuum` that restarts with Docker, replacing one that's already running.
- On SIGTERM or SIGINT the watcher finishes the check in progress and exits, so `docker stop` doesn't have to kill it.
- Mounts are fixed when the container starts, so a project created later is picked up the next time the script runs.
- A file mounted on its own (`CLAUDE.md`) disappears inside the container when it's replaced by rename, which is how many editors and agents save. When that happens the watcher exits, and Docker restarts it with the new file mounted. Folder mounts see such changes directly.
- If `CLAUDE.md` is deleted, the watcher stops the same way, and Docker can't start it again without the file. Run `knowr-vacuum` again.
- Every `interval` (default 60 seconds) it checks modification times, then SHA-256 for files that look changed. A file modified in the 2 seconds before it was read is hashed again on the next check, since a quick edit can keep its size and timestamp.
- A changed file is sent only once it has stayed unchanged for `settle` (default 5 minutes), so a memory edited several times in one session arrives once. A file seen for the first time counts from its modification time.
- A file knowr shows that's gone from its source is recorded as deleted once it has stayed gone for `settle`, so one that's briefly missing while it's saved isn't. Files that went missing while the watcher was stopped are recorded on its first check.
- When knowr is unreachable or answers with a server error, the watcher logs it and tries again on the next check. A refusal, such as a token that can only read, stops it.
- Each cycle's changes go out as one proposal per batch, as in a normal run.
- It polls rather than waiting for file events, which works the same on every platform and through Docker's file sharing.
- A memory file is the record of what an agent chose to remember, so watching the files captures exactly that, for every tool that keeps memories as files, with nothing installed on the host.

`--interval` and `--settle` set both, as do `watch: {interval: 60s, settle: 5m}` in a sources file. Agent hooks (Claude Code and agy both have them) can be added later for faster pickup; they need configuration on the host, so they're not the default.

## Preset: claude-code (M1)

- **Reads only these globs**, an allowlist, relative to the mounted `~/.claude`:
  - `CLAUDE.md`
  - `rules/**/*.md`
  - `projects/*/memory/**/*.md`, except the folder's own `MEMORY.md`, which is an index of the other files
- **Never reads:** skills, plugins, commands, agents, settings, credentials, caches, or transcripts (`projects/*/*.jsonl`). Mounts should be as narrow as Docker allows; the allowlist enforces the rest.
- **Origin** for each file:

  ```json
  "origin": {
    "tool": "claude-code",
    "source": "auto-memory",
    "path": "~/.claude/projects/-Users-alice-Code-projects/memory/home-network.md",
    "project": "-Users-alice-Code-projects",
    "memory": {"name": "home-network", "description": "...", "type": "project"},
    "modified_at": "2026-12-07T10:12:00-08:00",
    "previous": null
  }
  ```

  `source` is `auto-memory`, `user-instructions`, or `user-rules`. User-level files form their own batch.
- **Memory type is a hint only:** `user` usually fits `knowledge`, `feedback` fits `policy`, `project` fits `status` or `knowledge`, and `reference` fits `knowledge`. The agent decides.

## Later presets

- **agy:** right after Claude Code. Its paths need checking on disk first; NOTES.md has the candidates.
- **Codex:** waits until Codex keeps memories worth reading. It keeps them in a SQLite database (`~/.codex/memories_1.sqlite`), not in files, so its preset would read rows, not files.
- **Repo instruction files** (CLAUDE.md and AGENTS.md in repos): read in place as external docs, not copied; also later.
