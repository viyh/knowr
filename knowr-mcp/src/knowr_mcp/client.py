"""A small client for knowr's API, on its local socket or its port, using only the standard library."""

import http.client
import json
import os
import socket
from typing import Any
from urllib.parse import quote

from knowr_mcp import __version__

SOCKET = "/run/knowr/knowr.sock"
TIMEOUT = 600


class Unreachable(Exception):
    """The service can't be reached on the socket."""


class ServiceError(Exception):
    """The service refused a request; the message is its error."""

    def __init__(self, status: int, message: str, body: dict | None = None):
        self.status = status
        self.body = body or {}
        super().__init__(message)


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = path

    def connect(self) -> None:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(self.timeout)
        try:
            connection.connect(self.socket_path)
        except BaseException:
            connection.close()
            raise
        self.sock = connection


class Client:
    """Sends JSON requests to the service: over its Unix socket, or to a port when given a host and port. With a token,
    it goes with every request that doesn't have one of its own."""

    def __init__(self, path: str | None = None, timeout: float = TIMEOUT, *, port: tuple[str, int] | None = None, token: str | None = None):
        self.path = path or os.environ.get("KNOWR_SOCKET", SOCKET)
        self.port = port
        self.token = token
        self.timeout = timeout

    def get(self, *parts: str, query: str = "") -> Any:
        return self.request("GET", parts, query=query)

    def post(self, *parts: str, body: dict | None = None) -> Any:
        return self.request("POST", parts, body or {})

    def request(
        self, method: str, parts: tuple[str, ...], body: dict | None = None, headers: dict[str, str] | None = None, query: str = ""
    ) -> Any:
        url = "/v0/" + "/".join(quote(part, safe="") for part in parts) + (f"?{query}" if query else "")
        payload = None if body is None else json.dumps(body).encode()
        headers = {"User-Agent": f"knowr-mcp/{__version__}", **({"Authorization": f"Bearer {self.token}"} if self.token else {}), **(headers or {}), **({"Content-Type": "application/json"} if payload is not None else {})}
        if self.port:
            connection: http.client.HTTPConnection = http.client.HTTPConnection(*self.port, timeout=self.timeout)
        else:
            connection = _UnixConnection(self.path, self.timeout)
        where = f"{self.port[0]}:{self.port[1]}" if self.port else self.path
        try:
            connection.request(method, url, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read()
        except PermissionError:
            raise Unreachable(f"no permission to use {self.path}; run as the knowr user") from None
        except (OSError, http.client.HTTPException):
            raise Unreachable(f"can't reach the knowr service at {where}; is it running?") from None
        finally:
            connection.close()
        try:
            parsed = json.loads(data) if data else None
        except ValueError:
            parsed = None
        if response.status >= 400:
            message = parsed.get("error") if isinstance(parsed, dict) else None
            raise ServiceError(response.status, message or f"the service answered {response.status}", parsed if isinstance(parsed, dict) else None)
        return parsed
