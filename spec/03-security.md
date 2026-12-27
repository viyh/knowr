# Security

knowr holds personal, private, and confidential context. Most instances will never change their defaults, so the defaults must be safe.

## Data classes

| Data | Where it lives | Control |
|---|---|---|
| Secrets (passwords, keys, tokens, recovery codes) | Nowhere | Intake rejects them. Lines the agent skips as `secret` are redacted. Operation text is scanned too ([06-sources.md](06-sources.md), [08-operations.md](08-operations.md)). |
| Personal | The owner's space | Only tokens granted that space can read it. |
| Group or confidential | That group's space | Only members' tokens can read it. |
| Anything moving between spaces | | Only by sharing (below). The target space's personal-data modes apply, and its `wait.share` setting, off by default, makes shares wait for a person. |

Spaces are the only access boundary; there are no per-page or per-claim permissions.

## Authentication

- **Local:** whoever can run `docker exec` (or `kubectl exec`) in the container administers the instance. Local clients (the CLI, stdio MCP, and the vacuum) talk over the Unix socket and need no secret. The socket's folder is open only to knowr's own user, so other containers that share the volume can't connect unless they run as that user. That's the same trust as owning the data directory, so it opens no new way in.
- **Network:** every HTTP and MCP request carries `Authorization: Bearer <token>`. There's no anonymous mode and no setting that turns authentication off.
- **No default credentials:** there's no admin password at all. Network tokens exist only after an administrator creates them, and each one is random.
- **Web UI:** a browser signs in with a link from `knowr ui`, so signing in takes the same access as local administration. The link carries a random one-time code, good for 10 minutes, after the `#`, which browsers don't send to servers. The page trades it for a session key, kept in the browser's local storage and sent as a bearer token; knowr keeps only the key's SHA-256 and when it ends, in `sessions.json` in the data folder (mode 0600). It uses no cookies, which a browser would also send to other ports on the same host. A session lasts `web_ui.sign_in_lasts` in `/data/config.yaml` (30 days by default, counted from the sign-in, so a change doesn't move the end of one that's open), through restarts, or until that browser signs out or any browser signs all of them out. A signed-in browser can revoke a network token, but it can't create or list them, or see their values.
- **Health reports:** the watchers and MCP sessions tell the service how they're doing over the local socket, and each reads its own container's CPU and memory. No part of knowr uses the Docker socket. Reports name models, folders, clients, and changes, and never carry a source's or a claim's text or a token's value. Disconnecting an MCP session over the local socket ends it but doesn't block its client, which needs no token.

## Tokens

