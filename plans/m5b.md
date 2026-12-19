# M5b plan: teams

Drafted 2026-12-17; decisions made 2026-12-18 (below). Where this plan and the spec differ, the spec wins, and the difference is a bug in one of them. M5a (adoption) is in [m5.md](m5.md).

## Goal

- **A team shares a space** that only its members' tokens can read, and each member's agents use it alongside their own personal space.
- **Moving knowledge from a personal space to a team space is deliberate,** and a check catches personal data on its way in.
- **It runs itself:** nothing waits for a person by default. Members are trusted; every case that used to wait resolves on its own, and attribution, `knowr recent`, and undo are the safety net. The same defaults apply in every space, personal ones included.

## Who runs what

- **Each member keeps a personal instance** on their own machine, as today. Personal context never leaves it except by a share.
- **The team runs one shared instance** on a host the team controls (a small VM, a NAS, a cluster), behind a TLS 1.3 proxy with X25519MLKEM768. It holds the team's spaces and runs its own digest watcher with a model the team agrees on.
- **A member's agent connects to both:** `knowr` (personal, local) and `knowr-team` (the team instance, over HTTP with that member's token). The two MCP servers keep their tools apart by name, and each server's instructions say what its spaces are for, so an agent tells each one what belongs there.
- **One instance can also hold a small group's space,** such as a household's, next to `me`. That's simpler to run, but whoever administers the instance can read every space on it, so it suits people who already share a machine.

### Considered and set aside

- **Each member's instance keeps a replica of the team space, synced through a git host.** No shared server, but every instance digests and merges on its own: two digests of the same news, competing supersedes, and claim IDs made in two places. A single writer per space keeps knowr's merge model as it is.

## Design choices

### Spaces

- **`knowr space create NAME [--description TEXT] [--team]`** makes a space: its git repo, config, and policy, as [04-store.md](../spec/04-store.md) lays out. `--team` writes a team policy: the personal-data hold on.
- A running service picks up a new space without a restart.

### Members

- **A member is a person; each of their clients gets its own token,** named `member.client`, such as `alice.claude-code`. The part before the first dot names the member. A token with no dot is its own member.
- Envelopes already record the token's name, so every input and claim says which member's agent sent it.
- **Offboarding:** `knowr token revoke --member alice` revokes every token of that member. What alice's agents added stays, attributed to her.
- No passwords and no user database: tokens stay the only credential, as [03-security.md](../spec/03-security.md) says.

### The default space

- **An agent shouldn't have to know space names.** API paths take `_` for the caller's default space: the token's only space, or `me` if it can read it; otherwise the request names a space. The local socket's default is `me`.
- MCP tools default to `_`, so the same agent config works against a personal instance and a team one.

### Instructions per token

- **Over HTTP, each connection's instructions list the spaces its token can read,** with each space's summary line, as stdio does for every space. The adapter asks the service for the instructions with the caller's token when a client initializes.

### Personal data

- **A deterministic check** looks for email addresses, phone numbers, IP addresses, home paths such as `/Users/<name>`, and hostnames ending in `.local`. It runs at intake, so nothing it catches is ever stored as sent.
- **Modes, per kind:** `personal_data.mode` sets the default and `personal_data.kinds` overrides it for `email`, `phone`, `ip`, `home_path`, or `local_name`.
  - `redact`: the value is replaced with a marker naming its kind, and the rest is stored. The default in a team space.
  - `approve`: the tell is refused, naming the kinds and lines, until the sender sends it again with `confirm_personal_data`. The sending member's agent asks them first. Input with nobody to ask, from the vacuum, is redacted.
  - `allow`: stored as sent. The default in a personal space.
- **`personal_data.allow`** lists patterns that don't count, such as the team's own email domain or its servers' addresses.

### Resolving on its own

Each case that used to wait for a person has an automatic outcome. `hold.<case>: true` makes it wait instead, until `hold_expires` (default `1d`), when it gets the outcome anyway.
- **Conflicts become disputes.** A claim that contradicts another is added next to it, marked as disputing it; `ask` shows both, with who said each and when.
  - **Weighted support settles it:** each side's support is the weight of the members behind it, each counted once, a member's weight being their `priority` in the instance's `members.yaml` (default 0) plus 1. A side wins once it's `disputes.lead` (default 1) ahead, when the dispute starts or as new sources back a side. A member already behind a side adds nothing, so no one settles their own dispute by telling knowr again. In a space with one member, support counts the places sources came from instead.
  - **Otherwise time does:** after `disputes.settle_after` (default `1d`), the side with more support wins, or on a tie the newer claim.
  - The losing claim is retracted, with a reason naming the winner.
