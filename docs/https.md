# Reach knowr from your other computers

knowr listens only on its own computer. To use it from a laptop, or any other computer at home, put a small web server in front of it that speaks HTTPS. This page uses [Caddy](https://caddyserver.com/) in Docker, and a certificate that you make yourself. Nothing is opened to the internet.

Through it, other computers reach only what agents and the vacuum use, each with [a token of its own](security.md#network-access-and-tokens). The web UI stays on knowr's computer.

## On knowr's computer

The examples use `laptop1.local` and `192.0.2.10`. Put your own in their place, here and in the files.

**1. Find its name and its address.**

| | Name | Address |
|---|---|---|
| macOS | `scutil --get LocalHostName`, with `.local` after it | `ipconfig getifaddr en0` |
| Linux | `hostname`, with `.local` after it, if it runs Avahi | `hostname -I`, the first one |

Have your router keep that address for this computer, often called a reserved address, so that it stays the same.

**2. Make a certificate** for both:

```bash
mkdir -p -m 700 ~/knowr-https && cd ~/knowr-https
umask 077
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:secp384r1 -pkeyopt ec_param_enc:named_curve \
  -sha384 -nodes -days 825 -subj "/CN=knowr" -keyout knowr.key -out knowr.crt \
  -addext "subjectAltName=DNS:laptop1.local,IP:192.0.2.10" -addext "basicConstraints=critical,CA:FALSE" \
  -addext "keyUsage=critical,digitalSignature" -addext "extendedKeyUsage=serverAuth"
```

Only you can read the folder and the files that this terminal makes. `knowr.key` never leaves this computer. `knowr.crt` isn't secret, and goes on the others. It's no authority, so a computer that trusts it trusts it only for this name and address.

**3. Save this as `Caddyfile`** in the same folder:

```
{
    default_sni laptop1.local
}
https://laptop1.local, https://192.0.2.10 {
    tls /https/knowr.crt /https/knowr.key {
        protocols tls1.3
        curves x25519mlkem768 secp384r1
    }
    reverse_proxy knowr:8765 {
        header_up Host knowr
    }
}
```

**4. Start it,** on a Docker network that it shares with knowr:

```bash
docker network create knowr
knowr update --network knowr
docker run -d --name knowr-https --restart unless-stopped --network knowr -p 443:443 -v ~/knowr-https:/https:ro caddy:2 caddy run --config /https/Caddyfile
```

If this computer has a firewall, let your home network in on port 443. Don't forward that port in your router.

Port 443 is then open on every network that this computer joins, not only at home. On a laptop that you take along, run `docker stop knowr-https` before you leave, and `docker start knowr-https` when you're back.

## On each other computer

**1. Copy `knowr.crt` to it,** and trust it. This needs an administrator.

On macOS, this adds it to the system's keychain. [Keychain Access](https://support.apple.com/guide/keychain-access/kyca2431/mac) can do the same:

```bash
sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain knowr.crt
```

On Debian or Ubuntu:

```bash
sudo cp knowr.crt /usr/local/share/ca-certificates/knowr.crt && sudo update-ca-certificates
```

**2. Check that it answers:**

```bash
curl https://laptop1.local/v0/health
```

If the name isn't found, use the address, `https://192.0.2.10`, here and below. Linux finds `.local` names only with Avahi.

**3. [Connect its agents](connecting-agents.md#from-another-computer)** with that address. For the vacuum, which runs in a container and can't see what this computer trusts, add `--ca-file` and the certificate's path:

```bash
knowr vacuum claude-code --watch --remote https://laptop1.local --ca-file ~/knowr.crt
```

**If it has a knowr of its own,** [link that one](spaces.md#keep-copies-for-when-the-other-knowr-is-off) in place of the third step. It runs in a container too, so give it the certificate, and if it can't reach the name, the address:

```bash
knowr link https://192.0.2.10 --ca-file ~/knowr.crt --rules
```

## Later

- **A new certificate** is due after 825 days, the most that macOS takes. Do the second step again, run `docker restart knowr-https`, and trust the new one on each computer. A linked knowr keeps the one it was given, so remove its link with `knowr link https://192.0.2.10 --remove`, and link it again.
- **If the address changes,** make a new certificate too, put the new address in `Caddyfile`, and connect the agents, or link the knowr, again.
- **To stop it,** run `docker rm -f knowr-https`. knowr goes on for this computer's own agents.
- **Away from home,** your computers need a way into your home network, such as a VPN on your router.
- **With a domain of your own,** Caddy can get a certificate that every computer trusts already, by [a record in the domain's DNS](https://caddyserver.com/docs/automatic-https#dns-challenge). Nothing has to be opened for that either.
