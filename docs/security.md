# Security and network access

## Security

- **Nothing to lock down after install.** There's no default password, no anonymous access over the network, and no setting that turns authentication off. You choose a username and password when you set knowr up, and knowr keeps only an Argon2id hash of the password.
- **Everyone gets only what they need.** Each agent, script, and watcher has [a token of its own](connecting-agents.md#each-agents-id-and-token) and may do only what it was given. None can review or erase, change a setting, or manage users and clients. Those take a person who has signed in.
- **knowr refuses secrets it recognizes.** It checks everything you send before storing it. If it finds a password, key, or token, it stores nothing and tells you which line to fix, without repeating the secret. The model also looks for secrets when it distills your notes, and knowr redacts the lines it finds. Neither catches everything, so don't put secrets in your notes.
- **Non-destructive.** Sources are mounted read-only and copied in, and knowr writes only to its own data folder.
- **The web UI is only on this computer.** Its port isn't reachable until you publish it, and the commands here publish it on `127.0.0.1` only. A browser stays signed in for 30 days, or as long as you set, unless you sign out there or everywhere. After 5 wrong passwords for a username, each next try has to wait, up to a minute. The web UI answers only on local host names, refuses requests from other sites, and can't manage users or create spaces. [Maintaining knowr](maintaining.md#change-a-port-or-another-option) shows how to change its port or turn it off.
- **A signed-in browser manages knowr.** It can change settings, models, and the vacuum's folders, add, change, and remove clients, disconnect a session, restart knowr, and turn read-only mode on or off. It asks first when a change loosens a check or sends text or a key to another address. It can't show a key, add a model that runs a program, or give the vacuum a folder: that takes running `knowr-vacuum` on your computer.
- **Whoever can use Docker or read the data folder has it all.** Either one can read everything in knowr and choose a new password, so knowr doesn't try to guard against them. On this computer, any program that runs as you can read the files in `~/.config/knowr`: your agents' tokens, and your own sign-in, which lasts an hour.
- **Quiet logs.** Logs record users, clients, request types, and decisions, never passwords, tokens, or source text. The [access log](maintaining.md#see-what-was-used) says which claims and pages each client used. Only the debug log, which is off until you turn it on, has questions and answers.
- **Encryption at rest** is the storage layer's job: FileVault, LUKS, or an encrypted volume.

Details are in [spec/03-security.md](../spec/03-security.md).

## What stays in git

Each space is a git repo, so what was in it can still be read there:

- **Archived claims** stay in their page's file.
- **Undone and replaced claims** stay in the history of the space's `main` branch.
- **Rejected changes** keep their sources on branches named `knowr/rejected/...`. Pushing only `main` to a remote leaves those out.

If a password or key gets in anyway, change it wherever it's used, then [erase its source](using-knowr.md#erase-a-source-for-good). That takes it out of the space and its history, but not out of backups, copies pushed elsewhere, or what a model's provider was sent.

## Network access and tokens

`knowr install` publishes both of knowr's ports on `127.0.0.1`, so only this computer can reach them: 8767 for the web UI, and 8765 for agents and scripts.

```mermaid
---
config:
  theme: base
  fontFamily: -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif
  flowchart:
    nodeSpacing: 28
    rankSpacing: 48
    padding: 12
  themeCSS: >-
    .labelBkg { background: #5f6b80 !important; padding: 3px 9px; border-radius: 6px; }
    .edgeLabel, .edgeLabel p, .edgeLabel span { background: transparent !important; }
    .labelBkg:has(.edgeLabel:empty) { display: none !important; }
  themeVariables:
    fontSize: 15px
    primaryColor: "#3b4a73"
    primaryTextColor: "#f8fafc"
    primaryBorderColor: "#3b4a73"
    lineColor: "#8b95a8"
    clusterBkg: "#8b95a814"
    clusterBorder: "#8b95a866"
    titleColor: "#7b8598"
---
flowchart LR
  admin("You, in a browser<br/>or a terminal") -->|"username and password"| api("knowr API")
  local("Agents on<br/>this computer") -->|"127.0.0.1:8765, token"| api
  remote("Other devices") -->|"TLS 1.3"| proxy("TLS proxy")
  proxy -->|"token"| api

  classDef client fill:#4a5568,stroke:#4a5568,color:#f8fafc
  class admin,local,remote client

```

- **Tokens** start with `knowr_`, are shown once, and are stored only as hashes. [Connecting agents](connecting-agents.md#each-agents-id-and-token) shows how to list, replace, and remove them.
- **Each token can add 20 MB an hour,** what a model distills included, so no agent or lost token can fill knowr. A vacuum with more to send goes on by itself.
- **Over the network, signing in and administration aren't there at all.** Port 8765 serves only what clients use, and takes only their tokens. Signing in, reviewing, settings, users, and clients are reached only through the web UI and the `knowr` command.
- **Always publish on `127.0.0.1`.** Without the address, Docker publishes the port on every interface, your network included. Anything beyond loopback goes through a TLS 1.3 proxy, such as [the one for a home network](https.md).
- **Containers on this computer** reach knowr over [a Docker network](connecting-agents.md#in-a-container) that you put it on. Every container there reaches both ports, over plain HTTP that stays on the computer, and needs a token or a password like anything else.
- **Host and Origin checks** on every request block browser-based attacks such as DNS rebinding.

## Teams

The same image runs under Docker Compose or Kubernetes: `/data` on a persistent volume, the port behind your TLS ingress, and `knowr` commands through `kubectl exec`. The setup code and a first token can come from mounted secrets ([Environment variables](reference.md#environment-variables)). Team spaces, roles, and sharing, all unstable, are in [teams.md](teams.md). Little [waits for a person](how-it-works.md#what-happens-to-a-source) by default.
