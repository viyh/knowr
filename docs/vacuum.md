# The vacuum

The vacuum copies the memories and docs your agents already have into knowr, and watches them for changes. It runs in its own container, which sees only what it's allowed to read:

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
  subgraph home["~/.claude on your computer"]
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

`knowr connect AGENT --apply` asks whether to start it for the agent. To do it yourself, see what it would send for Claude Code, then start it and leave it watching:

```bash
knowr vacuum claude-code --dry-run
knowr vacuum claude-code --watch
```

For Codex or agy, use `codex` or `agy` in place of `claude-code`. For [project files](#project-files), say where your projects are first.

Each agent you start it for joins one list, so it watches them all. The list is under Vacuum on the web UI's Configuration page, where you can add other folders, choose which files are read, and take one off. A change there restarts the vacuum. Docker lets it read a new folder only when it starts, so after adding one there, run `knowr start`; the page says when that's needed.

## What it reads

Each folder in the vacuum's list has a type, which decides what's read. Any file not in this table is never read.

| Type | Files | What they are |
|---|---|---|
| **Claude Code** | `~/.claude/CLAUDE.md` | Your instructions for every project |
| | `~/.claude/rules/**/*.md` | Your rules |
| | `~/.claude/projects/*/memory/**/*.md` | What Claude remembers about each project, except its index, MEMORY.md |
| **Codex** | `~/.codex/AGENTS.md` | Your instructions for every project |
| | `~/.codex/AGENTS.override.md` | What Codex reads in place of that AGENTS.md |
| | `~/.codex/memories_v2/MEMORY.md` | What Codex remembers |
| | `~/.codex/memories_v2/extensions/ad_hoc/**/*.md` | Notes you add, except Codex's own instructions.md |
| | `~/.codex/memories_v2/rollout_summaries/*.md` | Summaries of sessions, if you turn them on |
| | `~/.codex/memories/MEMORY.md` | The same, in Codex's older folder |
| | `~/.codex/memories/extensions/ad_hoc/**/*.md` | The same, in Codex's older folder |
| | `~/.codex/memories/rollout_summaries/*.md` | The same, in Codex's older folder, if you turn them on |
| **agy** | `~/.gemini/AGENTS.md` | Your instructions for every project |
| | `~/.gemini/GEMINI.md` | Your instructions for every project |
| | `~/.gemini/config/AGENTS.md` | The same, in agy's config folder |
| | `~/.gemini/config/GEMINI.md` | The same, in agy's config folder |
| | `~/.gemini/config/rules/**/*.md` | Your rules |
| **Project files** | `**/AGENTS.md` | The project's instructions for any agent, and those of its subfolders |
| | `**/AGENTS.override.md` | What Codex reads in place of the AGENTS.md beside it |
| | `**/CLAUDE.md` | Its instructions for Claude Code, and those of its subfolders |
| | `**/CLAUDE.local.md` | Your own instructions there for Claude Code |
| | `.claude/CLAUDE.md` | The same as CLAUDE.md, in the project's .claude folder |
| | `.claude/rules/**/*.md` | Its rules for Claude Code |
| | `**/GEMINI.md` | Its instructions for Gemini CLI and agy, and those of its subfolders |
| | `.agents/AGENTS.md` | The same as AGENTS.md, in the project's .agents folder |
| | `.agents/GEMINI.md` | The same as GEMINI.md, in the project's .agents folder |
| | `.agents/rules/**/*.md` | Its rules |
| **Other files** | Any folder you choose | Only the files that match the patterns you give |

- **Claude Code, Codex, and agy** each read only their own folder, never your projects.
- **A linked instruction file is read too.** If `~/.claude/CLAUDE.md`, or Codex's or agy's own instruction file, is a symbolic link to a Markdown file, such as one in a dotfiles folder, the vacuum reads that file. After changing where the link leads, run `knowr start`. No other link is followed.
- **Project files** are read only in [your own projects](#project-files), whichever agents you use there. `AGENTS.md` is the [open format](https://agents.md/) for telling any agent how to work on a project. One in a subfolder counts too, as do the other files marked `**/`, but not in a hidden folder, `node_modules`, or `vendor`.
- **Claude Code** makes a memory folder for each project you use it in. To have knowr find new ones without starting the vacuum again, turn on New projects on their own on the Configuration page, or list `enable: [new_projects]` in `vacuum.yaml`. The vacuum can then see all of `~/.claude/projects`, transcripts too, though it still reads only the memory files and has no network. It's off unless you turn it on.
- **Codex** uses `$CODEX_HOME` in place of `~/.codex` when that's set. It keeps memories only with `memories = true` under `[features]` in its config, and writes them hours after a session. Its session summaries are close to transcripts, so they're off unless you turn on Session summaries on the Configuration page, or list `enable: [rollout_summaries]` in `vacuum.yaml`.

### Project files

Add **Project files** on the Configuration page and name the folder that holds your projects. knowr finds each project in it, and new ones as you add them. The same in `vacuum.yaml`:

```yaml
version: 0
folders:
  - name: projects
    preset: projects
    find: [~/src]
    owners: [github.com/rowan]
```

**Only your own projects are read.** A repository cloned from someone else has that person's rules in it. A project counts as yours when it has no remote repository, or when its remote's owner is one you list as yours. knowr leaves any other project alone and asks you once, on the Configuration page, whether it's yours.

**A project's rules stay in that project.** They go on the project's own page, which only sessions in that project get. When one differs from your general rules, both stay: the project's applies there, and the general one everywhere else. A general rule doesn't replace what knowr has about one project either, unless that only repeats what the rule said before you changed it.

**The vacuum's container can see the whole folder,** read-only and with no network, since Docker can't mount a file that isn't there yet. It still reads only the files in the table above, and which repository each project comes from. To give it less, list single projects under `projects` instead of `find`: then only their instruction files are mounted, and new projects aren't found.

**A subfolder's rules stay in that subfolder.** A claim from an instruction file in one names the folder, so it sits beside the project's own rule instead of replacing it. In the same way, a claim from an `AGENTS.override.md` says it's for Codex, since other agents still read the `AGENTS.md` beside it.

### Choose where files go

The vacuum's files go to its device's own space. To have some of them on all your devices, give them your `user` space, or a `shared` one by its name, under **Files for other spaces** when you edit a folder on the Configuration page. The same in `vacuum.yaml`:

```yaml
version: 0
folders:
  - name: claude-code
    preset: claude-code
    spaces:
      user: ["CLAUDE.md", "rules/**"]
```

- **The first pattern that matches** decides, and everything else stays in the device's own space, what agents remember included.
- **A file is in one space.** When you give it another, it moves: its claims in the old one are removed, and it's distilled again in the new one. Choosing another **Space** under Timing moves every file that you didn't give one here. With `--folders`, that's only between the spaces that the list names, so what's in one you take out of the list stays there.
- **One device sends each file.** If your laptops have the same `CLAUDE.md`, give it to `user` on only one of them. When a second one sends it, knowr keeps the first one's and says so on the Health page.
- **The device needs `tell` there.** The Configuration page takes no space without it. If the list names one anyway, no file moves, and Health says how to change that ([Choose what a device can do](spaces.md#choose-what-a-device-can-do)).

### When you stop collecting something

When you take a folder or a project off the list, or exclude some of its files, searches stop showing those files, and the claims that came only from them are removed. A claim with a source from anywhere else stays. The Configuration page says how many claims go before it saves, and it's one change in Recent, so you can undo it. To keep the claims, set **When you stop collecting a folder** under Approvals. If you add the folder again, its files are sent and distilled again.

### When you change or delete something

Edit your files as you always do. knowr picks up the change, and what you write wins over anything an agent noted:

- **Change a line,** and its claims change, along with related claims that it makes outdated.
- **Delete a line or a file,** and its claims go, unless another of your own files still says it. An agent's note that repeats it doesn't keep it. To keep such claims, set **When you delete a line** under Approvals.
- **When an agent's file loses a line,** its claims stay, since agents trim their notes to save space.

Each of these is a change in Recent, so you can undo it. Your files are your instructions, your rules, and your project files; `your_files` in the [approval rules](reference.md#approvals) lists them.

## How it works

- **Narrow mounts.** `knowr-vacuum` mounts only the files and folders on the allowlist, each read-only. Everything else in `~/.claude` doesn't exist inside the container. The container also has no network.
- **Nothing changes in your folders.** Sources are copies; removing knowr leaves your memories as they were.
- **An agent's memory files set no rules,** unless [you let that agent](connecting-agents.md#what-a-client-may-do). Your own instruction files always do.
- **Only changes are sent.** Re-running sends new and changed files, compared by SHA-256. With `--watch`, it checks every minute and sends a file once it has been unchanged for five minutes, so a memory edited several times in one session arrives once.
- **Deleted files stop showing.** A memory deleted from its folder is recorded as deleted, so `ask` and the hooks stop showing it. The record applies on its own, without distilling. Its earlier versions stay in git, readable by path.
- **It can wait.** `knowr pause vacuum` stops it sending until `resume`, when it sends what changed in the meantime. Add `--folder NAME` to pause or resume one folder and leave the rest running. The web UI's Health page shows what it's doing, has the same buttons, and lists each folder when there's more than one. With vacuums on several devices, each has its own row and buttons there, by its client's name, and `--client NAME` pauses, resumes, or restarts only that one. One on another device that's off or asleep shows as **Away**.
- **knowr skips files with secrets it recognizes.** The summary names the file and the line, and the rest of the batch is stored. It can miss some, so don't share folders that hold secrets.
- **Searchable at once.** A [model that distills](distill.md) then turns them into claims, which apply as your approval rules decide; set `vacuum_action: review` to make them all wait for a person. Only the newest waiting version of a file is distilled.

What a tool's preset mounts and reads is data in the image, one YAML file per tool; `knowr schema preset` prints the format. The Configuration page keeps its list in `vacuum.yaml` in knowr's data folder, which you can also write yourself. `--folders FILE` uses a file from somewhere else. Only one vacuum watches at a time on each device. With `--folders`, `--space`, or `--remote`, it watches only what that command names and leaves the list as it is, so to watch several tools that way, put them all in one file. To push to knowr on another machine, add `--remote https://...`, and name a preset or a file. If you made that knowr's [certificate](https.md) yourself, or a private authority did, add it with `--ca-file FILE`. The first time, it shows a code to [type on knowr's device](connecting-agents.md#from-another-device), and it keeps the token it gets in `~/.config/knowr/vacuum`. `--token-file FILE` uses another. Each computer has a token of its own: knowr tells their files apart by it, so `~/.claude/CLAUDE.md` on a laptop and on a desktop are two files, and changing or deleting one leaves the other. If its token stops working, start it again for another code. A vacuum that you remove from knowr first counts as another device. Details are in [spec/11-vacuum.md](../spec/11-vacuum.md).
