"""Starting knowr, running its listeners and children, and stopping them."""

import asyncio
import contextlib
import logging
import os
import signal
import socket
import stat
import sys
import threading
from pathlib import Path
from typing import Any

import uvicorn

from knowr import __version__, connect, moving, setup
from knowr.children import MCPServer, WebUI
from knowr.client import SOCKET
from knowr.clients import TOKEN, ClientError, Clients
from knowr.devices import DeviceError, Devices
from knowr.files import FileError
from knowr.instance import Instance, use_timezone
from knowr.listeners import LOCAL_HOSTS, build_app
from knowr.permissions import CLIENT_TYPES
from knowr.service import Service, StartError, check_files, log
from knowr.users import Users, UserError

PORT = 8765
UPKEEP_INTERVAL = 300.0
BOOTSTRAP = "bootstrap"
"""The name of the client whose token knowr is started with."""


class _Server(uvicorn.Server):
    """A uvicorn server that leaves signals to serve(), which stops both servers together."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def serve() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    environ = dict(os.environ)
    try:
        service, unix, tcp, socket_path, hosts, ui = _start()
    except StartError as error:
        log.error("%s", error)
        return 1
    try:
        asyncio.run(_run(service, unix, tcp, hosts, ui))
    finally:
        unix.close()
        tcp.close()
        with contextlib.suppress(FileNotFoundError):
            socket_path.unlink()
        service.close()
    if service.restarting:
        log.info("restarting")
        os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], environ)
    log.info("stopped")
    return 0


def _start() -> tuple[Service, socket.socket, socket.socket, Path, tuple[str, ...], "WebUI | None"]:
    if os.geteuid() == 0:
        raise StartError('knowr doesn\'t run as root; start it with --user "$(id -u):$(id -g)" as another user, or without --user')
    instance = Instance.from_env()
    try:
        created = instance.init()
    except PermissionError as error:
        raise StartError(f"user {os.geteuid()} can't write to {error.filename}; start knowr as the folder's owner, with --user \"$(id -u):$(id -g)\"") from None
    for name in instance.space_folders():
        folder = instance.spaces_dir / name
        if (owner := folder.stat().st_uid) != os.geteuid():
            raise StartError(f"{folder} belongs to user {owner}, not {os.geteuid()}, so git won't use it; start knowr as user {owner}, or change the data folder's owner")
    created += [f"an ID for space {name}" for name in instance.identify()]
    clients, devices = Clients(instance.clients_file), Devices(instance.devices_file)
    users = Users(instance.users_file, owned=devices.owned)
    check_files(instance, users, clients, devices)
    try:
        moving.start(instance, users, clients)
    except (FileError, UserError, ClientError) as error:
        raise StartError(f"can't bring over tokens.yaml and members.yaml: {error}") from None
    zone = use_timezone(instance)
    for item in created:
        log.info("created %s", item)
    if zone in ("UTC", "UTC0", "Etc/UTC"):
        log.info("time zone UTC; set timezone in config.yaml in the data folder to use another")
    else:
        log.info("time zone %s", zone)
    setup_code(instance, users)
    bootstrap(users, clients, devices)
    try:
        moving.place(instance, users, clients, devices, connect.own_device())
    except DeviceError as error:
        raise StartError(f"can't name the device that knowr runs on: {error}") from None
    port_text = os.environ.get("KNOWR_PORT", str(PORT))
    if not port_text.isdigit() or not 0 < int(port_text) < 65536:
        raise StartError("KNOWR_PORT must be a port number")
    try:
        hosts = allowed_hosts()
    except connect.ConnectError as error:
        raise StartError(str(error)) from None
    socket_path = Path(os.environ.get("KNOWR_SOCKET", SOCKET))
    ui = WebUI.from_env(socket_path, int(port_text))
    unix = bind_unix(socket_path)
    try:
        tcp = socket.create_server(("0.0.0.0", int(port_text)))
    except OSError as error:
        unix.close()
        socket_path.unlink()
        raise StartError(f"can't listen on port {port_text}: {error.strerror}") from None
    try:
        service = Service(instance, users, clients, devices)
    except connect.ConnectError as error:
        unix.close()
        tcp.close()
        socket_path.unlink()
        raise StartError(str(error)) from None
    return service, unix, tcp, socket_path, hosts, ui


def allowed_hosts() -> tuple[str, ...]:
    """The names knowr answers to: this computer's, the ones in KNOWR_ALLOWED_HOSTS, and its container's, which other
    containers on its network use. A container's name with a dot could be someone's domain, so it's left out."""
    named = tuple(host.strip().lower() for host in os.environ.get("KNOWR_ALLOWED_HOSTS", "").split(",") if host.strip())
    own = connect.own_container().lower()
    return LOCAL_HOSTS + named + (() if "." in own else (own,))


def _mounted(variable: str) -> str | None:
    """What the file that a variable names holds, or None if the variable isn't set."""
    path = os.environ.get(variable)
    if not path:
        return None
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise StartError(f"can't read {variable}: {error.strerror}") from None
    except UnicodeDecodeError:
        raise StartError(f"{variable} isn't UTF-8 text") from None