- **Format:** `knowr_` followed by 52 base32 characters (32 random bytes from the operating system). The prefix lets secret scanners, knowr's own included, catch a leaked token.
- **Creating:** `knowr token create <name> --space <space> --scope read|write` prints the token once, to the terminal that ran it. Tokens are never logged.
- **Scopes:** `read` allows `ask`; `write` adds `tell` and `distill`. Administration (review, tokens, and spaces) is local only.
- **Storage:** `/data/tokens.yaml` keeps each token's SHA-256 hash with its name, spaces, scope, and creation date, and knowr compares hashes in constant time. Tokens are 256-bit random values, so a slow password hash such as Argon2id isn't needed.
- **Managing:** `knowr token list` shows names, members, spaces, scopes, and last use, from the access log ([12-interfaces.md](12-interfaces.md#access-log)), never values. `knowr token revoke <name>` revokes one. knowr reads `tokens.yaml` again whenever it changes, so editing the file by hand takes effect at once.
- **Bootstrap without exec:** `knowr token generate`, run in any copy of the image, prints a new random token without registering it. Store it in a secret manager, mount it as a file, and set `KNOWR_BOOTSTRAP_TOKEN_FILE`. On start, knowr registers its hash as a `write` token named `bootstrap` for the default space, replacing the previous one, so changing the secret and restarting rotates it. Revoking `bootstrap` lasts only until the next start while the variable is set. A file that's missing or doesn't hold a token stops the start.

## Delivering tokens to clients

Tokens never go in command lines, config files, or logs. Each client reads its token from a secret store:
- **Claude Code over HTTP:** a `headersHelper` command reads the token from the macOS Keychain and prints the headers as a JSON object, `{"Authorization": "Bearer ..."}`. Claude Code runs it at each connection and again after a 401 or 403, and caches nothing in its config. Alternatively, `${KNOWR_TOKEN}` in `headers` expands from the environment, which keeps the token in the shell's environment.
- **Containers:** `KNOWR_TOKEN_FILE` points at a Docker or Kubernetes secret.
- **Scripts:** the macOS Keychain (`security find-generic-password -w`) or the platform's equivalent.

Local clients need none of this.

## Transport

- knowr serves plain HTTP. Publish it on loopback only (`-p 127.0.0.1:8765:8765`); without the address, Docker publishes it on every interface, the LAN included.
- Anything beyond loopback goes through a TLS 1.3 proxy using hybrid post-quantum key exchange (X25519MLKEM768).
- knowr checks `Host` and `Origin` on every request and rejects browser origins and unexpected hosts. That blocks DNS rebinding before the token check runs. `Host` must be `localhost`, `127.0.0.1`, or `[::1]`, with any port, or a name listed in `KNOWR_ALLOWED_HOSTS` (comma-separated, for a proxy that keeps its own host name). Any request with an `Origin` header is refused.
- The web UI's port accepts only `localhost`, `127.0.0.1`, or `[::1]` as `Host`, and an `Origin` only if it's the page's own. Its content security policy allows scripts, styles, images, and requests only from itself, and no framing. It passes on only requests to browse, add, review, undo, settle disputes, archive or bring back claims and pages, erase a source, change a page's keywords, read health and how to connect an agent, pause, resume, or restart a watcher, have a model try a change again, start a defrag, reindex for search, read and change settings, models, and the vacuum's folders, restart knowr, disconnect an MCP session, and revoke a token. Creating or listing tokens, creating spaces, managing members, and rebuilding an index aren't reachable through it.
- **What the web UI can configure:** a fixed list in the service, the same for every caller of those routes ([04-store.md](04-store.md#changing-settings)). A change that loosens a check is refused until it's sent again with `confirm`, and so is adding or changing a model, or turning on search, when that sends text or a key to another address. Choosing a model that's already in `models.yaml`, and reindexing, aren't refused; the page asks first. It never returns a key, names a key file only if it's in the data folder and ends in `.key` (never `runner.key`), and can't add a model that runs a program. A folder added for the vacuum is mounted only when someone runs `knowr-vacuum` on the host. The confirmation is for the person at the page: a session key can send it too, so a session is worth as much as local administration.

## Model backends

- A backend in `models.yaml` gets each worksheet it distills: the sources and the claims chosen as context. A defrag's and a check's worksheets have claims from any page, and an outline of every page ([13-index-lint.md](13-index-lint.md#defrag)). A URL on another computer sends them there, so local models are the default, and the example in docs/distill.md uses one.
- API keys come only from an environment variable that `api_key_env` names or a file that `api_key_file` names, never from `models.yaml` itself. Errors and `knowr model list` never show a key.
- URLs with credentials in them are refused.
- Backends that distill run only when someone runs `knowr distill --model`, or in the `knowr-distill` container, never inside the service. That container sees only knowr's socket, `models.yaml`, and the key files of the models in it, all read-only, and `failed-runs`, where it saves failed runs for their owner only, and takes keys only from files ([02-deploy.md](02-deploy.md#unattended-distilling-opt-in)). `daily_limit` caps what it spends on a backend that costs money or quota.
- A search model in `models.yaml` is called by the service. It gets every claim, with its page's title and headings, and every query searched by meaning, so one on another computer gets the whole space's claims. The built-in one runs in the container and sends nothing.
- **The host runner** (`scripts/knowr-runner`) lets a backend be a CLI on the host, such as `claude -p`. It listens on loopback only and refuses any other address. It needs a key, which it makes on first start as `runner.key` in the data folder, or in the file its config names (mode 0600, refused if others can read it). It runs only the commands built into it or in its own config, `~/.config/knowr/runner.yaml`, which no container can write: a request names an adapter and a model and carries the prompt, and can't add arguments or pick a program. A model name is only letters, digits, and `.:/_-`, and can't start with `-`, so it can't become an option; an adapter's `models` limits which ones knowr can ask for. Each command runs in an empty temporary folder, one at a time, with a timeout and limits on the request and the answer. Its log has one line per request, never the prompt or the key.

## Storage

Encryption at rest is the storage layer's job: FileVault, LUKS, or an encrypted cloud volume. knowr doesn't encrypt inside the app.

## Members

Unstable: members, priorities, sharing, and team spaces may change without notice ([09-review.md](09-review.md#approval-rules)).

- A member is a person; each of their clients gets its own token, named `member.client-computer`, such as `alice.claude-code-laptop`. The part of a token's name before the first dot names its member. A token with no dot, such as the `claude-code` that `knowr connect --http` makes, belongs to the instance's owner, member `local`, like a source sent with no token.
- The envelope records the token's name, so each source says which member's agent sent it.
- `knowr token revoke --member <name>` revokes every token of a member. What their agents added stays, attributed to them.
- **Priority:** `/data/members.yaml` gives a member a `priority` from -1000 to 1000 (default 0); in a dispute, each member behind a side adds their priority plus 1 to its support ([09-review.md](09-review.md#resolving-on-its-own)). `knowr member list`, `knowr member set NAME --priority N`, and `knowr member remove NAME` manage it.
- **Undo:** `knowr undo --member NAME --since 7d` undoes, newest first, each change applied in the window whose sources all came from that member.
- There are no passwords and no user records beyond `tokens.yaml` and `members.yaml`.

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
- The target can be a space on the same instance or on another, reached over HTTPS with a token the target's administrator made.
- At the target, a share is a source like any other: the target's `personal_data` modes apply, and the `wait.share` setting, off by default, makes every share wait for review.

## Limits

- An agent holding tokens for two spaces can copy between them, and knowr can't prevent it. The boundary is which tokens each client gets, so keep work and personal context on separate instances.
- Review in the CLI or the web UI is friction, not a boundary: anything with local access is an administrator, and can print a sign-in link too. There's no review by separate identities.
- Nothing waits for a person by default, except rules from a project's own files that would reach other projects and merged claims that leave out words, so a source from a `write` token can add, replace, or remove claims in its spaces without review, including the claims on `policy` pages, which start every session. Each source records its token, and `knowr recent` and `knowr undo` are the controls ([09-review.md](09-review.md)).
- Logs record token names, request types, and decisions, never token values or source text. The debug log, off by default, also has questions and answers, and an answer quotes claims and sources ([12-interfaces.md](12-interfaces.md#access-log)).
- The access log says which claims and pages each client used, and when. Whoever can read the data folder can read it. The names and sessions in it are what clients say; only the token is checked, so in a client's ID, only what follows the `@` is.
