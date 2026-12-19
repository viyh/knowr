# Teams

A team shares one knowr, on a host the team controls, and each member keeps their own knowr for personal context. A member's agents use both: their own as `knowr`, and the team's as `knowr-team`.

Team review is still being designed. Until it lands, held proposals in a team space are reviewed with `knowr review` on the team's host.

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

A team space holds anything that looks like personal data for review: email addresses, phone numbers, IP addresses, home paths, and `.local` names. If the team's knowledge is full of addresses that aren't personal, such as its servers' or its own email domain, list them in the space's `.knowr/policy.yaml`:

```yaml
personal_data:
  allow:
    - '.*@crew\.example'
    - '10\.20\.\d+\.\d+'
```

The team's knowr digests what members send with its own model backend ([digesting.md](digesting.md)). That model sees everything members send, so pick one the whole team is fine with.

## Members

A member is a person, and each of their clients gets its own token, named `member.client`:

```bash
docker compose exec knowr knowr token create alice.claude-code --space crew --scope write
docker compose exec knowr knowr token list
```

Send each token to its member over a channel you'd trust with a password. When someone leaves, revoke all of their tokens at once; what their agents added stays, attributed to them:

```bash
docker compose exec knowr knowr token revoke --member alice
```

## Connecting a member's agents

On the member's machine, `knowr connect` prints the setup. The member's own knowr stays connected as `knowr`, and the team's is added next to it as `knowr-team`:

```bash
docker exec knowr knowr connect claude-code --url https://knowr.example.com --member alice
```

The token goes in the macOS Keychain, and Claude Code reads it at each connection. Codex reads it from an environment variable. Each server's instructions tell the agent what its spaces are for, and an agent that leaves out the space uses the token's own.

## Sharing from your own knowr

`knowr share` sends chosen claims, or text you write, from your knowr to the team's. Only the text travels, never the input it came from. It needs a token of yours for the team's knowr, such as `alice.share`, kept in the Keychain:

```bash
KNOWR_SHARE_TOKEN="$(security find-generic-password -s knowr -a alice.share@knowr.example.com -w)" \
  docker exec -it -e KNOWR_SHARE_TOKEN knowr knowr share kf9a3c7 k5h2w8e --to crew --url https://knowr.example.com
```

Before anything leaves, `share` checks the text for personal data, shows what it found, and asks first. The team's knowr checks it again when it arrives.

Within one knowr, leave out `--url` to share between its spaces.

## Backups

Back up the team host's `./data` folder as you would any data: each space is a git repo, and `tokens.yaml` holds only token hashes.
