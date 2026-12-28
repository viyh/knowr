# Security

knowr holds personal, private, and confidential context. Most instances will never change their defaults, so the defaults must be safe.

## Data classes

| Data | Where it lives | Control |
|---|---|---|
| Secrets (passwords, keys, tokens, recovery codes) | Nowhere | Intake rejects them. Lines the agent skips as `secret` are redacted. Operation text is scanned too ([06-sources.md](06-sources.md), [08-operations.md](08-operations.md)). |
| Personal | A device's own space, or a user's | Only its user can read it, with the clients on that device, or on all of that user's devices. |
| Group or confidential | A shared space | Only users with a role in it can read it, with the clients on the devices they picked for it. |
| Anything moving between spaces | | Only by sharing (below). The target space's personal-data modes apply, and its `wait.share` setting, off by default, makes shares wait for a person. |

Spaces are the only access boundary; there are no per-page or per-claim permissions.

## Authentication

- **Every request says who sent it,** with `Authorization: Bearer <value>`. The port takes a client's token, and the local socket also a sign-in's key. Without one, only `/v0/health` answers, on the port also [a device that asks to connect](#connecting-a-device), and on the socket also signing in and the first setup. No setting turns this off.
- **The limit:** whoever can run `docker exec` (or `kubectl exec`) in the container, or read the data folder, can read everything in it and can choose a new password. knowr doesn't guard against them. The socket's folder is open only to knowr's own user, so other containers that share the volume can't connect unless they run as that user.
- **No default credentials:** the first start makes an owner with no password. Until they choose one, no one can sign in.

### Users

A user is a person, in `/data/users.yaml`: an ID (`u_` and 12 random letters and digits) that never changes, a username, an Argon2id hash of their password, their role in each space, their default space, their priority in disputes, and whether they're an administrator.

- **Roles:** `reader` (ask and view), `contributor` (and tell and distill), `reviewer` (and decide: approve, reject, undo, settle, archive, defrag), and `manager` (and change the space's settings, rebuild its index, and erase sources). A space where a user has no role answers them as if it didn't exist. Each user is the `manager` of their own space and of their devices' ([04-store.md](04-store.md#whose-a-space-is)). That's worked out rather than stored, and no one else can have a role there.
- **By ID:** `users.yaml` and `clients.yaml` name a space by its ID ([04-store.md](04-store.md#spaces)), and so does every check. Renaming a space changes no one's access, and a new space with its old name gives no one any.
- **An administrator** manages users, models, spaces, the watchers, and knowr's own settings, and reads the access log. That gives them no role in a space.
- **Passwords** have 15 to 1,024 characters, and are hashed with Argon2id (64 MiB, 3 passes, 4 lanes). They're checked one at a time. After 5 wrong ones in a row for a username, each next try has to wait, twice as long each time, up to a minute. A username no one has takes as long to refuse.
- **The first setup:** `knowr setup`, run in the container, prints a link with a random one-time code, good for an hour, after the `#`, which browsers don't send to servers. The page trades it for a username and password of the owner's choice. Only the code's SHA-256 is kept, in `setup.json`. `--reset` does the same when the owner has a password already. `KNOWR_SETUP_CODE_FILE` names a file with a code to use instead, such as a mounted secret, which works until someone uses it, and is ignored once the owner can sign in.
- **Signing in** trades a username and password for a random key, `knowrs_` and 52 base32 characters. knowr keeps its SHA-256, whose it is, and when it ends, in `sign-ins.json` (mode 0600). It lasts through restarts, until its time runs out, that browser or terminal signs out, the user signs out everywhere or changes their password (only the browser that changed it stays signed in), or they're removed.
- **A browser** keeps its key in local storage and sends it as a bearer token, for `web_ui.sign_in_lasts` (30 days by default). It uses no cookies, which a browser would also send to other ports on the same host.
- **A terminal** keeps its key in `~/.config/knowr/sign-in` on the host (mode 0600), for `cli.sign_in_lasts` (an hour by default). Any program that runs as the same person can use it in that time.

### Clients

A client is a program that connects, in `/data/clients.yaml`: an ID (`c_` and 12 random letters and digits) that never changes, a name, a type, the agent it is (`agent`, by its preset's name), when that's known, the user it belongs to, its permissions in each space, its token's SHA-256, when it was added and last used, and when it expires, if it does.

- **What a request may do** is what its client was given, what the client's type can ever have, what its device gets, and what its user may do in that space. All of these are checked on each request, so a change to any of them applies at once.
- **Its permissions in each space:** `spaces` has the `permissions` it was given in each space that's set, and `every_space` those in every other, new ones too. When `every_space` changes, each space the client could have by then is set to what it has there, so only new ones change. A client on a device has only the spaces that the device gets (`devices.yaml`), and an `automation` only the ones in `spaces`. One with no permissions in a space doesn't have it. To a client, a space it doesn't have is one that doesn't exist, in every answer, error, and count.

| Type | Can have | Given by default | |
|---|---|---|---|
| `agent` | ask, tell, distill, rules | ask, tell | `rules` lets what it tells knowr, and what its memory files say, be a standing rule ([09-review.md](09-review.md#who-sets-rules)). Its user needs to be able to tell |
| `automation` | ask, tell | ask | Always expires |
| `vacuum` | vacuum | vacuum | Its user needs to be able to tell |
| `distill` | distill | distill | Belongs to no user, so only an administrator can add it. It can have every space there is, or those it's given |
| `copy` | copy | copy | For a knowr on another device, which fetches copies of the client's spaces ([15-copies.md](15-copies.md)). Its user needs to be able to ask |

- **No client administers.** The routes under `/v0/admin/` answer only a user who signed in, and only over the socket.
- **Tokens** are `knowr_` followed by 52 base32 characters (32 random bytes from the operating system). The prefix lets secret scanners, knowr's own included, catch a leaked one. knowr shows a token once, never logs it, and compares hashes in constant time. A random 256-bit value needs no slow password hash.
- **Names** are unique among a user's clients. `knowr connect` uses what the agent calls itself, then the device's name if it's another one than knowr runs on, and adds a number if that's taken.
- **Adding and changing:** `knowr client add|set|regenerate|remove`, or the Clients tab of the web UI's Configuration page. A user manages their own clients, and an administrator everyone's. No one can give a client more than its user may do.
- **Unused:** a client that isn't used for 90 days stops working until it gets a new token.
- **How much it can add:** 20 MB at once, and as much again over each hour, counted in bytes of its `tell`, `batch`, and `distill` requests. More gets 429, with the seconds to wait in `Retry-After`. Asking never counts, and nor does what a person who signed in adds. The vacuum sends the rest later by itself. The counts start over when knowr restarts.
- **knowr's own parts:** the vacuum and the distill watcher each have a client of their own. The MCP server that knowr starts gets a token made at each start and kept only in memory. It can read what every caller can, such as the instructions, and passes on each agent's own token for the rest.
- **By hand:** knowr reads both files again whenever they change, so an edit takes effect at once.
- **Bootstrap without exec:** `knowr client generate`, run in any copy of the image, prints a new random token without adding a client. Mount it as a file, and set `KNOWR_BOOTSTRAP_TOKEN_FILE`. On start, knowr gives it to an agent named `bootstrap` that belongs to the owner, in the owner's default space, in place of the token it had, so changing the secret and restarting rotates it. A file that's missing or doesn't hold a token stops the start.
- **`tokens.yaml` and `members.yaml`:** a data folder that has these and no `users.yaml` is brought over at the start. Each token becomes an agent with the same token: ask for `read`, and ask, tell, and distill for `write`. A member, or the part of a token's name before its first dot, becomes a user with no password. The rest belong to the owner. A token whose spaces are all gone is left out. The old files stay, and aren't read again. A remote vacuum needs a new client of type `vacuum`.

### Devices

A device is a laptop, a server, or anything else that a user's agents and vacuums run on, in `/data/devices.yaml` (mode 0600): an ID (`d_` and 12 random letters and digits) that never changes, a name, the user it belongs to, when it was added, its own space, the other spaces it gets and its permissions in each, the clients on it, and its public folders. The same file names the space that's each user's own.

- **What it can do:** `permissions` in each space it gets: `ask`, `tell`, or both (`knowr device set DEVICE --space S [--allow PERMISSION]...`, `ask` without one, and `--no-space S`). In its own space, it always has both. Its user picks from the spaces they have a role in. Another device's own space can't be one of them.
- **What a client on it can do** in a space is what both have there. `view` and `copy` need the device's `ask`, `rules` and `vacuum` need its `tell`, and `distill`, which also shows what was told there, needs both. A user's role is needed for the same ones.
- **A client on it** has the spaces it gets, with the permissions the client was given in each (`knowr client set`). A space that the device gets later is a new one to the client, unless it was set for it before.
- **Its public folders** (`public_folders`) are those whose files other people can read (`knowr device set DEVICE --public-folder FOLDER`, `--no-public-folder FOLDER`), such as a public repository's. Each is a whole path, with `~` for a home folder. Paths are compared without regard to capitals or to how an accent is written, since not every system tells those apart. In a session in one, or in a folder inside it, the hooks bring only what belongs there ([10-ask.md](10-ask.md#the-sessions-project)).
- **A new device** gets `ask` in its user's space, and what its first client can do in the spaces named with it. A device that's there already has to have a space before a client on it can.

- **Which one a client is on:** each `agent` and `vacuum` is on one of its user's devices, named when the client is added (`--device`), which adds the device if it's new. With no name, it's the one that knowr runs on (`here`), which belongs to the owner, or for anyone else, one with their username. An `automation` or a `distill` isn't on any.
- **Names** are unique among a user's devices, and are written as a space's name is. `knowr device rename` changes one, and nothing else.
- **knowr's own device** gets its name from `KNOWR_DEVICE` when it has none yet. When its user makes a `user` space, it has `ask` and `tell` there from the start. It can't be removed.
- **On a source:** the envelope's `device_id` is the device of the client that sent it ([06-sources.md](06-sources.md)). A collected file belongs to the device it's on ([11-vacuum.md](11-vacuum.md)).
- **Removing:** `knowr device remove` removes the device's clients too. Its entry stays, with `removed` and its own space, so what it sent still has a name, shown as `NAME (removed)`, and another device can take the name. Removing a user removes their devices.
- **From before devices:** at the start, a client that's on no device goes on its user's device with the name of the computer it was added for (`computer` in `clients.yaml`, which isn't used otherwise), or with none, on the one above. The first time, if knowr's own has no name and all of the owner's clients were on one computer, that's the one.
- **From before devices had spaces:** the owner's default space becomes the own space of the device that knowr runs on. If a client on another of the owner's devices has it too, it becomes the owner's own space instead, and if anyone else has a role in it, it's shared. Every other space is shared, for the devices whose clients had it, with what those could do there. A client that had fewer than its device keeps only those. So no device gets a space that nothing on it had.

### Connecting a device

A device can ask for its tokens, in place of someone copying them. It shows a device setup code, and someone signed in enters it in the web UI or with `knowr device approve CODE`, on the computer that knowr runs on. It follows the device flow of [RFC 8628](https://www.rfc-editor.org/rfc/rfc8628.txt).

- **A request** (`POST /v0/connect`, on the port, with no token) names the device and up to 8 clients: agents that knowr knows, by name, a vacuum, and a knowr of its own, which gets [copies](15-copies.md#links). It can't name a space or a permission, and one that does is refused. It gets a device setup code to show and a secret to keep.
- **The device setup code** has 8 letters that spell no word, works once, and lasts 10 minutes. After 5 wrong ones, that user waits, as after wrong passwords.
- **Only someone signed in can approve,** and the device is theirs. They see the name it gives itself, which they can change, what it asks to connect, and what it could do. An approval says which device they saw, so if another has the name by then, it's refused. The name of the device that knowr runs on is refused, since nothing else can be that one. Nothing lists the requests that wait: `GET requests` only counts them.
- **A new device** gets its own space, and `ask` in its user's. **One they have already,** by its name, keeps what it has. A new client has what its type gets when it's added. More is given afterwards.
- **A client that's there already,** with the same agent and name on that device, keeps its ID and its permissions in each space, and gets a new token.
- **Nothing is made until the device picks up its tokens** (`POST /v0/connect/tokens` with its secret), once: the device, its space, its clients, and their tokens. One that never does leaves nothing, and until then, a client that's replaced keeps its old token.
- **Limits:** 20 requests wait at once. A request is at most 4 KiB, and has 5 seconds to arrive. They're kept only in memory, so a restart ends them.
- **The access log** has each request, approval, refusal, and pickup, with the device's name, and never a device setup code, a secret, or a token.

## Where tokens are kept

- **Agents:** in `~/.config/knowr/<agent>` on the host (mode 0600, in a folder with mode 0700), as the header to send. The hooks have `curl` read it from there, and Claude Code's `headersHelper` runs a command that prints it as JSON. Codex, agy, and Copilot CLI have no such command, so they keep a copy in their own settings file, which only its owner can read. Claude Desktop starts the MCP server with it, as `KNOWR_TOKEN`.
- **The watchers and `knowr-chat`:** in the same folder, named after the container. A watcher mounts it read-only, with `KNOWR_TOKEN_FILE`.
- **Never** in a command line, a log, or a container's environment as Docker shows it.

## Health reports

The watchers and MCP sessions tell the service how they're doing over the local socket, and each reads its own container's CPU and memory. A client can report only as the part its type is, and an administrator who signed in, as any, since they can run a watcher by hand. No part of knowr uses the Docker socket. Reports name models, folders, clients, and changes, and never carry a source's or a claim's text or a token. Disconnecting an MCP session ends it, and its client can connect again; removing the client keeps it out.

## Transport

- knowr serves plain HTTP. Publish it on loopback only (`-p 127.0.0.1:8765:8765`); without the address, Docker publishes it on every interface, the LAN included.
- Anything beyond loopback goes through a TLS 1.3 proxy using hybrid post-quantum key exchange (X25519MLKEM768).
- knowr checks `Host` and `Origin` on every request and rejects browser origins and unexpected hosts. That blocks DNS rebinding before the token check runs. `Host` must be `localhost`, `127.0.0.1`, or `[::1]`, with any port, or a name listed in `KNOWR_ALLOWED_HOSTS` (comma-separated, for a proxy that keeps its own host name). Any request with an `Origin` header is refused.
- The web UI's port accepts only `localhost`, `127.0.0.1`, or `[::1]` as `Host`, and an `Origin` only if it's the page's own. Its content security policy allows scripts, styles, images, and requests only from itself, and no framing. It passes on only requests to browse, add, review, undo, settle disputes, archive or bring back claims and pages, erase a source, change a page's keywords, read health and how to connect an agent, add, change, and remove clients, regenerate a client's token, change a password, sign out, pause, resume, or restart a watcher, have a model try a change again, start a defrag, reindex for search, read and change settings, models, and the vacuum's folders, restart knowr, and disconnect an MCP session. Creating spaces, managing users, and rebuilding an index aren't reachable through it.
- **What the web UI can configure:** a fixed list in the service, the same for every caller of those routes ([04-store.md](04-store.md#changing-settings)). A change that loosens a check is refused until it's sent again with `confirm`, and so is adding or changing a model, or turning on search, when that sends text or a key to another address. Choosing a model that's already in `models.yaml`, and reindexing, aren't refused; the page asks first. It never returns a key, names a key file only if it's in the data folder and ends in `.key` (never `runner.key`), and can't add a model that runs a program. A folder added for the vacuum is mounted only when someone runs `knowr-vacuum` on the host. The confirmation is for the person at the page: a sign-in's key can send it too, so a key is worth as much as its user.

## Models

- A model in `models.yaml` gets each worksheet it distills: the sources and the claims chosen as context. A defrag's and a check's worksheets have claims from any page, and an outline of every page ([13-index-lint.md](13-index-lint.md#defrag)). A URL on another computer sends them there, so local models are the default, and the example in docs/distill.md uses one.
- API keys come only from an environment variable that `api_key_env` names or a file that `api_key_file` names, never from `models.yaml` itself. Errors and `knowr model list` never show a key.
- URLs with credentials in them are refused.
- Models that distill run only when someone runs `knowr distill --model`, or in the `knowr-distill` container, never inside the service. That container sees only knowr's socket, `models.yaml`, and the key files of the models in it, all read-only, and `failed-runs`, where it saves failed runs for their owner only, and takes keys only from files ([02-deploy.md](02-deploy.md#unattended-distilling-opt-in)). `daily_limit` caps what it spends on a model that costs money or quota. A hosted model is sent only the spaces an administrator picked for it ([04-store.md](04-store.md#models)).
- A search model in `models.yaml` is called by the service. It gets every claim, with its page's title and headings, and every query searched by meaning, so one on another computer gets the whole space's claims. The built-in one runs in the container and sends nothing.
- **The host runner** (`scripts/knowr-runner`) lets a model be a CLI on the host, such as `claude -p`. It listens on loopback only and refuses any other address. It needs a key, which it makes on first start as `runner.key` in the data folder, or in the file its config names (mode 0600, refused if others can read it). It runs only the commands built into it or in its own config, `~/.config/knowr/runner.yaml`, which no container can write: a request names an adapter and a model and carries the prompt, and can't add arguments or pick a program. A model name is only letters, digits, and `.:/_-`, and can't start with `-`, so it can't become an option; an adapter's `models` limits which ones knowr can ask for. Each command runs in an empty temporary folder, one at a time, with a timeout and limits on the request and the answer. Its log has one line per request, never the prompt or the key.

## Storage

Encryption at rest is the storage layer's job: FileVault, LUKS, or an encrypted cloud volume. knowr doesn't encrypt inside the app.

## Teams

Unstable: users other than the owner, roles, priorities, sharing, and team spaces may change without notice ([09-review.md](09-review.md#approval-rules)).

- **Users:** `knowr user add|set|remove|list`, for an administrator. Removing a user removes their clients and sign-ins. What their agents added stays, attributed to them.
- **Who sent it:** a source's envelope has the IDs of its user and its client.
- **Priority:** a user's `priority` is from -1000 to 1000 (default 0). In a dispute, each user behind a side adds their priority plus 1 to its support ([09-review.md](09-review.md#resolving-on-its-own)).
- **Undo:** `knowr undo --user NAME --since 7d` undoes, newest first, each change applied in the window whose sources all came from that user.

## Personal data

A deterministic check finds likely personal data: email addresses, phone numbers, IP addresses (but loopback, unspecified, and documentation ranges), home paths such as `/Users/<name>` and `/home/<name>`, and hostnames ending in `.local`. It catches likely leaks into a shared space; it can't show there are none.
- **At intake,** it checks each source and its note, and the space's `personal_data` mode for the kind decides, so nothing it catches is stored as sent ([09-review.md](09-review.md)):
  - `redact`: the value becomes a marker naming its kind, such as `[redacted email address]`, and the envelope lists the kinds redacted. The default in a team space.
  - `approve`: the tell is refused (422, reason `personal_data`, with each kind and line) until it's sent again with `confirm_personal_data`, which an agent sets only after the person it's about agrees. A vacuumed source has no one to ask, so it's redacted. The envelope lists the kinds confirmed.
  - `allow`: stored as sent. The default in a personal space.
  - Lint, defrag, and check sources only name what's already in the space and aren't checked.
- **In a share,** it runs where the share starts, before anything is sent; a share the person confirms is sent with `confirm_personal_data`.

## Sharing between spaces

- A share is a `tell` on channel `share` into the target space, with only the text the person chose: claims' current text, or text they wrote. The raw source never travels.
- The target can be a space on the same instance or on another, reached over HTTPS with the token of a client there that may tell.
- At the target, a share is a source like any other: the target's `personal_data` modes apply, and the `wait.share` setting, off by default, makes every share wait for review.

## Limits

- An agent with two spaces can copy between them, and knowr can't prevent it. The boundary is which spaces each device gets, and whether it can `tell` there.
- Whoever administers an instance can set a user's password and add a client for them, so they can read every space on it. What an administrator shouldn't see belongs on another instance.
- On the owner's own computer, a program that runs as the owner can use Docker and read `~/.config/knowr`, so review there guards against mistakes, not against such a program. No agent can review through knowr with its own token.
- Nothing waits for a person by default, except rules from a project's own files that would reach other projects and merged claims that leave out words, so a source from a client that may tell can add, replace, or remove claims in its spaces without review, including the claims on `policy` pages, which start every session. Each source records its user and client, and `knowr recent` and `knowr undo` are the controls ([09-review.md](09-review.md)).
- Logs record users, clients, request types, and decisions, never passwords, tokens, or source text. The debug log, off by default, also has questions and answers, and an answer quotes claims and sources ([12-interfaces.md](12-interfaces.md#access-log)).
- The access log says which claims and pages each client used, and when. Whoever can read the data folder can read it. The users and the clients' IDs in it are checked. A program's own name, its version, and its session are what it says.
