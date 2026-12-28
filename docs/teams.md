# Teams

A team shares one knowr, on a host the team controls, and everyone on it keeps their own knowr for personal context. Their agents use both: their own as `knowr`, and the team's as `knowr-team`. Claude Desktop can't connect to a team's.

Teams are unstable: users other than the owner, roles, priorities, team spaces, sharing, the dispute settings other than `settle_after`, and the personal-data settings other than `mode` may change without notice.

Nothing waits for anyone to approve it, except rules from a [project's own files](vacuum.md#project-files) and merged claims that [leave out some of their words](defrag.md#whats-kept). The team is trusted: contradictions become disputes that settle on their own, and you see what applied with `knowr recent` and undo a mistake with `knowr undo`.

## Running the team's knowr

Run knowr and a TLS proxy on the team's host. This compose file uses Caddy, which gets a certificate for the name and speaks only TLS 1.3, with post-quantum key exchange first:

```yaml
services:
  knowr:
    image: viyh/knowr
    container_name: knowr
    restart: unless-stopped
    ports:
      - "127.0.0.1:8767:8767"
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

Port 8765 stays inside the compose network, and Caddy is what the team's agents reach, each with its own token. People sign in on the host: the web UI is published for the host itself only, and the `knowr` command runs there. `KNOWR_ALLOWED_HOSTS` lets requests through that name the proxy's host.

Then, on the host, add the `knowr` command, which leaves the running container alone, and print the link to set knowr up:

```bash
docker run --rm viyh/knowr knowr install | sh
knowr setup
```

To open the link on your own computer, forward the port first, with `ssh -L 8767:127.0.0.1:8767 HOST`. Whoever sets knowr up is its administrator. The commands below need you to sign in on the host, with `knowr login`.

## Making the team's space

```bash
knowr space create crew --team --description "The crew's services, decisions, and how we run things."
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

The team's knowr distills what everyone sends with its own model ([Distill](distill.md)). That model sees all of it, so pick one the whole team is fine with.

## Users

Everyone on the team is a **user**, with a role in each space they use:

| Role | May |
|---|---|
| `reader` | Search and read |
| `contributor` | Also add to it, and distill |
| `reviewer` | Also approve, undo, settle disputes, and archive |
| `manager` | Also change the space's settings, and erase sources |

```bash
knowr user add alice --role crew=contributor
knowr user set alice --role crew=reviewer
knowr user list
```

`user add` asks for a first password. `--role` in `user set` replaces all the roles they had, so repeat it for each space. An administrator (`--admin`) manages users, models, and knowr's own settings, which doesn't let them read a space they have no role in.

Each of a user's agents is a [client](connecting-agents.md#each-agents-id-and-token) that belongs to them, and can never do more than they may. If their role goes down, so does what their clients may do, at once. Each user also picks which of [their devices](spaces.md) get the team's space, and no one else has a role in a device's own space or a user's.

When someone leaves, remove them. Their clients and sign-ins stop working at once, and what their agents added stays, under their name:

```bash
knowr user remove bob
```

If someone's agent goes wrong, undo what it applied lately, newest first:

```bash
knowr undo --user mallory --space crew --since 7d --reason "a misconfigured agent"
```

## When people disagree

When an agent's source contradicts a claim, knowr weighs each side's support: every user behind it counts once, with the weight of their priority plus 1. A side that's ahead by `disputes.lead` (1 by default) wins at once. Otherwise knowr keeps both, marked as disputed, and agents see both when they ask, until:
- **More support** tips it: another user's source backs one side. A user already behind a side adds nothing by telling knowr again.
- **Time** settles it: after a day (`disputes.settle_after`), the side with more support stays, or on a tie the claim with the newer source.

A team lead's priority makes their claims win. With 10, Judy's side counts 11, against 1 for everyone else at the default 0:

```bash
knowr user set judy --priority 10
```

Raise `disputes.lead` for a team that wants more agreement before a dispute settles.

The losing claim is removed, and git keeps it. A lower-priority user's change to a higher-priority user's claim becomes a dispute too; `disputes.lower_priority` can make it a plain replacement (`replace`) or leave it out (`note`) instead.

## Connecting someone's agents

On the team's host, add a client for each agent, and send its token to the person over a channel you'd trust with a password:

```bash
knowr client add --agent claude-code --device laptop --user alice --space crew
```

A new device can `ask` and `tell` in the space named. Give one that's there already the space first, with `knowr device set laptop --space crew --allow ask --allow tell`.

On their own computer, this connects `claude-code`, `codex`, `agy`, or `copilot`. They put the token in a file that only they can read. This shows what changes, asks, and keeps the token in `~/.config/knowr`, so the file can go. Their own knowr stays connected as `knowr`, and the team's is added next to it as `knowr-team`:

```bash
knowr connect claude-code --url https://knowr.example.com --name knowr-team --token-file team-token --apply
```

Someone with no knowr of their own leaves out `--name`, and the agent gets the team's [hooks](connecting-agents.md#hooks) too ([From another device](connecting-agents.md#from-another-device)).

Each server's instructions tell the agent what its spaces are for, and an agent that leaves out the space uses the only one its client has.

For a script or a CI job, add `--type automation`, which needs an end date (`--expires`).

## Sharing from your own knowr

`knowr share` sends chosen claims, or text you write, from your knowr to the team's. Only the text travels, never the source it came from. It needs a client of yours on the team's knowr that may `tell`, such as one added with `knowr client add share --user alice --space crew --allow tell`. Keep its token in a file that only you can read:

```bash
KNOWR_SHARE_TOKEN="$(cat ~/.config/knowr/team-share)" \
  docker exec -it -e KNOWR_SHARE_TOKEN knowr knowr share kf9a3c7 k5h2w8e --to crew --url https://knowr.example.com
```

Before anything leaves, `share` checks the text for personal data, shows what it found, and asks first. The team's knowr checks it again when it arrives.

Within one knowr, leave out `--url` to share between its spaces.

## Backups

[Back up](maintaining.md#back-up-and-restore) the team host's `./data` folder. Each space is a git repo, and `users.yaml` and `clients.yaml` hold only hashes of passwords and tokens.
