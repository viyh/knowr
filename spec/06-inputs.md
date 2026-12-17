# Inputs

Every input is stored byte-for-byte under `raw/YYYY/MM/` in its space, with a JSON envelope beside it.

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
  "token": null,
  "trust": "agent",
  "note": null,
  "origin": null
}
```

- **`channel`:** `mcp`, `http`, `cli`, `vacuum`, or `lint` (`knowr lint --worksheet`, [13-index-lint.md](13-index-lint.md)).
- **`client`:** the MCP client's reported name and version, or the HTTP `User-Agent`.
- **`token`:** the name of the network token used, or null for local channels.
- **`trust`:** comes from the channel's setting in the space's config, never from the request. The values are `owner`, `agent`, and `imported`. In the MVP, every channel maps to `agent` or `imported`.
- **`origin`:** set by the vacuum ([11-vacuum.md](11-vacuum.md)); null for `tell`.
- **`refers`** (optional): raw inputs on main that the worksheet shows beside this one, for claims to cite. Only `lint` inputs set it.

## Intake

1. **Size:** at most 1 MB (1,000,000 bytes of UTF-8) per input in the MVP, and 2,000 characters for its note.
2. **Secrets:** scanned before anything is written (below). If the scanner finds something, knowr stores nothing and returns an error naming the rule and the line, never the value.
3. **Idempotency:** an input whose SHA-256 matches an existing raw input in the space (merged, pending, or held) isn't stored again; `tell` returns the earlier receipt.
4. **Storing:** the input and its envelope are committed to a new proposal branch, and the input is indexed ([07-tell-digest.md](07-tell-digest.md)).

Logs and commit messages name an input by its hash and proposal, never by its path or content, since the path's slug comes from the input's first line.

## Secret scanning

- Every input, its note, and the text of every submitted operation go through one function: text in, findings out (rule ID and line). Findings never include the matched value, in responses or in logs.
- **Scanner:** Kingfisher's Python SDK (`kingfisher-secret-scanner`, Apache-2.0), running in knowr's process. It's pinned with knowr's other dependencies in uv's lockfile and uses its bundled rules (about 600) at their default confidence. knowr turns off its inline-ignore comments (`kingfisher:ignore`), since agents control the text being scanned.
- **Offline:** Kingfisher can also test a found secret against the provider's API. knowr never calls that, so no text leaves the container. The M1 tests run the secret eval cases with networking off (`--network none`).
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
- **Replacing it:** setting `KNOWR_SCANNER` to an executable replaces Kingfisher. The executable reads text on stdin and writes findings (rule and line) as JSON to stdout.
- Scanners can't recognize most secrets written in prose ("the password is ..."). The interpretation guide asks agents to skip those lines as `secret`, and knowr redacts them ([08-operations.md](08-operations.md)).
