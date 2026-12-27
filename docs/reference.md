# Reference

- [Commands](#commands)
- [Settings](#settings)
- [The data folder](#the-data-folder)
- [Environment variables](#environment-variables)

## Commands

[Installing knowr](getting-started.md#1-install-knowr) puts `knowr` on your computer. `docker exec -it knowr knowr COMMAND` runs these too, except for the first table's. Commands that work on a space take `--space S`; the default is `me`. `knowr COMMAND --help` lists every option.

### Install and run

| Command | Does |
|---|---|
| `docker run --rm viyh/knowr knowr install [--data DIR] [--port PORT] [--image IMAGE]` | Print a script that [installs knowr](getting-started.md#1-install-knowr); pipe it to `sh` to run it |
| `knowr start` | Start knowr, the vacuum, and distilling; run it again after adding a folder or a model's key |
| `knowr stop` | Stop all three until `knowr start` |
| `knowr update [--image IMAGE] [--no-pull]` | [Update knowr](maintaining.md#update), or change to another image |
| `knowr vacuum [PRESET] [--dry-run \| --watch]` | Collect your agents' memory files, once or as they change; `knowr vacuum --help` lists [every option](vacuum.md) |

### Ask and tell

| Command | Does |
|---|---|
| `knowr ask [QUERY] [--map] [--page P] [--budget N] [--as-of DATE] [--archived]` | Search, fetch a page or raw source, or show the standing rules and topic map; with `--as-of`, the claims as they stood on a date; with `--archived`, also what's archived |
| `knowr tell [FILE\|-] [--note TEXT] [--confirm-personal-data]` | Push a source and print its receipt |

### See, review, and undo changes

| Command | Does |
|---|---|
| `knowr recent [--since 7d]` | List what applied lately, with counts and anything worth a look |
| `knowr show CHANGE` | Show one change, open or applied, as review does |
| `knowr undo CHANGE --reason TEXT` | Undo an applied change in a new commit; `--redo` distills its source again |
| `knowr archive TARGET`, `knowr unarchive TARGET` | [Archive](using-knowr.md#archive-what-you-dont-need) a claim, by ID, or a page and its subpages, by path, or bring them back |
| `knowr erase SOURCE [--dry-run]` | [Erase a source for good](using-knowr.md#erase-a-source-for-good), with its claims and its history, in an interactive terminal |
| `knowr review [--as NAME]` | Approve, reject, or send back queued and waiting changes, in an interactive terminal |
| `knowr recheck [--dry-run]` | Decide waiting changes again after the approval rules change, applying what now passes |

### Distill and tidy

| Command | Does |
|---|---|
| `knowr distill [--change ID]` | Print a worksheet, or submit operations with `--worksheet ID --ops FILE` |
| `knowr distill --model NAME [--change ID \| --all]` | Distill queued changes with a model backend from `models.yaml` |
| `knowr distill --watch [--every-space]` | Keep distilling as changes arrive, with the model chosen with `knowr model use`, in one space or every space (`--every-space` is unstable) |
| `knowr model list` | List the model backends in `models.yaml`, and which one distills |
| `knowr model use [NAME]` | Choose the model that distills unattended, or show it |
| `knowr model use --search [NAME]` | Choose the [model that searches](search.md) by meaning, or show it |
| `knowr defrag [--dry-run]` | Gather what's about one subject, merge claims that say the same, and organize big pages, or only show how fragmented the space is |
| `knowr lint` | Check for stale claims, claims whose source has moved on, missing or ungrounded sources, duplicates, broken links, and old changes |
| `knowr lint --worksheet` | Open changes for the findings that need judgment, for a distill run to resolve |
| `knowr pause vacuum\|distill [--folder NAME]` | Make the vacuum, one folder of it, or distilling wait until it's resumed, even after a restart |
| `knowr resume vacuum\|distill [--folder NAME]` | Let what's paused go on |
| `knowr restart vacuum\|distill` | Restart a watcher, which also has a model try failed changes again |

### Connect

| Command | Does |
|---|---|
| `knowr connect CLIENT --apply` | Show what connecting Claude Code, Codex, agy, or Copilot CLI changes in its settings, ask, and then change it |
| `knowr connect CLIENT [--http]` | Print the commands or config that connect Claude Code, Claude Desktop, Codex, agy, or Copilot CLI |
| `knowr ui` | Print a link that signs a browser in to the [web UI](using-knowr.md#the-web-ui) |
| `knowr hook <claude-code\|codex\|agy\|copilot>` | Print context for an agent's hook: the standing rules and topic map at session start, and the notes that match each prompt |
| `knowr mcp` | MCP over stdio, for local clients |
| `knowr token create\|list\|revoke\|generate` | Manage network tokens; `revoke --member NAME` revokes every token of a member (unstable) |

### Spaces and files

| Command | Does |
|---|---|
| `knowr space list` | List spaces and their descriptions |
| `knowr space create NAME [--description TEXT] [--team]` | Make a space; a team space redacts what looks like personal data (`--team` is unstable) |
| `knowr index --rebuild` | Rebuild the index from git |
| `knowr schema NAME` | Print a JSON Schema (`envelope`, `operations`, `defrag-operations`, `receipt`, `vacuum`, `preset`, `worksheet`, `access`, or `debug`), or a guide for the agent that distills: `instructions`, or `defrag` |

### Teams (unstable)

| Command | Does |
|---|---|
| `knowr connect CLIENT --url URL --member NAME --computer NAME` | Print the setup that connects a member's client to a team's knowr (unstable) |
| `knowr share (CLAIM... \| --text TEXT) --to SPACE [--from SPACE] [--url URL]` | Send chosen claims or text to another space, here or on another knowr, after a personal-data check (unstable) |
| `knowr undo --member NAME [--since 7d] --reason TEXT` | Undo what one member's agents applied lately, newest first (unstable) |
| `knowr member list\|set NAME --priority N\|remove NAME` | Members' priorities in disputes (unstable) |

## Settings

Change these on the web UI's Configuration page, or in the files below. The page edits the same files and keeps your comments, and asks first when a change loosens a check, or sends text or a key somewhere new. A setting knowr can't use stops the start, and `docker logs knowr` names the file and the problem.

### Settings for all of knowr

In `config.yaml` in the data folder:

| Setting | Default | What it does |
|---|---|---|
| `timezone` | your computer's, if knowr can see it, or else UTC | The time zone for dates and times. Restart knowr after changing it. |
| `distill.model` | none | The model that [distills unattended](distill.md#leave-it-running) |
| `distill.interval` | `60s` | How often it checks for changes to distill |
| `search.enabled` | `true` | Whether searches use a [search model](search.md) |
| `search.model` | `built-in` | Which one: `built-in`, or one in `models.yaml` |
| `web_ui.sign_in_lasts` | `30d` | How long a browser stays signed in, from its next sign-in |
| `logs.keep` | `365d` | How long the [access log](maintaining.md#see-what-was-used) is kept |
| `logs.debug` | `false` | Whether to also log the text of questions, prompts, answers, and errors |
| `logs.keep_debug` | `7d` | How long that text is kept |

**The time zone** comes from the first of: `TZ` on the run command (`-e TZ=America/New_York`), `timezone`, your computer's zone if you mount it (`-v /etc/localtime:/etc/localtime:ro`, which works under Colima and on Linux), and UTC.

### A space's settings

In `.knowr/config.yaml` in the space's folder, such as `~/knowr/spaces/me`. If you edit a space's files yourself, commit them with git; the web UI does that for you.

| Setting | Default | What it does |
|---|---|---|
| `description` | empty | What belongs in the space. Agents and models see it. |
| `ask.default_budget` | `2000` | The most tokens an agent gets back from one search, when it doesn't ask for a size |
| `ask.include_queued` | `true` | Whether searches show sources that aren't claims yet |
| `map.enabled` | `true` | Whether an agent that asks without a question gets the topic map |
| `map.keywords` | `8` | How many keywords knowr works out for each page and section |
| `map.summary` | `true` | Whether connected agents see a line about the space |
| `tell.worksheet_budget` | `6000` | How much text, in tokens, a model gets at once when it distills |
| `tell.max_operations` | `100` | The most operations in one answer |
| `tell.max_submissions` | `3` | How many tries an answer gets to pass its checks |
| `tell.max_claim_length` | `1000` | The longest claim, in characters |
| `tell.vacuum_action` | `rules` | Whether vacuumed changes follow the approval rules, or always wait (`review`) |
| `tell.uncollected` | `remove` | What happens to claims from a folder you stop collecting: `remove` or `keep` |
| `tell.deleted` | `remove` | What happens to claims whose lines you [delete from your own files](vacuum.md#when-you-change-or-delete-something): `remove` or `keep` |
| `check.enabled` | `true` | Whether claims close in meaning are checked against each other, so an outdated one doesn't stay |
| `check.limit` | `20` | The most checks to start at a time |
| `check.similar` | `0.75` | How close in meaning two claims must be to be checked, from `0.5` to `1` |
| `check.same_page` | `0.65` | The same, for two claims on one page |
| `lint.old_after` | `14d` | How long a change can stay open before lint lists it |
| `defrag` | on | See [Defrag](defrag.md#settings) |
| `channels` | `agent`, but `owner` for the web UI and `imported` for the vacuum | How far each way in is trusted: `mcp`, `http`, `cli`, `ui`, `vacuum`, `lint`, and `share` |

### Approvals

In `.knowr/approvals.yaml`, next to the space's `config.yaml`:

| Setting | Default | What it does |
|---|---|---|
| `defaults.action` | `auto` | What happens to a change: `auto` applies it, `auto-if-additive` applies it if it only adds, and `review` has it wait for you |
| `defaults.stale_after` | `180d` | How long a claim goes without a new source before lint lists it |
| `apply_after` | `1d` | How long a change waits for you before it applies on its own |
| `rules` | none | An action or `stale_after` for some pages, by `kind` or `path`. The last rule that matches wins. |
| `your_files` | your instruction files and rules, and those of your projects | Which collected files you write yourself. What they say wins over what agents noted. |
| `disputes.lead` | `1` | On a [team](teams.md#when-members-disagree), how much more support one side needs to win a dispute at once |
| `disputes.settle_after` | `1d` | How long a dispute stays open before knowr settles it |
| `disputes.lower_priority` | `dispute` | On a [team](teams.md#when-members-disagree), what a lower-priority member's change to a higher-priority member's claim does: `dispute`, `replace`, or `note` |
| `late_facts` | `history` | What to do with a fact older than the claim it would replace: keep it as `history`, or make it a `dispute` |
| `undated_since` | `source` | The date of a claim without one: its newest source's, or the day it was `recorded` |
| `personal_data` | `allow` | What happens to text that looks like personal data. See [Teams](teams.md#making-the-teams-space). |
| `own_instructions` | your agents' instruction files, rules, and memories | Which collected files you wrote for your agents |

`wait` holds some changes for you whatever the rules say. Each is `true` or `false`:

| Under `wait` | Default | Holds |
|---|---|---|
| `project_rules` | `true` | Rules from a [project's own files](vacuum.md#project-files) that would reach other projects. These wait until you decide. |
| `merge` | `true` | Merged claims that leave out some of their words |
| `conflict` | `false` | Claims that contradict another |
| `stronger_claim` | `false` | Replacing a claim from a stronger source: reviewed, then agent, then imported |
| `removal` | `false` | Removing a claim |
| `late_fact` | `false` | Facts older than the claim they replace |
| `instruction` | `false` | Lines skipped because they tell an agent what to do |
| `secret` | `false` | Lines skipped as secrets, which never reach a page |
| `left_out` | `false` | Parts of an answer left out, or lines missed, after the last try |
| `truncated` | `false` | Changes made without seeing every related claim, because they didn't fit |
| `share` | `false` | Text shared from another space |

For example, to see every change to your policy pages before it applies:

```yaml
version: 0
rules:
  - kind: policy
    action: review
```

After changing these, `knowr recheck` decides what's already waiting again.

`.knowr/secrets.yaml`, which is optional, adds secret formats to look for and values to allow. [The spec](../spec/03-security.md) has its format.

## The data folder

```
~/knowr/
  config.yaml          settings for all of knowr
  models.yaml          the models that can distill or search
  vacuum.yaml          the folders the vacuum collects
  tokens.yaml          network tokens, as hashes
  members.yaml         members' priorities, for teams
  sessions.json        signed-in browsers, as hashes
  paused.yaml          what's paused
  logs/                what was asked of knowr and what it did, a file for each day
  collected.yaml       the vacuum's folders as knowr last saw them
  runner.key           the key for command-line models
  failed-runs/    answers that failed every try, which can quote your sources
  spaces/me/           a space: a git repo with your pages, sources, and its settings
```

Some of these appear only once they're used. [How it works](how-it-works.md#spaces-pages-and-claims) shows what's in a space.

## Environment variables

On knowr's run command, with `-e`:

| Variable | Default | What it does |
|---|---|---|
| `KNOWR_CONTAINER` | `knowr` | The container's name, for the commands knowr shows you |
| `KNOWR_UI_PORT` | `8767` | The web UI's port. Empty turns it off. |
| `KNOWR_PORT` | `8765` | The port for HTTP clients |
| `KNOWR_ALLOWED_HOSTS` | none | Host names to answer besides local ones, such as a proxy's |
| `KNOWR_BOOTSTRAP_TOKEN_FILE` | none | A file that holds a first `write` token, made with `knowr token generate` |
| `TZ` | none | The time zone |

For the `knowr` command and [the scripts](../scripts/), on your computer:

| Variable | Default | What it does |
|---|---|---|
| `KNOWR_CONTAINER` | `knowr` | The container to use |
| `KNOWR_IMAGE` | the image knowr runs | The image the vacuum and distilling run |
| `KNOWR_REVIEWER` | your git name | The name recorded when you approve or undo a change with `knowr` |
| `OLLAMA_HOST` | `127.0.0.1:11434` | Where `knowr-chat` finds Ollama |
