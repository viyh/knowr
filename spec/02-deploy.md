# Deployment

## One container

```bash
docker run -d --name knowr viyh/knowr
```

- One image, one container, and one data directory. The service starts the MCP server and, unless it's turned off, the web UI as child processes. The command above is a complete, working instance: every option below is a choice, not a requirement.
- The time zone for the dates and times knowr records and shows, such as when a source was received, the date in its file name, and when a commit or claim was made, comes from the first of these: `TZ` (`-e TZ=America/Los_Angeles`), `timezone` in `/data/config.yaml`, the host's `/etc/localtime` if it's mounted (`-v /etc/localtime:/etc/localtime:ro`), and UTC. A container can't see the host's time zone on its own. The service logs the zone it uses at start, and the vacuum and distill watchers take it from the service.
- The image publishes no port. `knowr install` publishes two on loopback: the web UI's, and the one agents connect to ([below](#installing)).
- `/data` holds everything that can't be rebuilt:

  ```
  /data/
    config.yaml      settings for the whole instance, such as the timezone and the model that distills
    spaces/
      me/            a git repo: pages, raw sources, and .knowr/ config (04-store.md)
    models.yaml      the models that can distill or search, once one is added (04-store.md)
    vacuum.yaml      the folders the vacuum collects, once one is added (11-vacuum.md)
    collected.yaml   those folders as knowr last checked them (11-vacuum.md)
    *.key            models' keys, and runner.key, the host runner's (03-security.md)
    users.yaml       who can sign in, with hashed passwords (03-security.md)
    clients.yaml     the programs that connect, with hashed tokens (03-security.md)
    devices.yaml     the devices that agents and vacuums are on, and the spaces each gets (03-security.md)
    sign-ins.json    hashes of signed-in browsers' and terminals' keys, once one has signed in (03-security.md)
    setup.json       the hash of the setup code, until it's used (03-security.md)
    paused.yaml      which watchers and vacuum folders are paused, and whether read-only mode is on, once either has been (12-interfaces.md)
    links.yaml       the knowrs this one gets copies of spaces from, with link-*.key and link-*.crt (15-copies.md)
    shared.yaml      the shared spaces that hold pages, once there is one (16-sharing.md)
    shared/          what each device shares with each of them (16-sharing.md)
    sharing.yaml     the pages that devices share, and what they shared and kept back, once anything has been (16-sharing.md)
    logs/            the access log, and the debug log if it was ever on (12-interfaces.md)
    failed-runs/
                     replies and problems of failed runs, once knowr-distill has run
  ```

