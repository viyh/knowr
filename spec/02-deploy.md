# Deployment

## One container

```bash
docker run -d --name knowr viyh/knowr
```

- One image, one process, and one data directory. The command above is a complete, working instance: every option below is a choice, not a requirement.
- The time zone for the dates and times knowr records and shows, such as when an input was received, the date in its file name, and when a commit or claim was made, comes from the first of these: `TZ` (`-e TZ=America/Los_Angeles`), `timezone` in `/data/config.yaml`, the host's `/etc/localtime` if it's mounted (`-v /etc/localtime:/etc/localtime:ro`), and UTC. A container can't see the host's time zone on its own. The service logs the zone it uses at start, and the vacuum and digest watchers take it from the service.
- No port is published by default. Local clients reach knowr through `docker exec` (below), so a fresh instance has nothing listening outside the container.
- `/data` holds everything that can't be rebuilt:

  ```
  /data/
    config.yaml      settings for the whole instance, such as timezone
    spaces/
      me/            a git repo: pages, raw inputs, and .knowr/ config (04-store.md)
    tokens.yaml      hashed network tokens (03-security.md)
  ```

- With no `-v`, `/data` is a volume Docker creates for the container: it survives restarts and `docker rm`, but `docker rm -v` deletes it, and a new container starts with a new, empty one. Bind-mounting a folder (`-v ~/knowr:/data`) keeps the spaces as readable Markdown in git that outlives the container, and `knowr-digest` needs one. A named volume (`-v knowr:/data`) works for everything else.
- The DuckDB index lives in `/var/cache/knowr` inside the container. It needs no volume: knowr rebuilds it from git on start when it's missing or stale. Large instances can mount a volume there to skip rebuilds. Kingfisher's compiled rules are cached there too; without that cache, the first scan after a start spends about 3 seconds compiling them.
- The local socket is `/run/knowr/knowr.sock`. The image declares `/run/knowr` as a volume so the vacuum container can reach the socket. The folder belongs to knowr's non-root user with mode 0700, so only containers running as that user can connect.
- A model backend on the host, such as Ollama, is reached at `host.docker.internal` (see [04-store.md](04-store.md#model-backends)). Docker Desktop and Colima name it already. Docker Engine on Linux needs `--add-host=host.docker.internal:host-gateway`: `knowr-digest` adds it to its own container, and to run `knowr digest --model` in the knowr container itself, add it to its run command.

## First start

- Creates `/data/spaces/me` with `git init`, default `config.yaml` and `policy.yaml`, an empty `tokens.yaml`, and `/data/config.yaml` with no time zone set.
- Creates no password and no token, and prints or logs nothing secret.

## Host backends (opt in)

- `scripts/knowr-runner` runs on the host, outside any container, as a uv script. It answers the OpenAI chat route on `127.0.0.1:8766` with the commands in `~/.config/knowr/runner.yaml`, so a CLI such as `claude -p` can digest. The container reaches it at `host.docker.internal`, like Ollama.
- It runs while you keep it running, in a terminal. Starting it on its own at login is left to the host.
- Its key file sits in the data folder, so `models.yaml` can name it as `api_key_file: runner.key`. See [03-security.md](03-security.md#model-backends).

## Unattended digests (opt in)

`scripts/knowr-digest NAME` starts `knowr digest --model NAME --watch` in its own container, `knowr-digest`, which restarts with Docker and replaces one already running ([07-tell-digest.md](07-tell-digest.md#unattended-digests-m4)).

- **Isolated:** a read-only filesystem, no Linux capabilities, and no new privileges.
- **Narrow mounts:** knowr's socket folder, read-only, and from the data folder only `models.yaml` and the backend's key file, each read-only, in a `/data` that only root can write. The one writable mount is the data folder's `failed-digests`, which the script creates for its owner only, where the watcher saves failed digests. The image lists those files from `models.yaml` in a container with no network.
- **Keys only from a file:** a backend with `api_key_env` is refused, since a container's environment shows in `docker inspect`. A key file must be in the data folder.
- **Network:** the default bridge, with `host.docker.internal`, to reach the backend.
- **The data folder** must be a folder on the host, mounted at `/data` (`-v ~/knowr:/data`).
- `docker stop knowr-digest` stops it; `docker logs knowr-digest` shows what it did.

## Local clients (no secrets)

Anything that can run `docker exec` in the container administers the instance. That's the same trust as owning the data directory ([03-security.md](03-security.md)).

- **MCP over stdio:** `claude mcp add knowr -- docker exec -i knowr knowr mcp`. Any MCP client that launches stdio servers works the same way.
- **CLI:** a short host script, `knowr`, runs `docker exec -i knowr knowr "$@"`, adding `-t` when it runs in a terminal. It, `knowr-vacuum`, `knowr-digest`, and `knowr-chat` are in the repo's `scripts/` folder.
- **Vacuum:** `knowr-vacuum claude-code` starts it in a one-off container that mounts only the memory folders, read-only ([11-vacuum.md](11-vacuum.md)).

## Network clients (opt in)

Publish the port on loopback only, then create a token for each client:

```bash
docker run -d --name knowr -p 127.0.0.1:8765:8765 -v ~/knowr:/data viyh/knowr
docker exec -it knowr knowr token create claude-desktop --space me --scope write
```

Every HTTP request needs a token. Anything beyond loopback goes through a TLS proxy ([03-security.md](03-security.md)).

## Teams

The same image runs under compose or Kubernetes:
- `/data` goes on a persistent volume.
- The HTTP port goes behind the cluster's TLS ingress.
- `knowr` commands run with `kubectl exec`.
- A first token can come from a mounted secret, so no one has to exec in ([03-security.md](03-security.md)).

Team spaces, members' tokens, sharing, and a compose file with a TLS 1.3 proxy are in [docs/teams.md](../docs/teams.md).

## Leaving

1. Optional: copy the spaces out. If `/data` is a bind mount, they're already a folder. Otherwise use `docker cp knowr:/data/spaces ./knowr-spaces`.
2. Remove knowr from each client, for example `claude mcp remove knowr`.
3. `docker rm -f -v knowr`, then remove the folder or volume. `-v` removes the container's own volumes (the socket folder and the index cache), never a bind-mounted folder or a named volume.

Sources stay untouched throughout: memory files, docs, and CLAUDE.md. knowr never mounts them writable and never writes outside `/data`. Anything that exists only in knowr, such as inputs pushed by agents, goes with `/data` unless it's copied out first.

**Guarantee test (M1):** the service and the vacuum run against read-only sources, and the sources' SHA-256 hashes are compared before and after.
