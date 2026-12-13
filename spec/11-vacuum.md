# Vacuum

The vacuum pulls existing memories and docs into a space. It's optional: pushing through `tell` works without it.

## How it runs

- It runs as a one-off container from the same image, started by the `knowr-vacuum` host script (in the repo's `scripts/` folder):

  ```bash
  knowr-vacuum claude-code
  ```

- **Narrow mounts:** the script mounts only what the vacuum may read, each one read-only, at the same relative path under `/sources/<name>`. For `claude-code` that means `~/.claude/CLAUDE.md`, `~/.claude/rules`, and each `~/.claude/projects/*/memory` folder. Transcripts, settings, credentials, skills, and plugins are never mounted, so the container can't see them. The allowlist inside the vacuum checks again.
- The script mounts only paths that exist, and always with `--mount`, never `-v`. Given a missing path, `-v` creates a folder there on the host; `--mount` refuses.
- A folder reached through a symbolic link is skipped and reported, so a link can't widen what's mounted. So is a path that `--mount` can't express (one with a comma, quote, or newline).
- The vacuum runs as the same user as the service, which is the only user that can reach its socket.
- Locally, its container has no network, a read-only root filesystem, and no Linux capabilities. It reaches knowr only through the socket.
- The script prints the `docker run` command it runs; `--print` prints it without running it.
- It's a client like any other. It pushes through the local socket, or through the HTTP API with a `write` token for a remote instance. Its channel is `vacuum`, so its inputs get trust `imported`.
- The service container never mounts sources.
- **Changes:** re-running sends only new or changed files, compared by SHA-256. A changed file becomes a new raw input whose origin's `previous` points to the earlier one, and claims that cite the earlier version are included in its worksheet.
- **Deletions:** a file sent before and now missing is reported in the run's summary and becomes a lint finding (`origin-deleted`). Its claims stay as they are.
- **Batches:** one proposal per project for presets that have projects, otherwise one per source. Each is split if it would exceed `worksheet_budget`.
- **No pages are created at vacuum time.** The inputs are searchable through `ask` as unreviewed inputs right away. Turning them into claims is a normal `digest`, reviewed per batch while `vacuum_action` is `review` ([09-policy-review.md](09-policy-review.md)).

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

- `path` is on the host. The script mounts each source read-only at `/sources/<name>`: only the folders its preset allows, or the whole `path` for a source without a preset. It then passes the file to the container.
- `preset` fills in `include`, `exclude`, and origin details for a known tool. Without a preset, `include` is required.
- `kind` is a hint for the worksheet. The agent decides.
- `knowr-vacuum <preset>` with no sources file uses the preset's default path (`~/.claude` for `claude-code`), or the folder given with `--path`.

## Watching

`--watch` keeps the vacuum running, so what agents write to their own memories reaches knowr without anyone running it by hand:

```bash
knowr-vacuum claude-code --watch
```

- The script starts a detached container named `knowr-vacuum` that restarts with Docker, replacing one that's already running.
- Mounts are fixed when the container starts, so a project created later is picked up the next time the script runs.
- A file mounted on its own (`CLAUDE.md`) disappears inside the container when it's replaced by rename, which is how many editors and agents save. When that happens the watcher exits, and Docker restarts it with the new file mounted. Folder mounts see such changes directly.
- Every `interval` (default 60 seconds) it checks modification times, then SHA-256 for files that look changed.
- A changed file is sent only once it has stayed unchanged for `settle` (default 5 minutes), so a memory edited several times in one session arrives once.
- Each cycle's changes go out as one proposal per batch, as in a normal run.
- It polls rather than waiting for file events, which works the same on every platform and through Docker's file sharing.
- A memory file is the record of what an agent chose to remember, so watching the files captures exactly that, for every tool that keeps memories as files, with nothing installed on the host.

In a sources file, `watch: {interval: 60s, settle: 5m}` sets both. Agent hooks (Claude Code and agy both have them) can be added later for faster pickup; they need configuration on the host, so they're not the default.

## Preset: claude-code (M1)

- **Reads only these globs**, an allowlist, relative to the mounted `~/.claude`:
  - `CLAUDE.md`
  - `rules/**/*.md`
  - `projects/*/memory/*.md`, except `MEMORY.md`, which is an index of the other files
- **Never reads:** skills, plugins, commands, agents, settings, credentials, caches, or transcripts (`projects/*/*.jsonl`). Mounts should be as narrow as Docker allows; the allowlist enforces the rest.
- **Origin** for each file:

  ```json
  "origin": {
    "tool": "claude-code",
    "source": "auto-memory",
    "path": "~/.claude/projects/-Users-sam-Code-projects/memory/home-network.md",
    "project": "-Users-sam-Code-projects",
    "memory": {"name": "home-network", "description": "...", "type": "project"},
    "modified_at": "2026-12-07T10:12:00-08:00",
    "previous": null
  }
  ```

  `source` is `auto-memory`, `user-instructions`, or `user-rules`. User-level files form their own batch.
- **Memory type is a hint only:** `user` usually fits `knowledge`, `feedback` fits `policy`, `project` fits `status` or `knowledge`, and `reference` fits `knowledge`. The agent decides.

## Later presets

- **agy:** right after Claude Code. Its paths need checking on disk first; NOTES.md has the candidates.
- **Codex:** M5.
- **Repo instruction files** (CLAUDE.md and AGENTS.md in repos): read in place as external docs, not copied; also later.
