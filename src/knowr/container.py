"""The options a knowr container was started with, so that they can start it again from another image:

    docker inspect CONTAINER ITS_IMAGE | python -m knowr.container

It prints docker run's options, quoted for a shell. It refuses a container it can't repeat, and never leaves an option out."""

import json
import shlex
import sys

from knowr.words import series

DATA = "/data"
VALUES: dict[str, tuple[str, tuple]] = {
    "CgroupnsMode": ("--cgroupns", ("private",)),
    "CpuShares": ("--cpu-shares", ()),
    "CpusetCpus": ("--cpuset-cpus", ()),
    "IpcMode": ("--ipc", ("private",)),
    "Memory": ("--memory", ()),
    "MemoryReservation": ("--memory-reservation", ()),
    "MemorySwap": ("--memory-swap", ()),
    "NetworkMode": ("--network", ("bridge", "default")),
    "PidsLimit": ("--pids-limit", ()),
    "Runtime": ("--runtime", ("runc",)),
    "ShmSize": ("--shm-size", (64 * 1024 * 1024,)),
    "UsernsMode": ("--userns", ()),
}
"""HostConfig's fields that hold one value: the option for each, and the values that need none."""
LISTS = {"Binds": "--volume", "CapAdd": "--cap-add", "CapDrop": "--cap-drop", "Dns": "--dns", "ExtraHosts": "--add-host", "GroupAdd": "--group-add", "SecurityOpt": "--security-opt"}
FLAGS = {"Init": "--init", "ReadonlyRootfs": "--read-only"}
READ = {"LogConfig", "Mounts", "NanoCpus", "PortBindings", "RestartPolicy", "Tmpfs"}
"""Fields with a shape of their own."""
DOCKERS = {"ConsoleSize", "ContainerIDFile", "MaskedPaths", "ReadonlyPaths"}
"""Fields that Docker fills in."""
FIXED = ("Cmd", "Domainname", "Entrypoint", "Healthcheck", "StopSignal", "StopTimeout", "WorkingDir")
"""Config's fields that must be as the image has them."""


class ContainerError(Exception):
    """The container can't be repeated."""


def options(container: dict, image: dict) -> list[str]:
    """docker run's options for the container, but for its name, given what docker inspect says about it and its image."""
    config, host, built = container["Config"], container["HostConfig"], image["Config"]
    labels = {name: value for name, value in (config.get("Labels") or {}).items() if (built.get("Labels") or {}).get(name) != value}
    if any(name.startswith("com.docker.compose.") for name in labels):
        raise ContainerError("Docker Compose runs it, so use docker compose pull, then docker compose up -d")
    _check_data(container)
    network = host.get("NetworkMode")
    if network not in ("host", "none") and set(container["NetworkSettings"]["Networks"]) - {network, "bridge" if network == "default" else network}:
        raise ContainerError("it's on more than one network")
    unknown = [name for name in FIXED if (config.get(name) or None) != (built.get(name) or None)]
    unknown += [name for name, value in host.items() if value and name not in {*VALUES, *LISTS, *FLAGS, *READ, *DOCKERS}]
    unknown += [f"Mounts.{name}" for mount in host.get("Mounts") or [] for name, value in mount.items() if value and name not in ("Type", "Source", "Target", "ReadOnly")]
    if unknown:
        raise ContainerError(f"it was started with options that knowr update can't repeat: {series(sorted(set(unknown)))}")

    found = []
    for name, value in (("--user", config.get("User")), ("--hostname", None if container["Id"].startswith(config.get("Hostname") or "") else config["Hostname"])):
        found += [name, value] if value else []
    found += [flag for name, flag in (("Tty", "--tty"), ("OpenStdin", "--interactive")) if config.get(name)]
    found += [flag for name, flag in FLAGS.items() if host.get(name)]
    for name, (option, usual) in VALUES.items():
        found += [option, str(host[name])] if host.get(name) and host[name] not in usual else []
    for name, option in LISTS.items():
        for value in host.get(name) or []:
            found += [option, value]
    for variable in config.get("Env") or []:
        found += [] if variable in (built.get("Env") or []) else ["--env", variable]
    for name, value in labels.items():
        found += ["--label", f"{name}={value}"]
    return found + _shaped(host)


def _check_data(container: dict) -> None:
    """Refuses a container whose data would be left behind with it."""
    host = container["HostConfig"]
    named = {bind.split(":")[0] for bind in host.get("Binds") or []} | {mount.get("Source") for mount in host.get("Mounts") or []}
    for mount in container["Mounts"]:
        if mount["Destination"] == DATA and mount["Type"] == "volume" and mount["Name"] not in named:
            raise ContainerError("its data is in the container's own volume, and would be left behind; docs/maintaining.md shows how to move it to a folder")


def _shaped(host: dict) -> list[str]:
    """The options for the fields that aren't plain values or lists."""
    found = []
    policy = host.get("RestartPolicy") or {}
    if policy.get("Name") not in (None, "", "no"):
        found += ["--restart", policy["Name"] + (f":{policy['MaximumRetryCount']}" if policy.get("MaximumRetryCount") else "")]
    for inside, places in (host.get("PortBindings") or {}).items():
        for place in places or []:
            address = place.get("HostIp") or ""
            address = f"[{address}]" if ":" in address else address
            found += ["--publish", f"{address}{':' if address else ''}{place.get('HostPort') or ''}:{inside}"]
    for mount in host.get("Mounts") or []:
        parts = [f"type={mount['Type']}", *([f"src={mount['Source']}"] if mount.get("Source") else []), f"dst={mount['Target']}", *(["readonly"] if mount.get("ReadOnly") else [])]
        if any(mark in part for part in parts for mark in ',"\n'):
            raise ContainerError(f"it mounts a path that Docker can't be given again: {mount.get('Source')}")
        found += ["--mount", ",".join(parts)]
    for path, settings in (host.get("Tmpfs") or {}).items():
        found += ["--tmpfs", f"{path}:{settings}" if settings else path]
    if host.get("NanoCpus"):
        found += ["--cpus", f"{host['NanoCpus'] / 1e9:g}"]
    log = host.get("LogConfig") or {}
    if log.get("Type") and (log["Type"] != "json-file" or log.get("Config")):
        found += ["--log-driver", log["Type"]]
        for name, value in (log.get("Config") or {}).items():
            found += ["--log-opt", f"{name}={value}"]
    return found


def main() -> int:
    try:
        container, image = json.load(sys.stdin)
        print(shlex.join(options(container, image)))
    except ContainerError as error:
        print(f"knowr can't be updated from here: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
