---
kind: knowledge
title: SSH
---
# SSH

How I log in to my own machines. Host details are in [Hosts](hosts.md).

## Keys

- SSH logins use an ECDSA P-384 key from the macOS keychain.[^k3m8q2d]

## Key exchange

- The build box uses curve25519-sha256 for key exchange.[^kp2r8tc]
- All other hosts prefer mlkem768x25519-sha256 when the server supports it.[^k5h2w8e]

[^k3m8q2d]: raw/2026/11/2026-11-02-ssh-notes-fd667309.md#L2
[^kp2r8tc]: raw/2026/11/2026-11-02-ssh-notes-fd667309.md#L3
[^k5h2w8e]: raw/2026/11/2026-11-02-ssh-notes-fd667309.md#L4
