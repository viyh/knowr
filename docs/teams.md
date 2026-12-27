# Teams

A team shares one knowr, on a host the team controls, and each member keeps their own knowr for personal context. A member's Claude Code or Codex uses both: their own as `knowr`, and the team's as `knowr-team`. Claude Desktop, agy, and Copilot CLI can't connect to a team's.

Teams are unstable: members, priorities, team spaces, sharing, the dispute settings other than `settle_after`, and the personal-data settings other than `mode` may change without notice.

Nothing waits for anyone to approve it, except rules from a [project's own files](vacuum.md#project-files) and merged claims that [leave out some of their words](defrag.md#whats-kept). Members are trusted: contradictions become disputes that settle on their own, and you see what applied with `knowr recent` and undo a mistake with `knowr undo`.

## Running the team's knowr

Run knowr and a TLS proxy on the team's host. This compose file uses Caddy, which gets a certificate for the name and speaks only TLS 1.3, with post-quantum key exchange first:

```yaml
services:
  knowr:
    image: viyh/knowr
    restart: unless-stopped
    volumes:
      - ./data:/data
    environment:
      KNOWR_ALLOWED_HOSTS: knowr.example.com
  caddy:
    image: caddy:2
    restart: unless-stopped
    ports:
      - "443:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data
volumes:
  caddy-data:
```

```
knowr.example.com {
    tls {
        protocols tls1.3
        curves x25519mlkem768 secp384r1
    }
    reverse_proxy knowr:8765
}
```

knowr's port stays inside the compose network; only Caddy is published. `KNOWR_ALLOWED_HOSTS` lets requests through that name the proxy's host.

## Making the team's space

```bash
docker compose exec knowr knowr space create crew --team --description "The crew's services, decisions, and how we run things."
```

A team space redacts anything that looks like personal data when it arrives: email addresses, phone numbers, IP addresses, home paths, and `.local` names become a marker such as `[redacted email address]`. Set it per kind in the space's `.knowr/approvals.yaml`: `redact`, `approve` (the sender's agent has to confirm it, after asking them), or `allow`. Addresses that aren't personal, such as the team's servers or its own email domain, go in `allow`:

```yaml
personal_data:
  mode: redact
  kinds:
    phone: approve
  allow:
    - '.*@crew\.example'
    - '10\.20\.\d+\.\d+'
```

The team's knowr distills what members send with its own model backend ([distilling.md](distill.md)). That model sees everything members send, so pick one the whole team is fine with.

## Members

A member is a person, and each of their clients gets its own token, named `member.client-computer`, so knowr can tell the same agent on two computers apart. A token with no dot counts as the instance owner's, so give shared tokens, such as a CI job's, a dot too (`ci.build`):

```bash
docker compose exec knowr knowr token create alice.claude-code-laptop --space crew --scope write
docker compose exec knowr knowr token list
```

Send each token to its member over a channel you'd trust with a password. When someone leaves, revoke all of their tokens at once; what their agents added stays, attributed to them:

```bash
docker compose exec knowr knowr token revoke --member bob
```

If a member's agent goes wrong, undo what it applied lately, newest first:

```bash
docker compose exec knowr knowr undo --member mallory --since 7d --reason "a misconfigured agent"
```

## When members disagree

When an agent's source contradicts a claim, knowr weighs each side's support: every member behind it counts once, with the weight of their priority plus 1. A side that's ahead by `disputes.lead` (1 by default) wins at once. Otherwise knowr keeps both, marked as disputed, and agents see both when they ask, until:
- **More support** tips it: another member's source backs one side. A member already behind a side adds nothing by telling knowr again.
- **Time** settles it: after a day (`disputes.settle_after`), the side with more support stays, or on a tie the claim with the newer source.

A team lead's priority makes their claims win. With 10, Judy's side counts 11, against 1 for everyone else at the default 0:

```bash
docker compose exec knowr knowr member set judy --priority 10
```

Raise `disputes.lead` for a team that wants more agreement before a dispute settles.

The losing claim is removed, and git keeps it. A lower-priority member's change to a higher-priority member's claim becomes a dispute too; `disputes.lower_priority` can make it a plain replacement (`replace`) or leave it out (`note`) instead.

## Connecting a member's agents

On the member's machine, `knowr connect` prints the setup for `claude-code` or `codex`, on macOS. The member's own knowr stays connected as `knowr`, and the team's is added next to it as `knowr-team`:

```bash
knowr connect claude-code --url https://knowr.example.com --member alice --computer laptop
```

The token goes in the macOS Keychain, and Claude Code reads it at each connection. Codex reads it from an environment variable. Each server's instructions tell the agent what its spaces are for, and an agent that leaves out the space uses the token's own.

## Sharing from your own knowr

`knowr share` sends chosen claims, or text you write, from your knowr to the team's. Only the text travels, never the source it came from. It needs a token of yours for the team's knowr, such as `alice.share`, kept in the Keychain:

```bash
KNOWR_SHARE_TOKEN="$(security find-generic-password -s knowr -a alice.share@knowr.example.com -w)" \
  docker exec -it -e KNOWR_SHARE_TOKEN knowr knowr share kf9a3c7 k5h2w8e --to crew --url https://knowr.example.com
```

Before anything leaves, `share` checks the text for personal data, shows what it found, and asks first. The team's knowr checks it again when it arrives.

Within one knowr, leave out `--url` to share between its spaces.

## Backups

[Back up](maintaining.md#back-up-and-restore) the team host's `./data` folder. Each space is a git repo, and `tokens.yaml` holds only token hashes.
