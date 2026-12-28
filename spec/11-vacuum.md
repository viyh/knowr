# Vacuum

The vacuum pulls existing memories and docs into a space. It's optional: pushing through `tell` works without it.

## How it runs

- It runs as a one-off container from the same image, started by the `knowr-vacuum` host script, which `knowr vacuum` runs from the image:

  ```bash
  knowr vacuum claude-code
  ```

  The argument names a preset: `claude-code`, `codex`, or `agy` (see Presets). The `projects` preset needs folders to look in or a list of projects, so it works only from a vacuum file.
- **Narrow mounts:** the script mounts only what the preset's `mount` list allows, each one read-only, at the same relative path under `/folders/<name>`. For `claude-code` that means `~/.claude/CLAUDE.md`, `~/.claude/rules`, and each `~/.claude/projects/*/memory` folder. Transcripts, settings, credentials, skills, and plugins are never mounted, so the container can't see them. The allowlist inside the vacuum checks again.
- The script knows no preset by name: it asks the image for the mount list (`knowr vacuum --mounts`, in a container with no network) and checks each entry on the host.
- The script mounts only paths that exist, and always with `--mount`, never `-v`. Given a missing path, `-v` creates a folder there on the host; `--mount` refuses.
- **Missing or empty folders** in a vacuum file don't stop the others. One that isn't there, or a project that isn't, is skipped with a message, and what knowr has from it stays as it is, since the folder may only be unavailable; the Health page shows a missing folder as not mounted. A preset's folder or a project with nothing to read gets an empty mount and a message, so files that were in it count as deleted. With a preset named on the command line, either one stops the script.
- A file or folder reached through a symbolic link is skipped and reported, so a link can't widen what's mounted. The exception is an agent's own instruction files, such as `~/.claude/CLAUDE.md`, which the presets mark with `follow`: when one is itself a link, the script mounts the file it leads to in its place, read-only, if that's a file whose name ends in `.md`. Its origin keeps the link's path. Where it leads is worked out when the script runs. Also skipped is a path that `--mount` can't express (one with a comma, quote, or newline).
- Inside a mounted folder, subfolders are read too. A symbolic link, to a file or a folder, is reported as skipped, not read.
- Inside the container, the vacuum lists folders and opens files without following links, read-only, and reads only what the allowlist names.
- The vacuum runs as the same user as the service, which is the only user that can reach its socket. That user must be able to read the mounted files: on Linux, a file only its owner can read isn't readable from the container.
- Of knowr's own volumes, it mounts only the folder that holds the socket, read-only; the script finds it with `docker inspect`. The image's other volumes (`/data` and the cache) get empty, read-only tmpfs mounts, so the vacuum can't see knowr's data and Docker creates no volumes for it.
- Locally, its container has no network, a read-only root filesystem, and no Linux capabilities. It reaches knowr only through the socket.
- `--print` prints the `docker run` command without running it. Run directly, the script also prints it before running it.
- It's a client of type `vacuum`, which can only send files ([03-security.md](03-security.md#clients)). `knowr-vacuum` keeps its token in `~/.config/knowr` and mounts it read-only. When there's none that works, it has knowr add a client, which takes a sign-in. It pushes through the local socket, or through the HTTP API for a remote instance. Its channel is `vacuum`, so its sources get trust `imported`.
- **Remote:** `knowr vacuum claude-code --remote https://knowr.example` gives the container network instead of the knowr container's volumes, and mounts the token file read-only at `/run/secrets/knowr-token`. It needs HTTPS with TLS 1.3. `--ca-file FILE` mounts the certificate of a private authority, which is trusted as well as the usual ones (`KNOWR_CA_FILE` inside the container); nothing turns the check off. Inside the container, `KNOWR_URL` and `KNOWR_TOKEN_FILE` select this mode. The `knowr` command gets its token by asking that knowr with a device setup code ([03-security.md](03-security.md#connecting-a-device)), and keeps it in `~/.config/knowr/vacuum` (mode 0600) for as long as it works. `--token-file FILE` names another, such as one from `knowr client add knowr-vacuum --type vacuum --device NAME`. Its device has to be the one that computer's agents are on, so that the `rules` permission covers their memory files ([09-review.md](09-review.md#who-sets-rules)).
- The service container never mounts folders.
- **Devices:** a file is its preset, its path, and its device, so the same path on two devices is two files. Neither's versions replace the other's, and a file that one doesn't have says nothing about the other's. The service puts the ID of the vacuum's device ([03-security.md](03-security.md#devices)) in each origin as `device`; a vacuum can't set that itself. Files from the device that knowr runs on have no `device`. Its vacuum uses the local socket, so one that's on that device and comes over the network gets a 409, which says to add it with its device's name. A vacuum that's removed and added again for the same device goes on from there.
- **Changes:** re-running sends only new or changed files, compared by SHA-256 with the latest source from the same file, which the service lists: the one no later source names as `previous`. A changed file becomes a new raw source whose origin's `previous` points to the file's latest version on main (the service fills it in), and claims that cite that version are included in its worksheet.
- **Only the newest version waits:** when a new version of a file arrives, an older version still waiting to be distilled is dropped from its change, which is distilled again without it, and a change left with no sources is closed as replaced (`knowr/rejected/<id>`, with `Knowr-Decision: replaced by <change>`). The service also does this when it starts.
- A file that was refused, for example because it holds a secret, is sent again on each run until it changes, since knowr keeps no record of refusals. Each run's summary names it with the rule and line.
- **Deletions:** a file sent before that the folders no longer have, because it was deleted, is recorded as deleted: the vacuum sends a short source whose origin has `deleted: true`, and the service points its `previous` at the file's last version on main, so `ask` shows neither ([10-ask.md](10-ask.md)); a version still waiting is dropped as above. Records of deleted files go in a change of their own, which applies once the older versions are dropped, without distilling, since there's nothing in it to distill. What's on main stays in git, readable by path. If the file comes back, it's sent as new, with no `previous`. A dry run lists what it would record. The claims from a file a person writes go with it, unless another of their files says the same ([09-review.md](09-review.md#what-a-person-takes-out)); those from an agent's file stay as they are, and `knowr lint` reports them (`origin-deleted`).
- **No longer collected:** when a folder or a project leaves `vacuum.yaml` in the data folder, or an exclude covers more, each file knowr has that the old list covered and the new one doesn't is recorded as deleted too, with `uncollected: true` in its origin, which only knowr and its vacuum set. So is one that the new list gives [another space](#a-space-for-each-file), in the space it was in. The list is for knowr's own device, so files from others aren't compared with it.
  - With `tell.uncollected: remove`, the default, that change also removes each claim whose sources all come from files that are gone, at least one of them no longer collected. A claim with any other source stays: something told, or a file that's still there. Headings left empty go, and so does a page left with no claims and no other text. It applies on its own, with a `Knowr-Remove` line for each claim, and `knowr undo` brings the claims and their pages back. With `keep`, the claims stay.
  - The service compares the list with `collected.yaml`, its copy of the list as it last saw it, when the Configuration page saves the list, when the vacuum asks for it, and in its regular upkeep. With no copy yet, it only makes one. A list that can't be used, or that names a space that isn't there or that the vacuum can't send to, changes nothing until it's fixed. Changing the list's `space` gives another space to every file that has none of its own in `spaces`. Lists given with `--folders` aren't compared.
- **Coming back:** a file whose latest record says it's gone is sent and distilled again, even when its text is the same as before.
- **Batches:** for each folder, one change per project for files that have one, plus one for user-level files; a folder without a preset gets one. Each is split where it would exceed `worksheet_budget` (estimated at 4 characters per token); a file larger than the budget gets a change of its own, and its worksheet is split into parts ([07-tell-distill.md](07-tell-distill.md#worksheet)).
- `--dry-run` lists what would be sent, batch by batch, and sends nothing.
- **No pages are created at vacuum time.** The sources are searchable through `ask` as queued sources right away. Turning them into claims is a normal `distill`, which the space's approval rules decide, or a person reviews per batch while `vacuum_action` is `review` ([09-review.md](09-review.md)).

## Vacuum file

`vacuum.yaml` in knowr's data folder lists what `knowr vacuum` collects when it's given no preset. The web UI's Configuration page edits it ([04-store.md](04-store.md#changing-settings)), and `knowr vacuum <preset> --watch` adds to it ([below](#watching)). `--folders FILE` uses a file on the host instead, and `--remote` needs that or a preset:

```yaml
version: 0
space: me
folders:
  - name: claude-code
    preset: claude-code
    path: ~/.claude
  - name: codex
    preset: codex
    enable: [rollout_summaries]
  - name: agy
    preset: agy
  - name: projects
    preset: projects
    find: [~/src]
    owners: [git.example.org/alice]
  - name: notes
    path: ~/notes
    include: ["**/*.md"]
    exclude: ["drafts/**"]
    kind: reference
```

- `space` is a space's name or ID, or the own space of the device it runs on without it ([04-store.md](04-store.md#spaces)). knowr writes the ID in `vacuum.yaml`, and puts it in place of a name when that space is renamed. In a `--folders` file, a name has to be changed by hand.
- `spaces` gives some of a folder's files another space ([below](#a-space-for-each-file)).
- `path` is on the host, absolute or starting with `~/`. The script mounts each folder read-only at `/folders/<name>`: only what its preset's `mount` list allows, or the whole `path` for a folder without a preset. It also mounts a file given with `--folders`, read-only; the vacuum asks the service for the one in the data folder. A preset folder without `path` uses the preset's.
- The script can't parse YAML, so it asks the image what to mount (`knowr vacuum --folders - --mounts`, in a container with no network, or `knowr vacuum --mounts` in the knowr container for the file in the data folder). That also checks the file before anything is mounted. `knowr schema vacuum` prints its schema.
- `preset` decides what to read and fills in origin details for an agent knowr knows. A preset folder takes `exclude` to leave files out, but not `include`. Without a preset, `include` is required.
- `enable` turns on a preset's options by name; naming an option the preset doesn't have is an error.
- `projects` lists the projects a folder with preset `projects` reads, as host folders, absolute or starting with `~/`. Such a folder has no `path`. Each project is mounted at `/folders/<name>/<n>`, only what the preset allows, and its origins name it by its host path. `exclude` is relative to each project.
- **Excluded folders aren't mounted:** for a preset folder, an exclude written as a folder's literal path followed by `/**`, such as `projects/-Users-alice-src-atlas/**`, keeps that folder out of the container. Other patterns leave out matching files when the vacuum reads them. A folder without a preset mounts its whole `path`, and its excludes apply when reading.
- `include` and `exclude` are globs relative to `path`, where `**` matches any number of folders.
- A folder without a preset gets origin `preset: files` and `folder: <name>`. Files ending in `.txt` are sent as plain text.
- `kind` is a hint for the worksheet, kept in the origin. The agent decides.
- `knowr vacuum <preset>` with no vacuum file uses the preset's default path (`~/.claude` for `claude-code`), the folder in its `env` variable if that's set, or the folder given with `--path`. Options and projects need a vacuum file.

### A space for each file

```yaml
folders:
  - name: claude-code
    preset: claude-code
    spaces:
      user: ["CLAUDE.md", "rules/**"]
      kiln-app: ["projects/-home-alice-src-kiln-app/**"]
```

- **`spaces`** has globs by space, relative to `path` as `exclude` is, or to each project. A file goes to the first space with a glob that matches it, and any other file to the list's `space`. When two folders read the same file, the first one decides.
- **Names:** a space is named by its name or ID, or is `user` or `device`, for the own space of the vacuum's user or device. In `vacuum.yaml`, knowr writes IDs in place of names, as it does for `space`.
- **A file is in one space.** Given another, it's sent there, and recorded as no longer collected in the one it was in, whose claims from it go as above. For `vacuum.yaml`, the service records that when the list changes. For a list given with `--folders`, the vacuum does, once the new space has the file, and only among the spaces that the list names.
- **From one device:** in a `user` or `shared` space, a file with the same preset and path comes from one device. When a second device sends it, it's refused (`other-device`) with the first one's name, and the rest of the batch is stored. The Health page shows it as a problem until the first device's file is gone or the list changes. In a device's own space, each device has its own.
- **A space the vacuum can't use** keeps the files for it waiting, and they stay in the space they're in. The rest are sent. The Health page says whether there's no such space or the device can't `tell` there, and the watcher starts again once that changes.

## Watching

`--watch` keeps the vacuum running, so what agents write to their own memories reaches knowr without anyone running it by hand:

```bash
knowr vacuum claude-code --watch
```

- **A preset joins the list:** the `knowr` command adds it to `vacuum.yaml` with `knowr vacuum <preset> --add`, which takes an administrator who has signed in, with its folder if that isn't the usual one, and starts the vacuum from the list. A preset that's listed stays as it is. If the running vacuum was started for one preset alone, that one goes in the list first. `--interval` and `--settle` are recorded with how it was started, and take the place of the list's.
- **With `--space`, `--folders`, or `--remote`,** or when `scripts/knowr-vacuum` is run directly, the vacuum watches only what's named, and the list stays as it is.
- The script starts a detached container named `knowr-vacuum` that restarts with Docker, replacing one that's already running. If that one had a space, a file, or a remote of its own, the `knowr` command says what it was started with.
- On SIGTERM or SIGINT the watcher finishes the check in progress and exits, so `docker stop` doesn't have to kill it.
- **When `vacuum.yaml` in the data folder changes,** the service tells the watcher to restart with its next report, and it starts again with the new list. The script passes the container a mark for each folder it mounted, made from that folder's mounts. A folder whose mark is missing or different isn't watched, and shows as a problem, until the script runs again.
- Mounts are fixed when the container starts, so a listed project, an agent's folder for a new project, or a file mounted on its own that's created later is picked up the next time the script or `knowr start` runs. A project in a `find` folder is found at the next check, and so is a new Claude Code project's memory with the `new_projects` option.
- A file mounted on its own (such as `CLAUDE.md` or Codex's `MEMORY.md`) disappears inside the container when it's replaced by rename, which is how many editors and agents save. When that happens the watcher exits, and Docker restarts it with the new file mounted. Folder mounts see such changes directly.
- If a file mounted on its own is deleted, the watcher stops the same way, and Docker can't start it again without the file. Run `knowr start`.
- Every `interval` (default 60 seconds) it checks modification times, then SHA-256 for files that look changed. A file modified in the 2 seconds before it was read is hashed again on the next check, since a quick edit can keep its size and timestamp.
- A changed file is sent only once it has stayed unchanged for `settle` (default 5 minutes), so a memory edited several times in one session arrives once. A file seen for the first time counts from its modification time.
- A file knowr shows that's gone from its folder is recorded as deleted once it has stayed gone for `settle`, so one that's briefly missing while it's saved isn't. Files that went missing while the watcher was stopped are recorded on its first check.
- While it's paused (`knowr pause vacuum`), it keeps checking but sends nothing and records no deletions, and catches up once it's resumed. `knowr pause vacuum --folder NAME` does the same for one folder, by its name in the vacuum file, or the preset's name without one. The two are separate: resuming the vacuum leaves a folder paused on its own paused. `knowr restart vacuum` has it exit with 75 so Docker starts it again. With vacuums on several devices, these are for every one that runs, and `--client NAME` is for the one with that client. A vacuum on another device hears it with its next report, as one here does.
- When knowr is unreachable or answers with a server error, the watcher logs it and tries again on the next check. A refusal, such as a token that was removed, stops it.
- Each cycle's changes go out as one change per batch, as in a normal run.
- It polls rather than waiting for file events, which works the same on every platform and through Docker's file sharing.
- A memory file is the record of what an agent chose to remember, so watching the files captures exactly that, for every agent that keeps memories as files, with nothing installed on the host.

`--interval` and `--settle` set both, as do `watch: {interval: 60s, settle: 5m}` in a vacuum file.

## Presets

A preset is a YAML file in the image, `presets/<name>.yaml`, checked against `knowr schema preset`. It says where an agent keeps what it chose to remember, what the script may mount, what the vacuum may read, and how origins name each file. Only the presets in the image exist; a folder can't supply its own, since a preset decides what's mounted from the host. A folder no preset covers is a folder with `include` and `exclude`.

```yaml
version: 0
path: ~/.codex
env: CODEX_HOME
mount:
  - file: AGENTS.md
  - file: AGENTS.override.md
  - file: memories_v2/MEMORY.md
  - folder: memories_v2/extensions/ad_hoc
  - folder: memories_v2/rollout_summaries
    option: rollout_summaries
read:
  - glob: AGENTS.md
    label: user-instructions
  - glob: AGENTS.override.md
    label: user-instructions
  - glob: memories_v2/MEMORY.md
    label: memory
  - glob: memories_v2/extensions/ad_hoc/**/*.md
    label: ad-hoc-note
  - glob: memories_v2/rollout_summaries/*.md
    label: session-summary
    option: rollout_summaries
never:
  - memories_v2/extensions/ad_hoc/instructions.md
```

- `path` is the default folder on the host. `env` names a host variable that replaces it when set, for `knowr vacuum <preset>`; in a vacuum file, a folder without `path` uses the preset's `path`.
- **`mount`** lists what the script may mount, read-only, each as a `file` or a `folder` relative to the folder's path. A `*` stands for one folder name and matches only on the host, never deeper. With `follow: true`, a `file` that's a link to a Markdown file is mounted from there. Nothing else is mounted.
- **`read`** is the allowlist inside the container: each `glob` (where `**` matches any number of folders) with the origin `label` its files get. `{project}` in a glob matches one folder name and becomes the origin's `project`. `parse: claude-memory` adds the file's frontmatter as `origin.memory`.
- **`never`** lists globs that are never read, even when a `read` glob matches them.
- **`projects: true`** takes the place of `path` in a preset that reads the folders listed in `projects` and those it finds in `find`. Its globs are relative to each project, whose host path becomes the origin's `project`, so they don't use `{project}`. A `file` mount may start with `**/` to match at any depth, except in hidden folders, `node_modules`, and `vendor`.
- **`about`** says in a few words what a `read` entry's files are. The Configuration page and the table in `docs/vacuum.md` show it.
- **Options:** a `mount` or `read` entry with `option: NAME` applies only when the folder lists the name in `enable`. A `mount` entry with `whole: NAME` mounts the folder before its first `*` when that's on, so folders made later are seen too; what's read stays the same. Options are off by default. `claude-code` has `new_projects`, which mounts `projects` in place of each `projects/*/memory`, and `codex` has `rollout_summaries`.
- **Batches:** each folder's files with a project form one batch per project, and the rest of its files one batch together. In a run with more than one folder, each batch's label in the summary starts with the folder's name, such as `codex user files`.
- A file mounted on its own is watched for replacement as described under Watching.

### claude-code

- **Mounts** `CLAUDE.md`, `rules/`, and each `projects/*/memory` folder of `~/.claude`.
- **Reads** `CLAUDE.md` (`user-instructions`), `rules/**/*.md` (`user-rules`), and `projects/{project}/memory/**/*.md` (`auto-memory`, with `parse: claude-memory`), except each memory folder's own `MEMORY.md`, which is an index of the other files.
- **Never mounted:** skills, plugins, commands, agents, settings, credentials, caches, and transcripts (`projects/*/*.jsonl`).
- **Origin** for each file:

  ```json
  "origin": {
    "preset": "claude-code",
    "label": "auto-memory",
    "path": "~/.claude/projects/-Users-alice-src-atlas/memory/atlas-deploy.md",
    "project": "-Users-alice-src-atlas",
    "memory": {"name": "atlas-deploy", "description": "...", "type": "project"},
    "modified_at": "2026-12-07T10:12:00-08:00",
    "previous": null
  }
  ```

- **Memory type is a hint only:** `user` usually fits `reference`, `feedback` fits `policy`, `project` fits `status` or `reference`, and `reference` fits `reference`. The agent decides.

### codex

Codex keeps memories only with `[features] memories = true` in its config. It summarizes a session after it has been idle for `memories.min_rollout_idle_hours` (1 to 48, default 6), at the next start, and applies the summaries into `MEMORY.md`. Only interactive sessions count.

- **Mounts and reads,** in `~/.codex` or `$CODEX_HOME`, for each of `memories_v2/` and the older `memories/`: `MEMORY.md` (`memory`) and the notes people add in `extensions/ad_hoc/` (`ad-hoc-note`), except Codex's own `instructions.md` there. Also `AGENTS.md` and `AGENTS.override.md` (`user-instructions`).
- **Option `rollout_summaries`:** each session's summary in `rollout_summaries/*.md` (`session-summary`). These are close to transcripts, so they're off by default.
- **Never mounted:** `sessions/`, `auth.json`, `config.toml`, the SQLite databases, `raw_memories.md`, `memory_summary.md` (it restates `MEMORY.md`), and the memory folder's `.git/`.

### agy

agy has no memory store of its own: asked to remember something, it writes `AGENTS.md` in the project, or `~/.gemini/AGENTS.md` or `GEMINI.md` for every project. A project's own files are read by the `projects` preset.

- **Mounts and reads,** in `~/.gemini`: `AGENTS.md` and `GEMINI.md`, at the top and in `config/` (`user-instructions`), and `config/rules/**/*.md` (`user-rules`).
- **Never mounted:** `antigravity-cli/` (transcripts, summaries of them, and binary state), `oauth_creds.json`, `google_accounts.json`, `settings.json`, extensions, skills, plugins, and the rules installed with plugins.

### projects

The files that tell agents how to work on a project, whichever agent they're for. `AGENTS.md` is an open format ([agents.md](https://agents.md/)): plain Markdown with no required fields, where the one nearest the file being worked on counts.

- **Mounts and reads,** in each project: every `AGENTS.md`, `AGENTS.override.md`, `CLAUDE.md`, `CLAUDE.local.md`, and `GEMINI.md`, at the top and in subfolders, `CLAUDE.md` in `.claude/`, and `AGENTS.md` and `GEMINI.md` in `.agents/` (`project-instructions`), and `.claude/rules/**/*.md` and `.agents/rules/**/*.md` (`project-rules`).
- **Files that hold in one place:** an instruction file in a subfolder holds only in that folder, and an `AGENTS.override.md`, here or in `~/.codex`, only for Codex, which reads it in place of the `AGENTS.md` beside it. The worksheet says so ([07-tell-distill.md](07-tell-distill.md)), claims from them name the folder or the agent, and a rule that differs from the project's own stays beside it.
- **Never read:** anything in hidden folders other than those files in `.agents/` and `.claude/`, in `node_modules`, or in `vendor`.
- **`projects`** lists single projects. Each one's files are mounted on their own.
- **`find`** lists folders that hold projects. Each folder directly inside one that has any of these files is a project, whether it's there now or comes later. Hidden folders, symbolic links, and other working trees of a repository (a `.git` file) aren't, and neither are the files of a repository inside a project. The whole folder is mounted, read-only, since Docker can't mount a file that isn't there yet; the allowlist inside the container decides what's read.
- **Whose a project is:** a project from `find` is read when it's the person's: it has no repository or no remote, its remote's host and owner are in `owners` (any case), it's in `mine`, or knowr already has files from it. The remote is `origin`, or else the first one in `.git/config`, of which only the addresses are read. Any other project isn't read, and the Health page and the Configuration page ask whose it is, until it's in `mine` or `not_mine`.
- **Where rules go:** a project's rules go on its own page, which reaches only its own sessions ([09-review.md](09-review.md#project-rules)). A change that would still put them where other projects' sessions get them waits for a person while `wait.project_rules` is on.
