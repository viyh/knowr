# M5b plan: teams

Drafted 2026-12-17; the decisions below are open. Where this plan and the spec differ, the spec wins, and the difference is a bug in one of them. M5a (adoption) is in [m5.md](m5.md).

## Goal

- **A team shares a space** that only its members' tokens can read, and each member's agents use it alongside their own personal space.
- **Moving knowledge from a personal space to a team space is deliberate,** and a check catches personal data on its way in.
- **It stays hands-off:** the team space keeps its own best version of the truth the way a personal space does, and only what an agent can't settle waits for a person.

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

- **A deterministic check** looks for email addresses, phone numbers, IP addresses, home paths such as `/Users/<name>`, and hostnames ending in `.local`, in the input and in the claims a digest would add.
- **Hold `personal_data`:** off in a personal space, on in a team space. A held proposal's reasons name the kinds found, never the values.
- **`personal_data.allow`** in the policy lists patterns that don't count, such as the team's own email domain or its servers' addresses, so a team space with legitimate addresses doesn't pile up holds.

### Sharing

- **`knowr share --to SPACE [--from SPACE] (CLAIM... | --text TEXT)`** sends chosen text, never the source input, as a `tell` on channel `share`. Shared claims go as their text only.
- **Across instances:** `--url URL` sends it to a team instance's API with a token from `KNOWR_SHARE_TOKEN`.
- **Before it leaves,** the same personal-data check runs where the share starts, and an interactive share shows what it found and asks before sending; `--yes` skips the question.
- **At the target,** a share is input like any other: the personal-data hold catches what slipped through, and hold `share` (off by default) holds every share for review.

### Digests across spaces

- `knowr digest --model M --watch --every-space` digests pending proposals in every space, one at a time.

### Connecting

- `knowr connect CLIENT --url URL --member NAME` prints the setup for a team instance: a token named `NAME.CLIENT`, created by the team's administrator, kept in the Keychain, and an MCP server named `knowr-team`.

### Deployment

- **docs/teams.md:** a compose file with knowr and Caddy (TLS 1.3, X25519MLKEM768), `KNOWR_ALLOWED_HOSTS`, the bootstrap token from a mounted secret, creating member tokens, connecting, sharing, and backups.

### Team review

Not in the first draft; it needs a decision (below). Whichever way it goes:
- **No self-approval:** a member can't approve a proposal their own tokens sent.
- **The decision records who:** `Knowr-Decision: accepted by alice`.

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

**After the draft:** team review, once decided; a team instance mirrored to a git remote for backup and audit; the vacuum sending a project's memories to a team space.

## Decisions for you

1. **Team review.** The approved plan (m5.md, decision 4) picks branch protection on a git host. Having worked through it, I'd now pick **tokens with a `review` scope** instead:
   - **The git host:** knowr pushes held proposals as branches, people open and merge pull requests, and knowr takes what the host merged. knowr's own merges need a deploy key that can bypass branch protection, races between the two need replaying, a host merge has to be turned into reviewed claims, and reviewers see a Markdown diff instead of knowr's review screen. It also puts a private key in the instance and differs per host.
   - **A `review` scope:** the review endpoints, which today exist only on the socket, open on the port to tokens with that scope, with no self-approval. `knowr review --url` reviews a team instance from a member's machine. Tokens are already named identities, so this adds a capability, not an identity system.
   - Either way, a person who hands their credential to an agent lets the agent approve; the boundary is the same.
2. **Shares at the target:** spec 03 holds every share for review. With hands-off as the goal, I made hold `share` off by default and rely on the personal-data check. Keep?
3. **The personal-data check on what knowr already stores:** an input held for personal data is on the team instance already, in its proposal branch. Rejecting it doesn't remove it from git history yet; the one-time purge from M4 would.
4. **Which model digests a team space** is the team's choice, since it sees everything members send. Nothing in the draft picks one.

## Risks

- **A member's agent tells the team what belongs in the personal space.** The instructions per server and the personal-data hold reduce it; they can't stop an agent that holds both tokens from copying between them ([03-security.md](../spec/03-security.md), Limits).
- **False positives from the personal-data check** pile up holds in a team space whose knowledge is full of addresses. The allow list is the control, and the hold's reasons say what to allow.
- **The team instance is reachable beyond loopback.** TLS, the host allow list, tokens, and the Origin check are the controls; the draft turns none of them off.

## Spec changes this plan needs

- **01-scope.md:** M5b as described.
- **03-security.md:** members, the personal-data hold, and sharing across instances.
- **04-store.md:** `knowr space create`, team defaults.
- **09-policy-review.md:** holds `personal_data` and `share`, `personal_data.allow`.
- **12-interfaces.md:** `_`, instructions per token, `knowr share`, `token revoke --member`, `connect --url --member`, `digest --every-space`.
- **02-deploy.md:** the team deployment.
- **15-open-questions.md:** question 8 reopened with the recommendation above.