- **A lower-priority member replacing a higher-priority member's claim:** `disputes.lower_priority` decides: `dispute` (the default), `replace`, or `note` (the change is left out, with a note).
- **Late facts:** `late_fact` decides: `history` (the default) keeps the older fact as a past version that ended when the current claim began, and the current claim stays; `dispute` treats it as a dispute.
- **Lines that read as instructions** are skipped as before and the rest merges with a note.
- **Undo by member:** `knowr revert --member NAME --since 7d` reverts what that member's agents merged in the window, newest first.

### Sharing

- **`knowr share --to SPACE [--from SPACE] (CLAIM... | --text TEXT)`** sends chosen text, never the source input, as a `tell` on channel `share`. Shared claims go as their text only.
- **Across instances:** `--url URL` sends it to a team instance's API with a token from `KNOWR_SHARE_TOKEN`.
- **Before it leaves,** the same personal-data check runs where the share starts, and an interactive share shows what it found and asks before sending; `--yes` skips the question.
- **At the target,** a share is input like any other: the target's personal-data modes apply, and hold `share` (off by default) makes shares wait.

### Digests across spaces

- `knowr digest --model M --watch --every-space` digests pending proposals in every space, one at a time.

### Connecting

- `knowr connect CLIENT --url URL --member NAME` prints the setup for a team instance: a token named `NAME.CLIENT`, created by the team's administrator, kept in the Keychain, and an MCP server named `knowr-team`.

### Deployment

- **docs/teams.md:** a compose file with knowr and Caddy (TLS 1.3, X25519MLKEM768), `KNOWR_ALLOWED_HOSTS`, the bootstrap token from a mounted secret, creating member tokens, connecting, sharing, and backups.

### Team review

None by default. A space that wants people to approve changes turns holds on, and `hold_expires` keeps them from piling up. Review by separate identities over the network (a `review` token scope, with no self-approval) waits until a team asks for it. Review through a git host is set aside.

## Steps

Each step ends with something that runs and has tests, run in Docker through `scripts/dev`.

1. **Spaces:** `knowr space create`, the admin route, team defaults, and pickup without a restart.
2. **Members and the default space:** `member.client` tokens, `token list` showing members, `token revoke --member`, `_` in API paths, MCP tools defaulting to it.
3. **Instructions per token** over HTTP.
4. **Personal data:** the check, the hold, and the allow list.
5. **Sharing:** `knowr share` within an instance and to another.
6. **Digests across spaces:** `--every-space`.
7. **Connecting and deployment:** `knowr connect --url --member`, docs/teams.md, and spec updates.
8. **Acceptance:** a throwaway instance with a personal and a team space, two members' tokens, an agent telling each space over MCP, a share that passes, and one held for personal data.

9. **Resolving on its own:** the defaults and settings, `members.yaml` and priorities, personal-data modes at intake, late facts as history, disputes and how they settle, `hold_expires`, and `revert --member`.

**Later:** review by separate identities, if a team asks; agent feedback on claims (helpful or wrong) feeding ranking and retiring wrong claims; a team instance mirrored to a git remote; the vacuum sending a project's memories to a team space.

## Decisions (2026-12-18)

1. **Nothing waits for a person by default,** in any space. Review through a git host is set aside; review by separate identities only if a team asks.
2. **Personal data:** modes `redact`, `approve`, and `allow`, per kind; `redact` by default in team spaces.
3. **Conflicts:** disputed until member priority, a third source, or `disputes.settle_after` (default `1d`) settles them.
4. **Lower priority replacing higher:** `dispute` by default; `replace` and `note` selectable.
5. **Late facts:** `history` by default; `dispute` selectable.
6. **Instruction lines:** merge with a note by default; holding selectable.
7. **`hold_expires`:** `1d`.
8. **`revert --member`:** yes.
9. **The same defaults in every space.**
10. **Shares at the target** aren't held by default. **The team's digest model** is the team's choice.

## Risks

- **A member's agent tells the team what belongs in the personal space.** The instructions per server and the personal-data hold reduce it; they can't stop an agent that holds both tokens from copying between them ([03-security.md](../spec/03-security.md), Limits).
- **A wrong fact spreads with nothing to stop it** until someone notices. Attribution, undo by member, and member priority are the controls.
- **False positives from the personal-data check** redact values that weren't personal. The allow list and the per-kind modes are the controls, and the redaction marker names the kind.
- **The team instance is reachable beyond loopback.** TLS, the host allow list, tokens, and the Origin check are the controls; the draft turns none of them off.

## Spec changes this plan needs

- **01-scope.md:** M5b as described.
- **03-security.md:** members, the personal-data hold, and sharing across instances.
- **04-store.md:** `knowr space create`, team defaults.
- **09-policy-review.md:** holds `personal_data` and `share`, `personal_data.allow`.
- **12-interfaces.md:** `_`, instructions per token, `knowr share`, `token revoke --member`, `connect --url --member`, `digest --every-space`.
- **02-deploy.md:** the team deployment.
- **15-open-questions.md:** question 8 reopened with the recommendation above.
