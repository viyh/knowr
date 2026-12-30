# Connecting agents

knowr gives every agent the same three tools, over [MCP](https://modelcontextprotocol.io/): `ask`, `tell`, and `distill`. To connect one:

```bash
knowr connect claude-code --apply
```

This shows what it would change in the agent's settings, asks, and then changes it: it adds knowr's tools, with a token of the agent's own, and knowr's [hooks](#hooks). It works with `claude-code`, `codex`, `agy`, and `copilot`, which is GitHub Copilot CLI. Everything else in the settings stays as it is, and so does anything of knowr's that's there already.

For Claude Code, Codex, and agy, it then lists the memory files that [the vacuum](vacuum.md) would collect, and asks whether to. It doesn't ask about an agent whose files are collected already, or when knowr is on another device.

To do it by hand, or for another agent, leave out `--apply`. It prints what to run or paste, and changes nothing. **Connect an agent**, on the Clients tab of the web UI's Configuration page, shows the same.

| Agent | Connects | Tools | Hooks |
|---|---|---|---|
| Claude Code | `knowr connect claude-code --apply` | Yes | Yes |
| Codex | `knowr connect codex --apply` | Yes | Yes |
| agy | `knowr connect agy --apply` | Yes | Yes |
| Copilot CLI | `knowr connect copilot --apply` | Yes | Yes |
| Claude Desktop | `knowr connect claude-desktop` | Yes | No |
| Ollama | [`knowr-chat`](#chat-with-a-local-model) | Yes | Built in |
| Any other MCP client | [With a token](#other-clients) | Yes | No |

Agents connect to `http://127.0.0.1:8765`, which only this computer can reach. For a laptop that uses the knowr on another device, see [below](#from-another-device).

## Each agent's ID and token

Every program that connects is a **client**, with an ID, a token, and permissions of its own, and it belongs to one user. The same agent on two devices is two clients, so you can tell them apart and remove one without the other.

- **Its name** is its device's name, then what the agent calls itself, such as `laptop-claude-code`. If it's [in a container](#in-a-container), its folder's name goes between them. Its ID, such as `c_4tq9m2x7h3wd`, never changes.
- **Its token** is in `~/.config/knowr`, in a file that only you can read, where the hooks and Claude Code read it. Codex, agy, and Copilot CLI also keep a copy in their own settings, which only you can read either.
- **To see your clients,** run `knowr client list`, or open **Configuration**, then **Clients**, in the web UI. **Health** shows what each one runs, its version, and when it was last used.
- **To cut one off,** open it on the Clients tab and choose **Remove client**, or run `knowr client remove NAME`. Its token stops working at once. `knowr connect AGENT --apply` connects the agent again, with a new one.
- **To give a client you set up yourself a new token,** open it on the Clients tab and choose **Regenerate token**, or run `knowr client regenerate NAME`.

A client that isn't used for 90 days stops working until it gets a new token.

## What a client may do

A new agent may `ask` and `tell` in every space its device gets, new ones too. To change that, open it on the Clients tab. It has a row for each space, with a check box for each permission, and one for new spaces. In a terminal, name everything it may do in a space, or in all of them:

```bash
knowr client set desk-claude-code --space kiln-app --allow ask
knowr client set desk-claude-code --every-space --allow ask --allow tell --allow distill
knowr client set desk-claude-code --no-space kiln-app
```

- **`--space`** changes only the spaces named, and the others stay as they are. Without `--allow`, the client gets what its type starts with there.
- **`--every-space`** changes all of them, in place of what you set for each, and new ones get the same. `--no-every-space` leaves only the ones that `--space` names, and no new ones.
- **`--no-space`** takes a space away. To the client, it doesn't exist.

`distill` lets an agent [distill](distill.md). An agent sees only the tools it may use, so start a new session after a change.

Every agent starts its sessions with your standing rules, so an agent can't add one unless you let it, with `rules`:

```bash
knowr client set desk-claude-code --every-space --allow ask --allow tell --allow rules
```

- **Without `rules`,** a rule that an agent tells knowr is kept as an ordinary claim. Agents can find it by asking, but no session starts with it, and it doesn't change or remove a rule you have.
- **It covers the agent's memory files too,** when [the vacuum](vacuum.md) on the same device collects them. knowr knows whose they are by the client's agent and device, which `knowr connect` and `knowr-vacuum` record. Without both, a memory file sets no rules.
- **What counts as yours** without any of this: your instruction files and rules, and those of your projects, what you add in the web UI or with `knowr tell` while signed in, what you approve in Review, and what you write on a page yourself.
- **It applies to what an agent says, and what changes in its memory files, from then on.** To make a rule of something from before, add it yourself in the web UI. To take back a rule it set, use `knowr undo`.
- **An agent that may `distill`** writes the claims for everyone's text, so let only one you trust do that too.

| Type | May have | Starts with |
|---|---|---|
| `agent` | `ask`, `tell`, `distill`, `rules` | `ask`, `tell` |
| `automation`, for a script | `ask`, `tell` | `ask`, and it always has an end date |
| `vacuum` | Sending memory files | The same |
| `distill` | `distill`, in the spaces you name or every space (`--every-space`) | The same |
| `link`, for knowr on another device | Fetching copies of the spaces that its device can ask, once they're [accepted there](spaces.md#accept-a-space), and sharing pages with the ones it can tell | The same |

No client can review, undo, or erase anything, change a setting, or manage users and other clients, whatever it's given. Those take a person who has signed in. A client also can't do more than its user may, in the [spaces its device gets](spaces.md).

## Devices

Each agent, and each vacuum, is on one of your **devices**: the one that knowr runs on, or another that uses the same knowr. knowr adds a device when you add its first client with `--device NAME`. `knowr device list` shows them.

Each device has a space of its own, where what its agents tell knowr stays. [Spaces and devices](spaces.md) has how to share more between devices, and what to do when you lose one.

## From another device

A second device can use the same knowr, with no knowr of its own. It needs Docker, and that knowr has to be reachable over HTTPS with TLS 1.3. [Reach knowr from your other devices](https.md) sets that up on a home network.

**1. Install the `knowr` command,** without starting knowr:

```bash
docker run --rm viyh/knowr knowr install --command-only | sh
```

**2. Connect your agents,** as many as you name. This shows what changes, and then a device setup code:

```bash
knowr connect claude-code codex --url https://knowr.example.com --apply
```

**3. Enter the device setup code on knowr's device,** within 10 minutes. Open **Devices** in the web UI's user menu, or run `knowr device approve CODE`. It says what asks to connect and [what it could do](spaces.md#choose-what-a-device-can-do), and nothing is connected until you approve it. Do that only if you started it yourself. Your agents then get knowr's tools and [hooks](#hooks), each with a token of its own, as they do next to knowr.

**4. Collect its memory files.** The first time, this shows a device setup code too. [The vacuum](vacuum.md) has the rest:

```bash
knowr vacuum claude-code --watch --remote https://knowr.example.com
```

- **If you made the certificate yourself,** or a private authority did, add it to the computer's own trusted certificates, which `curl` and the agents use. The vacuum runs in a container that can't see those, so give it the certificate with `--ca-file FILE`.
- **Where nobody can enter a device setup code,** make the token on knowr's device with `knowr client add --agent codex --device NAME`, or for the vacuum, `knowr client add knowr-vacuum --type vacuum --device NAME`. Keep it in a file that only you can read, and add `--token-file FILE`.
- **If the address changes,** run `knowr connect` again with the new one.
- **To use two knowrs from one agent,** such as your own and [a team's](teams.md), name the second: `--name knowr-team`. It gives its tools, and only the main one's hooks run.

## In a container

An agent in a container, such as a dev container, gets a folder that stands for its home folder, with its settings, its hooks, and a token. The container needs `curl` for the hooks, and nothing else of knowr's.

**1. Let containers reach knowr.** On knowr's own device, that takes a Docker network they share. You do this once:

```bash
docker network create agents
knowr update --network agents
```

**2. Make the folder.** It shows what goes in it, and asks first:

```bash
knowr connect codex --files ./agent-home
```

If knowr is on another device, skip the first step and add `--url https://knowr.example.com`. It then shows a device setup code, as [above](#from-another-device).

**3. Start the container** on that network, with the folder copied into its home folder:

```bash
docker run -it --network agents -v ./agent-home:/agent-home:ro my-agent-image sh -c 'cp -R /agent-home/. ~ && exec codex'
```

Or mount the folder as the whole home folder, which also keeps the agent's sign-in between runs.

- **The folder holds a token.** Only you can read it, and git leaves it alone. Mount it, and don't build it into an image. If the container runs as another user, that user has to be able to read it.
- **The copy replaces** settings files that the image has at the same paths. To add to those instead, put them in the folder before the second step.
- **Give each container its own folder** if you want knowr to tell them apart. Each folder's token is a client of its own, named for the device, the folder, and the agent.
- **On the shared network,** other containers reach knowr's ports too, over plain HTTP that doesn't leave the computer. They still need a token, or a password for the web UI, so put only containers you trust there.

## Hooks

An agent calls `ask` when it decides to. Hooks make that automatic in Claude Code, Codex, agy, and Copilot CLI: each session starts with your standing rules (the project's own, what your instruction files say, and the other claims on your `policy` pages, with the ones the agent loads itself last) and a map of what knowr covers, and each prompt gets the notes that match it.

`knowr connect AGENT --apply` adds them, and without `--apply` prints what to add:

| Agent | Where the hooks go | Also in |
|---|---|---|
| Claude Code | `~/.claude/settings.json` | [claude-code-hooks.json](../scripts/claude-code-hooks.json) |
| Codex | `~/.codex/hooks.json`; then run `/hooks` in Codex and trust them | [codex-hooks.json](../scripts/codex-hooks.json) |
| agy | `~/.gemini/config/hooks.json` | [agy-hooks.json](../scripts/agy-hooks.json) |
| Copilot CLI | `~/.copilot/hooks/knowr.json` | [copilot-hooks.json](../scripts/copilot-hooks.json) |

Codex skips a new or changed hook, without a message, until you trust it.

- **What matches:** a note that has at least two of your prompt's words (`--min-terms`), in its text, its headings, or its page's title or `keywords`, or a claim close to your prompt in meaning. Everyday words don't count, so "thanks, looks good" adds nothing. When only one word is left, as in "what about the kiln?", it must be what a page is about. Notes need a closer match than `ask` does, so a loosely worded prompt may still need `ask`, which the agent calls through MCP.
- **Your project comes first:** notes about the project you're in rank higher. knowr finds them by the session's folder: pages named for it, and facts collected from it. If your prompt names another project, nothing is moved up.
- **It stays out of the way:** nothing is added when nothing matches, and if knowr isn't running, your prompt goes through as usual.
- **If the agent's token stops working,** the next session starts with a message that gives the command to fix it, `knowr connect AGENT --apply`. Your prompts still go through.
- **See what they add:** the web UI's Home shows how many sessions and prompts got something in the last 7 days, and how many of the agents' own searches found nothing close. They come from the [access log](maintaining.md#see-what-was-used), which never has what was asked.

**To try them first,** this runs one Claude Code session with the hooks and knowr's tools, from any folder, without changing your settings:

```bash
git clone https://github.com/viyh/knowr.git ~/knowr-repo
claude --settings ~/knowr-repo/scripts/claude-code-hooks.json --mcp-config ~/knowr-repo/scripts/claude-code-mcp.json
```

## agy in print mode

In print mode (`agy -p`), agy denies tool calls it can't ask you about. To let it use knowr there, add these rules under `permissions.allow` in agy's `settings.json`, or pass them with `--settings` for one run:

```json
{"permissions": {"allow": ["mcp(knowr/ask)", "mcp(knowr/tell)"]}}
```

## Chat with a local model

`scripts/knowr-chat` chats with an Ollama model that uses knowr. The chat starts with your standing rules and knowr's topic map, and each message gets the notes that match it, as [hooks](#hooks) do. The model can also call `knowr_ask` to search further, and `knowr_tell` to save what you ask it to keep. Notes come with each message because not every model calls a tool when it should.

It's in knowr's repository, and runs on your computer with [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/viyh/knowr.git ~/knowr-repo
cd ~/knowr-repo
./scripts/knowr-chat muse-glimmer-1.5:30b
./scripts/knowr-chat muse-glimmer-1.5:30b "How do I add a Python package?"
```

With no question, it starts a chat: `/clear` starts over, and `/bye` exits. What it asks and tells knowr is shown as it happens, and what it tells knowr carries the note `knowr-chat with MODEL`.

- `--space` picks the space (default: your [default space](maintaining.md#rename-a-space-or-choose-your-default)).
- `KNOWR_CONTAINER` names knowr's container (default: `knowr`).
- `OLLAMA_HOST` is where Ollama answers, as Ollama reads it (default: `127.0.0.1:11434`).

## Other clients

For any other MCP client, or a script, add a client. This prints its token, once:

```bash
knowr client add my-agent
knowr client add nightly-report --type automation --expires 2027-06-30T00:00:00Z
```

knowr puts the device's name in front, as in `desk-my-agent`. An automation isn't on a device, so its name stays as it is.

- **Over HTTP:** connect to `http://127.0.0.1:8765/mcp`, and send the token as `Authorization: Bearer TOKEN`. A script can use [the API](../spec/12-interfaces.md#http) on the same port.
- **Over stdio:** run `docker exec -i --env KNOWR_TOKEN knowr knowr mcp`, with the token in `KNOWR_TOKEN`. Claude Desktop connects this way.

If the vacuum collects the client's memory files, add `--agent` with the name of its [preset](vacuum.md), and `--device` with the name of the device it's on, if knowr doesn't run there. [`rules`](#what-a-client-may-do) needs both to cover those files.

Keep the token in a file that only you can read or in a secret store, never on a command line, where other programs can see it.

## While knowr is down

`tell` doesn't queue: when knowr is down, there's nothing to hold the text. The fallback is the agent's own memory files, which the [vacuum](vacuum.md) reads and sends once knowr is back:

- **knowr's instructions and `tell`'s error** say to keep the text in the agent's own memory files when `tell` fails because knowr is down.
- **An agent that starts while knowr is down** gets no knowr tools and no instructions. For Claude Code, `knowr connect claude-code` prints a line to add to `~/.claude/CLAUDE.md` that covers this case.

A memory file that's deleted before the vacuum sends it, or rewritten without the fact before it's distilled, takes the fact with it.
