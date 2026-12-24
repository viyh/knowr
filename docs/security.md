# Security and network access

## Security

- **Nothing to lock down after install.** There's no default password, no anonymous network access, and no setting that turns authentication off.
- **knowr refuses secrets it recognizes.** It checks everything you send before storing it. If it finds a password, key, or token, it stores nothing and tells you which line to fix, without repeating the secret. The model also looks for secrets when it processes your notes, and knowr redacts the lines it finds. Neither catches everything, so don't put secrets in your notes.
- **Non-destructive.** Sources are mounted read-only and copied in, and knowr writes only to its own data folder.
- **The web UI is only on this computer.** Its port isn't reachable until you publish it, and the commands here publish it on `127.0.0.1` only. There's no password: a sign-in link comes from `docker exec`, works once, and expires in 10 minutes, and a browser then stays signed in for 30 days, or as long as you set, unless you sign out there or everywhere. It answers only on local host names, refuses requests from other sites, and can't create or list tokens or manage members or spaces. [Commands and settings](commands.md#web-ui) shows how to change its port or turn it off.
- **A signed-in browser manages knowr.** It can change settings, models, and the vacuum's folders, revoke a token, disconnect a local session, and restart knowr. It asks first when a change loosens a check or sends text or a key to another address. It can't show a key, add a model that runs a program, or give the vacuum a folder: that takes running `knowr-vacuum` on your computer.
- **Quiet logs.** Logs record token names, request types, and decisions, never token values or source text.
- **Encryption at rest** is the storage layer's job: FileVault, LUKS, or an encrypted volume.

Details are in [spec/03-security.md](../spec/03-security.md).

## Network access and tokens

Local clients need no secrets. For anything that can't run `docker exec`, publish the port on loopback and give each client its own token:

```bash
mkdir -p ~/knowr
docker run -d --name knowr --user "$(id -u):$(id -g)" -p 127.0.0.1:8765:8765 -v ~/knowr:/data viyh/knowr
docker exec -it knowr knowr token create claude-desktop --space me --scope write
```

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
  admin("Anything that can<br/>run docker exec") -->|"Unix socket, no token"| api("knowr API")
  local("Clients on<br/>this machine") -->|"127.0.0.1:8765, token"| api
  remote("Other machines") -->|"TLS 1.3"| proxy("TLS proxy")
  proxy -->|"token"| api

  classDef client fill:#4a5568,stroke:#4a5568,color:#f8fafc
  class admin,local,remote client

```

- **Tokens** start with `knowr_`, are shown once, and are stored only as hashes. `read` tokens can `ask`; `write` tokens can also `tell` and `process`. List and revoke them with `knowr token list` and `knowr token revoke NAME`, or revoke one that's in use on the web UI's Health page.
- **Keep tokens in a secret store,** such as the macOS Keychain or a Docker secret, never in command lines or config files.
- **Always publish on `127.0.0.1`.** Without the address, Docker publishes the port on every interface, your network included. Anything beyond loopback goes through a TLS 1.3 proxy.
- **Host and Origin checks** on every request block browser-based attacks such as DNS rebinding.

## Teams

The same image runs under Docker Compose or Kubernetes: `/data` on a persistent volume, the port behind your TLS ingress, and `knowr` commands through `kubectl exec`. A first token can come from a mounted secret, so no one has to exec in. Team spaces, members' tokens, and sharing, all unstable, are in [teams.md](teams.md). Nothing waits for a person by default, and there's no review by separate identities.
