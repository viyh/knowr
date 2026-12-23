# Pulling in memories: the vacuum

The vacuum copies existing memories and docs into a space. It runs in its own short-lived container, which sees only what it's allowed to read:

```mermaid
---
config:
  theme: base
  fontFamily: -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif
  flowchart:
    nodeSpacing: 28
    rankSpacing: 48
    padding: 12
  themeCSS: >-
    .labelBkg { background: #5f6b80 !important; padding: 3px 9px; border-radius: 6px; }
    .edgeLabel, .edgeLabel p, .edgeLabel span { background: transparent !important; }
    .labelBkg:has(.edgeLabel:empty) { display: none !important; }
  themeVariables:
    fontSize: 15px
    primaryColor: "#3b4a73"
    primaryTextColor: "#f8fafc"
    primaryBorderColor: "#3b4a73"
    lineColor: "#8b95a8"
    clusterBkg: "#8b95a814"
    clusterBorder: "#8b95a866"
    titleColor: "#7b8598"
---
flowchart LR
  subgraph home["~/.claude on your machine"]
    claudemd("CLAUDE.md")
    rules("rules/")
    mem("projects/*/memory/")
    subgraph never["Never mounted"]
      other("settings, credentials,<br/>transcripts, skills, plugins")
    end
  end
  subgraph vac["Vacuum container, no network"]
    src("/folders/claude-code<br/>read-only")
  end
  claudemd -->|"read-only mount"| src
  rules -->|"read-only mount"| src
  mem -->|"read-only mount"| src
  src -->|"batches, over the socket"| knowr("knowr")

  classDef muted fill:#8b95a833,stroke:#8b95a866,color:#7b8598,stroke-dasharray:4 3
  class other muted

```

See what it would send for Claude Code, then start it and leave it watching:

```bash
./scripts/knowr-vacuum claude-code --dry-run
./scripts/knowr-vacuum claude-code --watch
```

To collect from several places, add them under Vacuum on the web UI's Configuration page, then start it without a name:

```bash
./scripts/knowr-vacuum --watch
```

A change to that list restarts the vacuum. Docker lets it read a new folder only when it starts, so after adding one, run the command again; the page says when that's needed.

- **Narrow mounts.** `knowr-vacuum` mounts only the files and folders on the allowlist, each read-only. Everything else in `~/.claude` doesn't exist inside the container. The container also has no network.
- **Nothing changes in your folders.** Sources are copies; removing knowr leaves your memories as they were.
- **Only changes are sent.** Re-running sends new and changed files, compared by SHA-256. With `--watch`, it checks every minute and sends a file once it has been unchanged for five minutes, so a memory edited several times in one session arrives once.
- **Deleted files stop showing.** A memory deleted from its folder is recorded as deleted, so `ask` and the hooks stop showing it. The record applies on its own, without processing. Its earlier versions stay in git, readable by path.
- **It can wait.** `docker exec knowr knowr pause vacuum` stops it sending until `resume`, when it sends what changed in the meantime. Add `--folder NAME` to pause or resume one folder and leave the rest running. The web UI's Health page shows what it's doing, has the same buttons, and lists each folder when there's more than one.
- **knowr skips files with secrets it recognizes.** The summary names the file and the line, and the rest of the batch is stored. It can miss some, so don't share folders that hold secrets.
- **Processed on its own.** Vacuumed sources are searchable at once, and claims made from them apply as your approval rules decide; set `vacuum_action: review` to make them all wait for a person. Only the newest waiting version of a file is processed.

What a tool's preset mounts and reads is data in the image, one YAML file per tool; `knowr schema preset` prints the format. The Configuration page keeps its list in `vacuum.yaml` in knowr's data folder, which you can also write yourself. `--folders FILE` uses a file from somewhere else. Only one vacuum watches at a time, so to watch several tools, list them all. To push to knowr on another machine, add `--remote https://... --token-file FILE` with a `write` token, and name a preset or a file. Details are in [spec/11-vacuum.md](../spec/11-vacuum.md).

For Codex, run `./scripts/knowr-vacuum codex`. It reads `~/.codex`, or `$CODEX_HOME` when that's set: `AGENTS.md`, the `MEMORY.md` Codex merges its memories into, and notes you add in its `extensions/ad_hoc/` folder. Codex keeps memories only with `memories = true` under `[features]` in its config, and writes them hours after a session. Its per-session summaries are close to transcripts, so they're off unless you turn on Session summaries for it on the Configuration page, or list `enable: [rollout_summaries]` in `vacuum.yaml`.

For agy, run `./scripts/knowr-vacuum agy`. It reads `AGENTS.md`, `GEMINI.md`, and rules in `~/.gemini` and its `config/` folder, never agy's conversations or credentials. agy keeps what you ask it to remember in each project's `AGENTS.md`, so to read those too, list the projects on the Configuration page, or in `vacuum.yaml`:

```yaml
version: 0
folders:
  - name: agy
    preset: agy
    workspaces: [~/src/orchard]
```

From each listed folder it mounts only `AGENTS.md`, `GEMINI.md`, and `.agents/rules/`. A folder you don't list is never read.
