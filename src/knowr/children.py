"""The programs the service runs as child processes: the web UI on a port of its own, and the MCP adapter on a socket."""

import contextlib
import http.client
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

from knowr.client import UnixConnection
from knowr.service import StartError, log


class Child:
    """A program the service runs as a child process, started again when it's needed and has stopped."""

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def __init__(self, name: str, command: list[str], env: dict[str, str]):
        self.name = name
        self.command = command
        self.env = {**os.environ, **env}
        self.process: subprocess.Popen | None = None
        self.lock = threading.Lock()

    def start(self) -> None:
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                return
            if self.process is not None:
                log.warning("%s stopped with status %s; starting it again", self.name, self.process.returncode)
            self.clean()
            self.process = subprocess.Popen(self.command, env=self.env, stdin=subprocess.DEVNULL)

    def stop(self) -> None:
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                return
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.clean()

    def clean(self) -> None:
        """Removes what a stopped process leaves behind."""


class WebUI(Child):
    """knowr-ui, the web UI, on a port of its own. It calls the local socket for people who have signed in."""

    def __init__(self, command: str, api_socket: Path, port: int, sessions: Path):
        super().__init__("the web UI", [command, "--port", str(port), "--sessions", str(sessions)], {"KNOWR_SOCKET": str(api_socket)})
        self.port = port

    @classmethod
    def from_env(cls, api_socket: Path, api_port: int, sessions: Path) -> "WebUI | None":
        """The web UI on the port KNOWR_UI_PORT names, or None when it isn't set."""
        text = os.environ.get("KNOWR_UI_PORT")
        if not text:
            return None
        if not text.isdigit() or not 0 < int(text) < 65536 or int(text) == api_port:
            raise StartError("KNOWR_UI_PORT must be a port number other than KNOWR_PORT")
        command = shutil.which("knowr-ui")
        if command is None:
            raise StartError("KNOWR_UI_PORT is set, but the knowr-ui package isn't installed")
        return cls(command, api_socket, int(text), sessions)


class Adapter(Child):
    """knowr-mcp serving MCP over HTTP on its own socket, as a child process. The port passes /mcp to it after its
    checks, and the adapter's tools call the port with the caller's token. A request that finds it stopped starts it
    again."""

    WAIT = 15.0
    TIMEOUT = 600.0

    def __init__(self, command: str, path: Path, api_socket: Path, port: int):
        super().__init__("the MCP adapter", [command, "--http", str(path)], {"KNOWR_SOCKET": str(api_socket), "KNOWR_PORT": str(port)})
        self.path = path

    @classmethod
    def find(cls, path: Path, api_socket: Path, port: int) -> "Adapter | None":
        command = shutil.which("knowr-mcp")
        if command is None:
            log.info("MCP over HTTP is off: the knowr-mcp package isn't installed")
            return None
        return cls(command, path, api_socket, port)

    def clean(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    def forward(self, method: str, headers: dict[str, str], body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        """Passes one request to the adapter and returns its status, headers, and body."""
        self.start()
        deadline = time.monotonic() + self.WAIT
        while not self.path.exists():
            if time.monotonic() >= deadline or (self.process is not None and self.process.poll() is not None):
                raise ConnectionRefusedError(f"the MCP adapter didn't open {self.path}")
            time.sleep(0.05)
        connection = UnixConnection(str(self.path), self.TIMEOUT)
        try:
            connection.request(method, "/mcp", body=body or None, headers=headers)
            response = connection.getresponse()
            return response.status, response.getheaders(), response.read()
        finally:
            connection.close()
