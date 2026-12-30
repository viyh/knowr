# Reference

- [Commands](#commands)
- [Settings](#settings)
- [The data folder](#the-data-folder)
- [Environment variables](#environment-variables)

## Commands

[Installing knowr](getting-started.md#1-install-knowr) puts `knowr` on your computer. Sign in with `knowr login` before the commands that need to know who you are. Commands that work on a space take `--space S`, a name or an ID; without it, they use [your default space](maintaining.md#rename-a-space-or-choose-your-default). `knowr COMMAND --help` lists every option.

### Install and run

| Command | Does |
|---|---|
| `docker run --rm viyh/knowr knowr install [--data DIR] [--port PORT] [--agent-port PORT] [--image IMAGE]` | Print a script that [installs knowr](getting-started.md#1-install-knowr); pipe it to `sh` to run it |
| `docker run --rm viyh/knowr knowr install --command-only [--image IMAGE]` | The same, for only the `knowr` command, on a computer that uses a knowr elsewhere |
| `knowr start` | Start knowr, the vacuum, and distilling; run it again after choosing a model, or adding a folder or a model's key, in the web UI |
| `knowr stop` | Stop all three until `knowr start` |
| `knowr update [--image IMAGE] [--no-pull] [--agent-port PORT]` | [Update knowr](maintaining.md#update), change to another image, or open the port agents connect to |
| `knowr vacuum [PRESET] [--dry-run \| --watch]` | Collect your agents' memory files, once or as they change. With `--watch`, PRESET joins [the list of what's collected](vacuum.md); `knowr vacuum --help` lists [every option](vacuum.md) |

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
| `knowr review` | Approve, reject, or send back queued and waiting changes, in an interactive terminal |
| `knowr recheck [--dry-run]` | Decide waiting changes again after the approval rules change, applying what now passes |

### Distill and tidy

| Command | Does |
|---|---|
| `knowr distill [--change ID]` | Print a worksheet, or submit operations with `--worksheet ID --ops FILE` |
| `knowr distill --model NAME [--change ID \| --all]` | Distill queued changes with a model from `models.yaml` |
| `knowr distill --watch [--every-space]` | Keep distilling as changes arrive, with the model chosen with `knowr model use`, in one space or every space |
| `knowr model list` | List the models in `models.yaml`, and which one distills |
| `knowr model use [NAME] [--space S]` | Choose the model that distills unattended, and start it, or show which one does. A hosted one needs the [spaces it's sent](distill.md#pick-what-a-hosted-model-is-sent), with `--space` once for each |
| `knowr model use --search [NAME]` | Choose the [model that searches](search.md) by meaning, or show it |
| `knowr defrag [--dry-run]` | Gather what's about one subject, merge claims that say the same, and organize big pages, or only show how fragmented the space is |
| `knowr lint` | Check for stale claims, claims whose source has moved on, missing or ungrounded sources, duplicates, broken links, and old changes |
| `knowr lint --worksheet` | Open changes for the findings that need judgment, for a distill run to resolve |
| `knowr pause vacuum\|distill [--folder NAME] [--client NAME]` | Make the vacuum, one folder of it, or distilling wait until it's resumed, even after a restart |
| `knowr resume vacuum\|distill [--folder NAME] [--client NAME]` | Let what's paused go on. `--client` is for the vacuum on [one device](vacuum.md#how-it-works) of several |
| `knowr restart vacuum\|distill` | Restart a watcher, which also has a model try failed changes again |
| `knowr read-only on\|off` | [Keep anything from being added or changed](maintaining.md#keep-anything-from-changing), while questions still work, until it's off |

### Sign in

| Command | Does |
|---|---|
| `knowr setup [--reset]` | Print a link to choose the owner's username and password; `--reset` is for a lost password |
| `knowr login` | Sign in, so that commands can do what you may do |
| `knowr logout` | Sign out |
| `knowr password` | Change your password, which signs you out everywhere |
| `knowr ui` | Print the [web UI](using-knowr.md#the-web-ui)'s address |

### Connect

| Command | Does |
|---|---|
| `knowr connect AGENT... --apply` | Show what [connecting](connecting-agents.md) Claude Code, Codex, agy, or Copilot CLI, or several of them, changes in their settings, ask, and then change it. Then ask whether to collect their memory files |
| `knowr connect AGENT... --url URL [--token-file FILE] --apply` | The same, for a knowr [on another device](connecting-agents.md#from-another-device). It shows a device setup code to enter there, unless a file has the token |
| `knowr connect AGENT... [--url URL] --files FOLDER` | Put the settings in a folder, for an agent [in a container](connecting-agents.md#in-a-container) |
| `knowr connect AGENT [--url URL]` | Print the steps that connect Claude Code, Claude Desktop, Codex, agy, or Copilot CLI |
| `knowr client list` | List the [clients](connecting-agents.md#each-agents-id-and-token): each one's ID, name, type, device, permissions, spaces, and last use |
| `knowr client add [NAME] [--agent AGENT] [--device NAME] [--type TYPE] [--allow PERMISSION] [--space S] [--every-space] [--expires TIME] [--user NAME]` | Add a client, and print its token once. Without a name, it's named after its agent. Its device's name goes in front: the one you give, or the one knowr runs on |
| `knowr client set NAME [--space S] [--every-space] [--allow PERMISSION] [--no-space S] [--no-every-space]` | Change [what a client may do](connecting-agents.md#what-a-client-may-do) in a space, or in every one |
| `knowr client regenerate NAME` | Give a client a new token in place of its old one |
| `knowr client remove NAME` | Remove a client, so its token stops working |
| `knowr device list` | List your [devices](spaces.md), with the spaces each one can ask and tell, the clients on it, and its public folders |
| `knowr device set DEVICE [--space S] [--allow PERMISSION] [--no-space S] [--public-folder FOLDER] [--no-public-folder FOLDER] [--yes]` | Choose [what a device can do](spaces.md#choose-what-a-device-can-do) in a space, or take a space from it; or mark a [folder that other people can read](spaces.md#folders-that-other-people-can-read) |
| `knowr device approve CODE [--name NAME]` | Approve a device's [request to connect](connecting-agents.md#from-another-device), by the device setup code on its screen, or refuse it |
| `knowr device rename DEVICE NAME` | Give a device another name, and its clients, whose names start with it |
| `knowr device remove DEVICE` | Remove a device and its clients, so their tokens stop working |
| `knowr sharing` | Show your [shared spaces](spaces.md#share-pages), the pages your devices share there, what other devices offer, and what waits for you |
| `knowr sharing create NAME [--description TEXT] [--page PAGE] [--with DEVICE] [--read-only] [--keep CLAIM] [--yes]` | Make a shared space, with these pages, for these devices |
| `knowr sharing add SPACE PAGE... [--keep CLAIM] [--device DEVICE] [--yes]` | Share pages, with their subpages. It shows what would go, and asks |
| `knowr sharing remove SPACE PAGE... [--device DEVICE]` | Stop sharing pages |
| `knowr sharing accept SPACE [--yes]` | [Accept a space](spaces.md#accept-a-space) that another device's knowr offers this one |
| `knowr sharing decline SPACE` | Decline one, or leave one that you accepted |
| `knowr sharing set automatic\|ask_first\|off\|default [--space SPACE] [--device DEVICE] [--yes]` | Choose [what happens](spaces.md#ask-first-or-share-nothing-more) to what a device learns about the pages it shares. If that lets go what was held back, it shows it, and asks. Without `--space`, it changes the default |
| `knowr sharing approve SPACE [CLAIM...] [--device DEVICE]` | Share what waits, or was kept back |
| `knowr sharing keep SPACE CLAIM... [--device DEVICE]` | Keep claims back |
| `knowr sharing delete SPACE [--yes]` | Delete a shared space. The pages stay where they came from |
| `knowr link` | List the knowrs on other devices that this one gets [copies](spaces.md#keep-copies-for-when-the-other-knowr-is-off) from |
| `knowr link URL [--ca-file FILE] [--token-file FILE] [--rules]` | Link to another device's knowr, which offers this one the spaces that it can ask there. It gets a copy of each that you [accept](spaces.md#accept-a-space), and can share pages with the shared ones. It shows a device setup code to enter there, unless a file has the token. `--rules` takes their rules as rules here too |
| `knowr link URL --remove` | Remove a link, with its token and copies, and end the token on the other knowr if it answers |
| `knowr hook <claude-code\|codex\|agy\|copilot>` | Print context for an agent's hook: the standing rules and topic map at session start, and the notes that match each prompt |
| `knowr mcp` | MCP over stdio, with a client's token in `KNOWR_TOKEN` |

### Spaces and files

| Command | Does |
|---|---|
| `knowr space list` | List [spaces](spaces.md), their IDs, whose each is, and their descriptions |
| `knowr space create NAME [--description TEXT] [--device DEVICE] [--user] [--team]` | With `--user`, make your `user` space; without it, a `shared` space that knowr's own device and each `--device` tell directly. To share pages, use `knowr sharing create`. A team space redacts what looks like personal data (`--team` is unstable) |
| `knowr space rename SPACE NAME` | [Rename a space](maintaining.md#rename-a-space-or-choose-your-default) |
| `knowr space default [SPACE]` | Show your default space, or choose another |
| `knowr space id [SPACE]` | Print a space's ID, which stays when it's renamed |
| `knowr index --rebuild` | Rebuild the index from git |
| `knowr schema NAME` | Print a JSON Schema (`envelope`, `operations`, `defrag-operations`, `receipt`, `vacuum`, `preset`, `worksheet`, `access`, or `debug`) |
| `knowr prompt distill\|defrag` | Print what a model that distills or defrags is told to do |

### Teams

These are unstable, and may change without notice.

| Command | Does |
|---|---|
| `knowr user list` | List the [users](teams.md#users), with their roles and priorities |
| `knowr user add NAME [--role SPACE=ROLE] [--priority N] [--admin]` | Add a user, and ask for their first password |
| `knowr user set NAME [--role SPACE=ROLE] [--priority N] [--admin] [--password]` | Change a user |
| `knowr user remove NAME` | Remove a user and their clients; what they added stays |
| `knowr connect AGENT --url URL --name NAME --apply` | Connect an agent to a team's knowr, next to its main one |
| `knowr share (CLAIM... \| --text TEXT) --to SPACE [--from SPACE] [--url URL]` | Send chosen claims or text to another space, here or on another knowr, after a personal-data check |
| `knowr undo --user NAME [--since 7d] --reason TEXT` | Undo what one user's agents applied lately, newest first |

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
| `sharing.mode` | `automatic` | What happens to what a device learns about the pages it [shares](spaces.md#ask-first-or-share-nothing-more): `automatic`, `ask_first`, or `off` |
| `web_ui.sign_in_lasts` | `30d` | How long a browser stays signed in, from its next sign-in |
| `cli.sign_in_lasts` | `1h` | How long `knowr login` lasts, from the next one |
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
| `channels` | `agent`, but `user` for the web UI and `imported` for the vacuum | How far each way in is trusted: `mcp`, `api`, `cli`, `ui`, `vacuum`, `lint`, and `share` |

### Approvals

In `.knowr/approvals.yaml`, next to the space's `config.yaml`:

| Setting | Default | What it does |
|---|---|---|
| `defaults.action` | `auto` | What happens to a change: `auto` applies it, `auto-if-additive` applies it if it only adds, and `review` has it wait for you |
| `defaults.stale_after` | `180d` | How long a claim goes without a new source before lint lists it |
| `apply_after` | `1d` | How long a change waits for you before it applies on its own |
| `rules` | none | An action or `stale_after` for some pages, by `kind` or `path`. The last rule that matches wins. |
| `user_files` | your instruction files and rules, and those of your projects | Which collected files you write yourself. What they say wins over what agents noted. |
| `disputes.lead` | `1` | On a [team](teams.md#when-people-disagree), how much more support one side needs to win a dispute at once |
| `disputes.settle_after` | `1d` | How long a dispute stays open before knowr settles it |
| `disputes.lower_priority` | `dispute` | On a [team](teams.md#when-people-disagree), what a lower-priority user's change to a higher-priority user's claim does: `dispute`, `replace`, or `note` |
| `late_facts` | `history` | What to do with a fact older than the claim it would replace: keep it as `history`, or make it a `dispute` |
| `undated_since` | `source` | The date of a claim without one: its newest source's, or the day it was `recorded` |
| `personal_data` | `allow` | What happens to text that looks like personal data. See [Teams](teams.md#making-the-teams-space). |
| `instruction_files` | your agents' instruction files, rules, and memories | Which collected files you wrote for your agents |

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
  users.yaml           who can sign in, with hashes of their passwords
  clients.yaml         the programs that connect, with hashes of their tokens
  devices.yaml         the devices they're on, and the spaces each one gets
  shared.yaml          the shared spaces kept here
  shared/              what each device shares with them
  sharing.yaml         the pages your devices share, with hashes of the claims that were shared
  sign-ins.json        signed-in browsers and terminals, as hashes
  paused.yaml          what's paused, and whether read-only mode is on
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
| `KNOWR_CONTAINER` | `knowr` | The container's name, for the commands knowr shows you. knowr answers to it on a Docker network |
| `KNOWR_UI_PORT` | `8767` | The web UI's port. Empty turns it off. |
| `KNOWR_PORT` | `8765` | The port for agents and scripts, inside the container |
| `KNOWR_AGENT_PORT` | `8765` | The port agents connect to on this computer, for the steps knowr shows you |
| `KNOWR_DEVICE` | none | The name of the device knowr runs on. `knowr install` and `knowr update` set it to the computer's |
| `KNOWR_ALLOWED_HOSTS` | none | Host names to answer besides local ones, such as a proxy's |
| `KNOWR_SETUP_CODE_FILE` | none | A file that holds the code for the first setup, at least 20 characters, in place of the one `knowr setup` makes |
| `KNOWR_BOOTSTRAP_TOKEN_FILE` | none | A file that holds a first agent's token, made with `knowr client generate` |
| `TZ` | none | The time zone |

For the `knowr` command and [the scripts](../scripts/), on your computer:

| Variable | Default | What it does |
|---|---|---|
| `KNOWR_CONTAINER` | `knowr` | The container to use |
| `KNOWR_IMAGE` | the image knowr runs, or `viyh/knowr` without one | The image the vacuum and distilling run, and `knowr connect` where there's no knowr |
| `OLLAMA_HOST` | `127.0.0.1:11434` | Where `knowr-chat` finds Ollama |
