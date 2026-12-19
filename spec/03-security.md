# Security

knowr holds personal, private, and confidential context. Most instances will never change their defaults, so the defaults must be safe.

## Data classes

| Data | Where it lives | Control |
|---|---|---|
| Secrets (passwords, keys, tokens, recovery codes) | Nowhere | Intake rejects them. Lines the agent skips as `secret` are redacted. Operation text is scanned too ([06-inputs.md](06-inputs.md), [08-operations.md](08-operations.md)). |
| Personal | The owner's space | Only tokens granted that space can read it. |
| Group or confidential | That group's space (M5) | Only members' tokens can read it. |
| Anything moving between spaces | | Only by sharing (below), reviewed by the target space's reviewers. |

Spaces are the only access boundary; there are no per-page or per-claim permissions.

## Authentication

- **Local:** whoever can run `docker exec` (or `kubectl exec`) in the container administers the instance. Local clients (the CLI, stdio MCP, and the vacuum) talk over the Unix socket and need no secret. The socket's folder is open only to knowr's own user, so other containers that share the volume can't connect unless they run as that user. That's the same trust as owning the data directory, so it opens no new way in.
- **Network:** every HTTP and MCP request carries `Authorization: Bearer <token>`. There's no anonymous mode and no setting that turns authentication off.
- **No default credentials:** there's no admin password at all. Network tokens exist only after an administrator creates them, and each one is random.

## Tokens

- **Format:** `knowr_` followed by 52 base32 characters (32 random bytes from the operating system). The prefix lets secret scanners, knowr's own included, catch a leaked token.
- **Creating:** `knowr token create <name> --space <space> --scope read|write` prints the token once, to the terminal that ran it. Tokens are never logged.
- **Scopes:** `read` allows `ask`; `write` adds `tell` and `digest`. Administration (review, tokens, and spaces) is local only.
- **Storage:** `/data/tokens.yaml` keeps each token's SHA-256 hash with its name, spaces, scope, and creation date, and knowr compares hashes in constant time. Tokens are 256-bit random values, so a slow password hash such as Argon2id isn't needed.
- **Managing:** `knowr token list` shows names, members, spaces, scopes, and last use (recorded at most once an hour), never values. `knowr token revoke <name>` revokes one. knowr reads `tokens.yaml` again whenever it changes, so editing the file by hand takes effect at once.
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

## Model backends

- A backend in `models.yaml` gets each worksheet it digests: the inputs and the claims chosen as context. A URL beyond the Mac sends them off the machine, so local models are the default, and the example in docs/digesting.md uses one.
- API keys come only from an environment variable that `api_key_env` names or a file that `api_key_file` names, never from `models.yaml` itself. Errors and `knowr model list` never show a key.
- URLs with credentials in them are refused.
- Backends run only when someone runs `knowr digest --model`, or in the `knowr-digest` container, never inside the service. That container sees only knowr's socket, `models.yaml`, and the backend's key file, all read-only, and `failed-digests`, where it saves failed digests for their owner only, and takes keys only from files ([02-deploy.md](02-deploy.md#unattended-digests-opt-in)). `daily_limit` caps what it spends on a backend that costs money or quota.
- **The host runner** (`scripts/knowr-runner`) lets a backend be a CLI on the host, such as `claude -p`. It listens on loopback only and refuses any other address. It needs a key, which it makes on first start in the file its config names (mode 0600, refused if others can read it); `models.yaml` names that file in `api_key_file`. It runs only the commands in its own config, `~/.config/knowr/runner.yaml`, which no container can write: a request names a backend and carries the prompt, and can't add arguments or pick a program. Each command runs in an empty temporary folder, one at a time, with a timeout and limits on the request and the answer. Its log has one line per request, never the prompt or the key.

## Storage

Encryption at rest is the storage layer's job: FileVault, LUKS, or an encrypted cloud volume. knowr doesn't encrypt inside the app (decided 2026-12-12). Doing so would make the store unreadable as Markdown, add key management, and complicate deciding what a group can read.

## Members

- A member is a person; each of their clients gets its own token, named `member.client`, such as `alice.claude-code`. The part of a token's name before the first dot names its member, and a name with no dot is its own member.
- The envelope records the token's name, so each input says which member's agent sent it.
- `knowr token revoke --member <name>` revokes every token of a member. What their agents added stays, attributed to them.
- **Priority:** `/data/members.yaml` gives a member a `priority` from -1000 to 1000 (default 0); in a dispute, each member behind a side adds their priority plus 1 to its support ([09-policy-review.md](09-policy-review.md#resolving-on-its-own)). `knowr member list`, `knowr member set NAME --priority N`, and `knowr member remove NAME` manage it. Input sent with no token belongs to member `local`.
- **Undo:** `knowr revert --member NAME --since 7d` reverts, newest first, each proposal merged in the window whose inputs all came from that member.
- There are no passwords and no user records beyond `tokens.yaml` and `members.yaml`.

## Personal data

A deterministic check finds likely personal data: email addresses (but those at `example.com`, `.test`, and the other reserved names), phone numbers, IP addresses (but loopback, unspecified, and documentation ranges), home paths such as `/Users/<name>` and `/home/<name>`, and hostnames ending in `.local`. It catches likely leaks into a shared space; it can't show there are none.
- **At intake,** it checks each input and its note, and the space's `personal_data` mode for the kind decides, so nothing it catches is stored as sent ([09-policy-review.md](09-policy-review.md)):
  - `redact`: the value becomes a marker naming its kind, such as `[redacted email address]`, and the envelope lists the kinds redacted. The default in a team space.
  - `approve`: the tell is refused (422, reason `personal_data`, with each kind and line) until it's sent again with `confirm_personal_data`, which an agent sets only after the person it's about agrees. Vacuum input has no one to ask, so it's redacted. The envelope lists the kinds confirmed.
  - `allow`: stored as sent. The default in a personal space.
  - Lint inputs quote claims already in the space and aren't checked.
- **In a share,** it runs where the share starts, before anything is sent; a share the person confirms is sent with `confirm_personal_data`.

## Sharing between spaces (M5)

- A share is a `tell` on channel `share` into the target space, with only the text the person chose: claims' current text, or text they wrote. The source input never travels.
- The target can be a space on the same instance or on another, reached over HTTPS with a token the target's administrator made.
- At the target, a share is input like any other: the target's `personal_data` modes apply, and the `share` hold, off by default, holds every share for review.

## Limits

- An agent holding tokens for two spaces can copy between them, and knowr can't prevent it. The boundary is which tokens each client gets, so keep work and personal context on separate instances.
- Review through the local CLI is friction, not a boundary: anything with local access is an administrator. Team mode moves review to separate identities (M5).
- Logs record token names, request types, and decisions, never token values or input text.
