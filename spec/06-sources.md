# Sources

Every source is stored byte-for-byte under `raw/YYYY/MM/` in its space, with a JSON envelope beside it.

- **Name:** `YYYY-MM-DD-<slug>-<h8>.<ext>`. The slug comes from the origin file name or the first line (lowercase `a-z0-9-`, at most 40 characters). `h8` is the first 8 hex characters of the content's SHA-256; more characters are used if two names would collide.
- **Line numbers** in citations count `\n`-separated lines of the raw file, starting at 1.

Envelope (`<name>.json`):

```json
{
  "schema": "knowr.envelope/0",
  "sha256": "3f9a2c1d...",
  "media_type": "text/markdown",
  "received_at": "2026-12-12T15:01:47-08:00",
  "channel": "mcp",
  "client": "claude-code 2.1.345",
  "user_id": "u_7k2m9x4q8w3n",
  "client_id": "c_4tq9m2x7h3wd",
  "device_id": "d_6hs3n8v2k5yf",
  "trust": "agent",
  "note": null,
  "origin": null
}
```

- **`channel`:** `mcp`, `api`, `cli`, `ui` (what a person adds in the web UI), `vacuum`, `share`, `lint` (`knowr lint --worksheet`, [13-index-lint.md](13-index-lint.md)), `defrag` ([13-index-lint.md](13-index-lint.md#defrag)), or `check` ([13-index-lint.md](13-index-lint.md#checks)).
- **`client`:** the MCP client's reported name and version, or the HTTP `User-Agent`.
- **`user_id`**, **`client_id`**, and **`device_id`:** whose source it is, the client that sent it, and the device that client is on, if it's on one ([03-security.md](03-security.md#authentication)). A source from a user who signed in has only `user_id`, and one knowr writes itself has none. An envelope may have `token` instead, the name of the token it came with, or null for one that came over the socket; its user is the part before the first dot, or else the owner.
- **`trust`:** comes from the channel's setting in the space's config, never from the request. The values are `user`, `agent`, and `imported`. Every channel maps to `agent` or `imported` except `ui`, which is `user` unless the config says otherwise.
- **`sets_rules`** (optional): whether what it says can be a standing rule ([09-review.md](09-review.md#who-sets-rules)), worked out when it arrives, never from the request. Each file from the vacuum has it, and one without it can. Any other source has it only when it's `true`.
- **`origin`:** set by the vacuum ([11-vacuum.md](11-vacuum.md)), and for a page that a device shares ([16-sharing.md](16-sharing.md#one-source-for-each-device)); null for `tell`.
- **`refers`** (optional): raw sources on main that the worksheet shows beside this one, for claims to cite. Only `lint` sources set it.
- **`personal_data`** (optional): the kinds redacted or confirmed at intake.
- **`redacted_from`** (optional): the source's SHA-256 before lines were redacted as secret.

## Intake

1. **Size:** at most 1 MB (1,000,000 bytes of UTF-8) per source, and 2,000 characters for its note.
2. **Personal data:** the space's `personal_data` mode decides whether it's kept, redacted, or refused ([03-security.md](03-security.md#personal-data)). Sources from `lint`, `defrag`, and `check` aren't checked.
3. **Secrets:** scanned before anything is written (below). If the scanner finds something, knowr stores nothing and returns an error naming the rule and the line, never the value.
4. **Idempotency:** a source whose SHA-256 matches an existing raw source in the space (applied, queued, or waiting) isn't stored again; `tell` returns the earlier receipt. A defrag's or a check's source always is. A file from the vacuum is compared with its own newest version, so a file changed back to an earlier text is stored again; an agent's file is also compared with every other source, and a person's file isn't, so the same text in two projects counts for both. Text told by someone who may set rules is compared only with sources that can set them. In a batch, this comes before the secret scan.
5. **Storing:** the source and its envelope are committed to a new change branch, and the source is indexed ([07-tell-distill.md](07-tell-distill.md)).

Logs and commit messages name a source by its hash and change, never by its path or content, since the path's slug comes from the source's first line.

## Secret scanning

- Every source, its note, and the text of every submitted operation go through one function: text in, findings out (rule ID and line). Findings never include the matched value, in responses or in logs.
- **Scanner:** Kingfisher's Python SDK (`kingfisher-secret-scanner`, Apache-2.0), running in knowr's process. It's pinned with knowr's other dependencies in uv's lockfile and uses its bundled rules (about 600) at their default confidence. knowr turns off its inline-ignore comments (`kingfisher:ignore`), since agents control the text being scanned.
- **Offline:** Kingfisher can also test a found secret against the provider's API. knowr never calls that, so no text leaves the container. The tests run the secret eval cases with networking off (`--network none`).
- **Extra rules:** knowr adds one rule of its own, `knowr.token`, for its `knowr_` tokens ([03-security.md](03-security.md)). A space's optional `.knowr/secrets.yaml` adds more:

  ```yaml
  rules:
    - id: acme.build-token
      name: Acme build token
      pattern: 'acme_bt_[A-Za-z0-9]{24}'
      keywords: [acme_bt_]
      confidence: medium
  allow:
    - 'acme_bt_0{24}'
  ```

  `rules` use Kingfisher's rule format. knowr rejects any rule with a `validation` field, writes the rest to a file in `/var/cache/knowr`, and passes that file to Kingfisher, which compiles and caches the rules there. `allow` holds regexes for values that aren't secrets: knowr checks each finding's matched text against them in memory, then drops the value.
- Scanners can't recognize most secrets written in prose ("the password is ..."). The distill prompt asks agents to skip those lines as `secret`, and knowr redacts them ([08-operations.md](08-operations.md)).