- With no `-v`, `/data` is a volume Docker creates for the container: it survives restarts and `docker rm`, but `docker rm -v` deletes it, and a new container starts with a new, empty one. Bind-mounting a folder (`-v ~/knowr:/data`) keeps the spaces as readable Markdown in git that outlives the container, and `knowr-distill` needs one. A named volume (`-v knowr:/data`) works for everything else.
- **Its name:** a container can't see its own name, so knowr takes it from `KNOWR_CONTAINER` (default `knowr`) for the commands it shows in the web UI and in `knowr connect`. The host scripts read the same variable. A value that isn't a container name stops the start. The service answers to that name as a Host, unless it has a dot, since it could then be someone's domain. In the same way, `KNOWR_AGENT_PORT` (default 8765) tells it which port agents use on the host, and `knowr install` and `knowr update` set it when that's another one. They also set `KNOWR_DEVICE`, the name of the computer it runs on ([03-security.md](03-security.md#devices)).
- **Restarting:** `POST restart` ([12-interfaces.md](12-interfaces.md)) checks `config.yaml`, `users.yaml`, `clients.yaml`, `devices.yaml`, `shared.yaml`, `sharing.yaml`, and `paused.yaml` first, then stops the service and starts it again in the same process, with the environment the container was given. It can't change the image, ports, or mounts. It reads `config.yaml` again, so that's when a new time zone takes effect.
- **Copying the data folder while knowr runs:** in read-only mode ([12-interfaces.md](12-interfaces.md#read-only-mode)), only these can change in `/data`, and a copy made at any moment is a whole one: `logs/`, where lines are only added, and `sign-ins.json`, `clients.yaml` (when a client was last used, once a day), `paused.yaml`, `failed-runs/`, and, when a lost password is reset, `users.yaml` and `setup.json`, each replaced in one step. The spaces' repos don't change: git's own maintenance ends with the command that starts it. A copy starts in read-only mode.
- **knowr never runs as root.** Without `--user`, it runs as the image's own user, 10001. With a bind-mounted folder, start it as yourself, with `--user "$(id -u):$(id -g)"`: Docker on Linux keeps the folder's real owner, so user 10001 can't write there, and files knowr makes belong to you. Make the folder first, since Docker makes a missing one as root. knowr won't start as root, with a data folder it can't write to, or with a space another user owns, which git refuses, and says so.
- The DuckDB index lives in `/var/cache/knowr` inside the container. It needs no volume: knowr rebuilds it from git on start when it's missing or stale. Large instances can mount a volume there to skip rebuilds. Kingfisher's compiled rules are cached there too; without that cache, the first scan after a start compiles them.
- Copies of other devices' spaces are in `/var/cache/knowr/copies`, in a named volume, so they outlive the container ([15-copies.md](15-copies.md)). `knowr install` names it after the container, `knowr-copies`, and `knowr update` adds it to a container without one.
- The search model is in the image, at `KNOWR_SEARCH_MODEL` ([10-ask.md](10-ask.md#searching-by-meaning)). It loads the first time a space needs it and stays in memory. A new index has it read every claim, in the background when there are many.
- The local socket is `/run/knowr/knowr.sock`. The image declares `/run/knowr` as a volume so the vacuum container can reach the socket. The socket belongs to the user knowr runs as, with mode 0600, so only containers running as that user can connect. `knowr-vacuum` and `knowr-distill` run as the same user as the knowr container.
- A model on the host, such as Ollama, is reached at `host.docker.internal` (see [04-store.md](04-store.md#models)). Docker Desktop and Colima name it already. Docker Engine on Linux needs `--add-host=host.docker.internal:host-gateway`, which `knowr install` and `knowr-distill` add.

## First start

- With no space there yet, creates `/data/spaces/me` with `git init`, default `config.yaml` and `approvals.yaml`, `users.yaml` with an owner who has no password yet, `clients.yaml` with no clients, and `/data/config.yaml` with no time zone set. `me` is the owner's default space, and the own space of the device that knowr runs on.
- Creates no password and no token, and prints or logs nothing secret. `knowr setup` makes the code for choosing the owner's password ([03-security.md](03-security.md#users)).

## Models that run on the host (opt in)

- `scripts/knowr-runner` runs on the host, outside any container, as a uv script. It answers the OpenAI chat route on `127.0.0.1:8766` with the commands built into it (`claude-code`) or named in `~/.config/knowr/runner.yaml`, which is optional, so a CLI such as `claude -p` can distill. The container reaches it at `host.docker.internal`, like Ollama.
- It runs while you keep it running, in a terminal. Starting it on its own at login is left to the host.
- Its key is `runner.key` in the data folder, which it finds from the knowr container's mounts (`KNOWR_CONTAINER`, default `knowr`) unless `key_file` names another file. knowr reads the key there, so `models.yaml` names no key. See [03-security.md](03-security.md#models).

## Unattended distilling (opt in)

`scripts/knowr-distill [NAME]` starts `knowr distill --watch` in its own container, `knowr-distill`, which restarts with Docker and replaces one already running ([07-tell-distill.md](07-tell-distill.md#unattended-distilling)). It distills every space, new ones too, or with a hosted model, those picked for it ([04-store.md](04-store.md#models)), or only the one `--space` names, and its token works only there. A token kept from before that covers fewer spaces gets every one when an administrator is signed in. `knowr-distill` and `knowr-vacuum` pass on and record a space's ID, so they go on when it's renamed.

`knowr start` runs the script from the image ([below](#starting-stopping-and-updating)).

- **The model** is `distill.model` in `/data/config.yaml` ([04-store.md](04-store.md#models)). With NAME, the script chooses it first with `knowr model use`; without, it uses the one chosen before. The watcher asks the service for it when it starts, and doesn't see `config.yaml`.
- **Isolated:** a read-only filesystem, no Linux capabilities, and no new privileges.
- **Its token:** the script keeps it in `~/.config/knowr`, and has knowr add a client of type `distill` when there's none that works, which takes an administrator who has signed in.
- **Narrow mounts:** knowr's socket folder and the token's file, read-only, and from the data folder only `models.yaml` and the key file of each model in it, each read-only, in a `/data` that only root can write. The one writable mount is the data folder's `failed-runs`, which the script creates for its owner only, where the watcher saves failed runs. The image lists those files from `models.yaml` in a container with no network.
- **Keys only from a file:** a model with `api_key_env` can't be chosen, since a container's environment shows in `docker inspect`. A key file must be in the data folder. The script names a key file that's missing and leaves it out; once it's there, or a model with another key is added, `knowr start` or running the script again mounts it.
- **Network:** the default bridge, with `host.docker.internal`, to reach the model.
- **The data folder** must be a folder on the host, mounted at `/data` (`-v ~/knowr:/data`).
- **The check:** the script asks whether the chosen model can be used (`knowr distill --check`): its key can be read, and the host runner, for a model that uses it, allows it. It says what's wrong, and starts the watcher anyway, which distills nothing until the same check passes.
- `knowr pause distill` makes it wait, and `knowr restart distill` restarts it ([12-interfaces.md](12-interfaces.md)). `docker stop knowr-distill` stops it; `docker logs knowr-distill` shows what it did.

## Installing

`docker run --rm viyh/knowr knowr install [--data DIR] [--port PORT] [--agent-port PORT] [--image IMAGE]` prints the host script `scripts/knowr`, with a first line that has it run `install` with those options. Piped to `sh`, it runs on the host:

1. It puts the script, from IMAGE (default `viyh/knowr`), in `~/.local/bin/knowr`. A link there stays as it is, and a file that isn't this script stops the install.
2. If the container exists already, it says so and ends, with the container and its data unchanged.
3. It makes the data folder (default `~/knowr`), which only its owner can read if it's new, and starts the service: as the user who runs it, restarting with Docker, and with the web UI's port (default 8767) and the port for agents (default 8765) published on loopback only. It refuses to run as root.
4. If the service doesn't answer within a minute, it shows the end of the log, removes the container and the volume for copies, and leaves the data folder.
5. It prints a link to choose the owner's username and password, or the web UI's address if the data has an owner already, then how to connect an agent, and, if `~/.local/bin` isn't on the `PATH`, the line that adds it. It changes no shell profile and no agent's settings.

With `--command-only`, it does the first step and ends, for a computer that uses a knowr elsewhere.

Everything the script runs is in functions, with the call at its end, so a script that's cut short does nothing.

## Starting, stopping, and updating

The host script `scripts/knowr` runs `start`, `stop`, `update`, and `vacuum` itself, and starts distilling after `model use`, since they work on the containers: the service, and the watchers named after it (`knowr-vacuum` and `knowr-distill`). It also runs `login` and `logout`, which keep the sign-in on the host. `KNOWR_CONTAINER` names the service's. Nothing starts or updates on its own, and no part of knowr in a container uses the Docker socket.

- **The watchers' scripts come from the image,** in `/opt/knowr/share/scripts`, so they match the version that runs. `knowr vacuum` runs the vacuum's with the arguments it's given, except that `knowr vacuum <preset> --watch` first adds the preset to `vacuum.yaml` ([11-vacuum.md](11-vacuum.md#watching)). Each watcher's container records the options its script was given, as the label `knowr.options`, with paths made absolute. `start` and `update` give the same ones again.
- **`knowr start`** starts the service if it's stopped, and waits until it answers. Then it starts the vacuum again, with its recorded options or else with the folders in `vacuum.yaml`, since its mounts are fixed when it starts. It starts distilling if a model is chosen, unless it's running already with the service's image and socket folder, and each model's key file. It says which of them isn't running, and why. If the vacuum fails, distilling still starts, and then the command fails. When a watcher has no token kept from before, and this runs in a terminal, it asks for a sign-in first, unless one is kept that works.
- **`knowr model use NAME`** chooses the model, then starts distilling as `knowr start` does, and leaves a watcher that has what it needs running: it takes the new model with its next change.
- **`knowr stop`** stops the watchers, then the service. They stay stopped until `knowr start`.
- **`knowr update [--image IMAGE] [--no-pull] [--agent-port PORT] [--network NETWORK]`** pulls the image the service was started from, or IMAGE, and stops if the service runs it already, has a port for agents, and is on NETWORK. NETWORK is a Docker network that exists, and takes the place of the default one, so that containers on it reach the service by its name. A service on another network already is refused. Then:
  1. The new image reads the service's options from `docker inspect`, in a container with no network (`python -m knowr.container`): its user, environment, labels, ports, mounts, networks, limits, and restart policy, leaving out what the image or Docker sets. An option it can't repeat, a container that Docker Compose runs, data in the container's own volume, or an image from before `knowr update` ends the update before anything changes. So does a watcher with no recorded options that was started with some.
  2. The watchers that run are stopped, with up to 5 minutes for the change being distilled. The service is stopped and renamed to `knowr-old`.
  3. The new service starts with the same options, and has a minute to answer. If no port for agents was published, 8765 is, or PORT, on loopback; if 8765 is in use, it says so and goes on without.
  4. If it answers, the old container is removed, and so is its image, unless it has another tag than the name the service was started from. Then the watchers that ran start again. `~/.local/bin/knowr` is replaced with the new version's, unless it's a link, which is only compared with it, or another program. If it doesn't, or the update is interrupted, the end of its log is shown, it's removed, and the old containers start again.
- **An update that was cut off,** as when the computer loses power, can leave `knowr-old`. If there's no service, `knowr start` puts it back. If there is one, `update` says how to remove the old one, and changes nothing.
- **If the image the service runs is gone,** as after a build under the same name, `update` compares the service's options with the new image's instead. A value that differs is kept as an option. `start` can't make new watchers then, so it starts the ones that are there as they are, and says to update.

## Changing an agent's settings

`knowr connect <claude-code|codex|agy|copilot> --apply` runs on the host, since a container can't see an agent's settings. It adds a client for the agent, and knowr's tools and hooks, after showing them and asking.

1. The host script gives each settings file to the service's image on standard input, in a container with no network and no mounts (`python -m knowr.agent_settings`). That says what would change, and gives back the change. It never shows anything else in the file.
2. It asks once. Anything but `y` or `yes`, such as no answer, changes nothing.
3. **The token:** one in `~/.config/knowr/<agent>` that still works stays. Otherwise it adds a client named for the agent and the computer, and keeps its token there. The token never shows on the screen or in a command line.
4. **Tools:** Claude Code gets them through its own `mcp add-json` command, with a `headersHelper` that reads the token's file. For the others, whose commands would need the token on a command line, it adds the server to the settings file, with the token. If that fails, the hooks aren't added.
5. **Hooks:** each runs `curl` with the header from the token's file, for at most 8 seconds, and adds nothing if knowr doesn't answer. It adds them to the file's text, after the hooks that are there, and changes nothing else in it, its spacing included. The file is replaced in one step, and keeps its permissions and any link to it. If it changed after it was read, it's left alone.
6. **Memory files:** for Claude Code, Codex, and agy, on the device knowr runs on, it then says which files the vacuum would collect, and where they're sent if a hosted model distills the space they go to. It asks whether to, once for each agent, and a yes does what `knowr vacuum <preset> --watch` does ([11-vacuum.md](11-vacuum.md#watching)). Anything else collects nothing, and it gives that command for later. It doesn't ask about one that `vacuum.yaml` lists, or when the vacuum was started with `--space`, `--folders`, or `--remote`.

- **The files:** `~/.claude.json` and `~/.claude/settings.json`, `~/.codex/config.toml` and `hooks.json`, `~/.gemini/config/mcp_config.json` and `hooks.json`, and `~/.copilot/mcp-config.json` and `hooks/knowr.json`. `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, and `COPILOT_HOME` move their agent's, as they do for the agent.
- **What knowr set up before is replaced:** a server named `knowr` that starts knowr's MCP server with `docker exec`, or has an older token or another address, and a hook that runs `knowr hook` in the container or has another address. Anything else named `knowr` stays as it is, and it says so.
- **With `--url URL`,** the knowr is on another device, and this one needs only an image (`KNOWR_IMAGE`, or `viyh/knowr`). It takes HTTPS, or HTTP to loopback, and an address with nothing in it that a shell reads specially. It stops if that knowr doesn't answer or its certificate isn't trusted. Once you agree to the changes, it asks that knowr for a token for each agent that needs one, all with one device setup code ([03-security.md](03-security.md#connecting-a-device)), under this computer's name. It shows the device setup code, waits until someone there enters it, and changes nothing if they refuse or the code runs out. What it sends goes to `curl` on standard input. `--token-file FILE` has the token of one agent instead, which that knowr has to take.
- **With `--name NAME` too,** the settings call that knowr NAME, its token is in `~/.config/knowr/<name>-<agent>`, and it gives its tools only, since one knowr's hooks are enough. If this computer has a knowr of its own, `--url` needs another name than `knowr`.
- **With `--files FOLDER`,** it does the same to a folder that stands for the home folder of an agent in a container, and needs no `--apply`. The token's file is in it, and Claude Code's tools go in its `.claude.json`. A new folder is readable only by its owner, and has a `.gitignore` for everything in it. The client is named for the agent and the folder. Without `--url`, the address is `http://<container>:8765`, so the service has to be on a Docker network of the user's own, and its container's name has to be letters, digits, and `-`. A server named `knowr` with another address or an older token isn't replaced there.
- **With several agents,** it shows all the changes first, and asks once.
- **If an agent's settings change while it waits,** they stay as they are, and the token is kept for the next time.
- **It stops before any change** if the agent's command isn't there, or a file isn't valid or isn't laid out as the agent has it.

## Clients

Each has an ID, a token, and permissions of its own ([03-security.md](03-security.md#clients)).

- **MCP over HTTP:** agents connect to `http://127.0.0.1:8765/mcp` with their token.
- **MCP over stdio:** `docker exec -i --env KNOWR_TOKEN knowr knowr mcp`, with the token in the environment, for a client that only launches stdio servers.
- **CLI:** a short host script, `knowr`, runs `docker exec -i knowr knowr "$@"`, adding `-t` when it runs in a terminal, and passes on the sign-in that `knowr login` keeps. `install`, `start`, `stop`, `update`, `login`, `logout`, `vacuum`, and `connect --apply` run on the host instead ([above](#installing)), and `model use` starts distilling from there. It, `knowr-vacuum`, and `knowr-distill` are in the image and in the repo's `scripts/` folder, which also has `knowr-runner` and `knowr-chat`.
- **Vacuum:** `knowr vacuum claude-code` starts it in a one-off container that mounts only the memory folders and its token, read-only ([11-vacuum.md](11-vacuum.md)).

Publish the port on loopback only. Anything beyond that goes through a TLS proxy ([03-security.md](03-security.md#transport)).

## Web UI

```bash
mkdir -p ~/knowr
docker run -d --name knowr --user "$(id -u):$(id -g)" -p 127.0.0.1:8767:8767 -v ~/knowr:/data viyh/knowr
docker exec knowr knowr setup
```

The last command prints a link to choose the owner's username and password ([03-security.md](03-security.md#users)). The image sets `KNOWR_UI_PORT` to 8767, the port the web UI ([12-interfaces.md](12-interfaces.md#web-ui)) listens on; setting it to nothing turns the web UI off. Until the port is published, nothing outside Docker can reach it. The port has to be the same inside and outside the container, since `knowr setup` and `knowr ui` print its address. Publish it on loopback only. It's separate from the API's port, and either can be published without the other. A bad port, or an image without the `knowr-ui` package, stops the start.

## Teams

The same image runs under compose or Kubernetes:
- `/data` goes on a persistent volume.
- The HTTP port goes behind the cluster's TLS ingress.
- `knowr` commands run with `kubectl exec`, with a sign-in's key in `KNOWR_SIGN_IN`. `knowr login --print` reads a username and password from standard input, a line each, and prints one.
- The setup code and a first token can come from mounted secrets, so no one has to exec in ([03-security.md](03-security.md#authentication)).

Team spaces, users, sharing, and a compose file with a TLS 1.3 proxy are in [docs/teams.md](../docs/teams.md).

## Leaving

1. Optional: copy the spaces out. If `/data` is a bind mount, they're already a folder. Otherwise use `docker cp knowr:/data/spaces ./knowr-spaces`.
2. Remove knowr from each client, for example `claude mcp remove knowr`.
3. `docker rm -f -v knowr`, then `docker volume rm knowr-copies`, and remove the folder or volume. `-v` removes the container's own volumes (the socket folder and the index cache), never a bind-mounted folder or a named volume.

Sources stay untouched throughout: memory files, docs, and CLAUDE.md. knowr never mounts them writable and never writes outside `/data`. Anything that exists only in knowr, such as sources pushed by agents, goes with `/data` unless it's copied out first.

**Guarantee test:** the service and the vacuum run against read-only sources, and the sources' SHA-256 hashes are compared before and after.