def setup_code(instance: Instance, users: Users) -> None:
    """Until knowr has an owner who can sign in, takes the setup code in KNOWR_SETUP_CODE_FILE."""
    code = _mounted("KNOWR_SETUP_CODE_FILE")
    if users.ready():
        return
    if code is None:
        log.info("knowr has no owner yet; knowr setup prints a link to choose a username and password")
        return
    if len(code) < setup.SHORTEST:
        raise StartError(f"KNOWR_SETUP_CODE_FILE needs a code of at least {setup.SHORTEST} characters")
    setup.create(instance.setup_file, code, setup.MOUNTED_LASTS)


def bootstrap(users: Users, clients: Clients, devices: Devices) -> None:
    """Gives the owner an agent with the token in KNOWR_BOOTSTRAP_TOKEN_FILE."""
    value, owner = _mounted("KNOWR_BOOTSTRAP_TOKEN_FILE"), users.owner()
    if value is None or owner is None:
        return
    if not TOKEN.fullmatch(value):
        raise StartError("KNOWR_BOOTSTRAP_TOKEN_FILE doesn't hold a knowr token; make one with knowr client generate")
    held = next((client for client in clients.all() if (client.name, client.user) == (BOOTSTRAP, owner.id)), None)
    if held is None:
        here = devices.here()
        space = (here and here.space) or owner.default_space or next(iter(owner.spaces), None)
        if space is None:
            raise StartError("KNOWR_BOOTSTRAP_TOKEN_FILE needs a space that the owner can use")
        clients.add(BOOTSTRAP, "agent", owner.id, {space: CLIENT_TYPES["agent"].given}, token=value)
    elif not clients.has(held.id, value):
        clients.regenerate(held.id, value)


def bind_unix(path: Path) -> socket.socket:
    """Binds the local socket with mode 0600, replacing a stale one but never a live one or another kind of file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        existing = path.lstat()
    except FileNotFoundError:
        existing = None
    if existing is not None:
        if not stat.S_ISSOCK(existing.st_mode):
            raise StartError(f"{path} exists and isn't a socket")
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.connect(str(path))
        except ConnectionRefusedError:
            path.unlink()
        else:
            raise StartError(f"another knowr is already serving on {path}")
        finally:
            probe.close()
    unix = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        unix.bind(str(path))
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    return unix


def _upkeep_interval() -> float:
    """Seconds between rounds of upkeep: KNOWR_UPKEEP_INTERVAL, or 5 minutes."""
    try:
        value = float(os.environ.get("KNOWR_UPKEEP_INTERVAL", UPKEEP_INTERVAL))
    except ValueError:
        value = UPKEEP_INTERVAL
    return value if value > 0 else UPKEEP_INTERVAL


async def _run(service: Service, unix: socket.socket, tcp: socket.socket, hosts: tuple[str, ...], ui: "WebUI | None" = None) -> None:
    options: dict[str, Any] = {
        "lifespan": "off",
        "access_log": False,
        "log_config": None,
        "proxy_headers": False,
        "server_header": False,
        "ws": "none",
        "timeout_graceful_shutdown": 10,
    }
    mcp = MCPServer.find(Path(unix.getsockname()).parent / "mcp.sock", Path(unix.getsockname()), tcp.getsockname()[1], service.callers.own_part)
    servers = [
        _Server(uvicorn.Config(build_app(service, local=True, ui=ui), **options)),
        _Server(uvicorn.Config(build_app(service, local=False, hosts=hosts, mcp=mcp), **options)),
    ]

    def stop() -> None:
        for server in servers:
            if server.should_exit:
                server.force_exit = True
            server.should_exit = True

    loop = asyncio.get_running_loop()
    for number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(number, stop)
    service.stop = stop
    threading.Thread(target=service.warm, name="warm", daemon=True).start()
    stopping = threading.Event()
    threading.Thread(target=service.keep_up, args=(stopping, _upkeep_interval()), name="upkeep", daemon=True).start()
    threading.Thread(target=service.health.keep_up, args=(stopping,), name="health", daemon=True).start()
    threading.Thread(target=service.links.keep_up, args=(stopping,), name="links", daemon=True).start()
    log.info("knowr %s serving on %s and port %d", __version__, unix.getsockname(), tcp.getsockname()[1])
    service.logs.did("start", targets=["knowr"])
    if mcp:
        mcp.start()
        service.health.children["MCP server"] = mcp.running
    if ui:
        ui.start()
        service.health.children["web UI"] = ui.running
        log.info("the web UI is on port %d; knowr ui prints its address", ui.port)
    try:
        await asyncio.gather(servers[0].serve([unix]), servers[1].serve([tcp]))
    finally:
        stopping.set()
        if mcp:
            mcp.stop()
        if ui:
            ui.stop()
        service.logs.did("stop", targets=["knowr"])
