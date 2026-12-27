"""Small clients for the service's API, using only the standard library: over the local socket, or over HTTP. Both send a token or a sign-in."""

import http.client
import json
import os
import re
import socket
import ssl
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from knowr import __version__

SOCKET = "/run/knowr/knowr.sock"
TIMEOUT = 600
LOOPBACK = ("localhost", "127.0.0.1", "::1")


def sender(carrier: str, name: str | None = None) -> str:
    """The User-Agent of a request: the program that asks, KNOWR_CLIENT or else name, then the part of knowr that
    carries it, such as knowr-cli."""
    asks = re.sub(r"[^A-Za-z0-9._-]+", "-", os.environ.get("KNOWR_CLIENT") or name or "")
    return " ".join(part for part in (asks, f"{carrier}/{__version__}") if part)


class Unreachable(Exception):
    """The service can't be reached."""


class ServiceError(Exception):
    """The service refused a request; the message is its error."""

    def __init__(self, status: int, message: str, body: dict | None = None):
        self.status = status
        self.body = body or {}
        super().__init__(message)


class UnixConnection(http.client.HTTPConnection):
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
    """Sends JSON requests to the service over its Unix socket."""

    def __init__(self, path: str | None = None, timeout: float = TIMEOUT):
        self.path = path or os.environ.get("KNOWR_SOCKET", SOCKET)
        self.timeout = timeout
        self.where = self.path
        self.agent = sender("knowr-cli")
        self.session: str | None = None
        self.key = credential()

    def get(self, *parts: str, query: dict[str, str] | None = None) -> Any:
        return self.request("GET", parts, query=query)

    def post(self, *parts: str, body: dict | None = None) -> Any:
        return self.request("POST", parts, body or {})

    def delete(self, *parts: str) -> Any:
        return self.request("DELETE", parts)

    def request(self, method: str, parts: tuple[str, ...], body: dict | None = None, query: dict[str, str] | None = None) -> Any:
        url = self._prefix() + "/v0/" + "/".join(quote(part, safe="") for part in parts) + (f"?{urlencode(query)}" if query else "")
        payload = None if body is None else json.dumps(body).encode()
        headers = self._headers()
        if payload is not None:
            headers["Content-Type"] = "application/json"
        connection = self._connection()
        try:
            connection.request(method, url, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read()
        except PermissionError:
            raise Unreachable(f"no permission to use {self.where}; run as the knowr user") from None
        except ssl.SSLCertVerificationError as error:
            raise Unreachable(f"the certificate of {self.where} isn't trusted: {error.verify_message}") from None
        except ssl.SSLError as error:
            raise Unreachable(f"can't make a TLS connection to {self.where}: {error.reason}") from None
        except (OSError, http.client.HTTPException):
            raise Unreachable(f"can't reach the knowr service at {self.where}; is it running?") from None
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

    def _connection(self) -> http.client.HTTPConnection:
        return UnixConnection(self.path, self.timeout)

    def _headers(self) -> dict[str, str]:
        """Who asks: the token or sign-in, and for the access log, the program and the agent's session if there's one."""
        return {"User-Agent": self.agent, **({"Authorization": f"Bearer {self.key}"} if self.key else {}), **({"Knowr-Session": self.session} if self.session else {})}

    def _prefix(self) -> str:
        return ""


class RemoteClient(Client):
    """Sends JSON requests over HTTP with a token: HTTPS with TLS 1.3, or plain HTTP only to loopback. The authorities
    in KNOWR_CA_FILE are trusted as well as the system's."""

    def __init__(self, url: str, token: str, timeout: float = TIMEOUT):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"{url!r} isn't an http or https URL")
        if parts.scheme == "http" and parts.hostname not in LOOPBACK:
            raise ValueError("use https for a knowr service beyond loopback")
        if parts.query or parts.fragment or parts.username or parts.password:
            raise ValueError("the URL can't have a query, fragment, or user name")
        self.host = parts.hostname
        self.port = parts.port
        self.base = parts.path.rstrip("/")
        self.key = token
        self.timeout = timeout
        self.where = url
        self.agent = sender("knowr-cli")
        self.session = None
        self.trust = _trust() if parts.scheme == "https" else None

    def _connection(self) -> http.client.HTTPConnection:
        if self.trust is None:
            return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        return http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=self.trust)

    def _prefix(self) -> str:
        return self.base


def _trust() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    if more := os.environ.get("KNOWR_CA_FILE"):
        try:
            context.load_verify_locations(cafile=more)
        except OSError:
            raise ValueError("KNOWR_CA_FILE isn't a file of PEM certificates") from None
    return context


def sign_in_file() -> Path:
    """Where knowr login keeps this computer's sign-in."""
    return Path(os.environ.get("KNOWR_SIGN_IN_FILE") or Path.home() / ".config" / "knowr" / "sign-in")


def credential() -> str | None:
    """What a program sends to say who it is: the token in KNOWR_TOKEN_FILE or KNOWR_TOKEN, or else the sign-in in
    KNOWR_SIGN_IN or the one that knowr login kept."""
    if os.environ.get("KNOWR_TOKEN_FILE"):
        return token_from(os.environ["KNOWR_TOKEN_FILE"])
    if os.environ.get("KNOWR_TOKEN"):
        return os.environ["KNOWR_TOKEN"].strip()
    if "KNOWR_SIGN_IN" in os.environ:
        return os.environ["KNOWR_SIGN_IN"].strip() or None
    try:
        return sign_in_file().read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeDecodeError, RuntimeError):
        return None


def from_env() -> Client:
    """A remote client when KNOWR_URL is set, with the token in KNOWR_TOKEN_FILE; otherwise the socket client."""
    url = os.environ.get("KNOWR_URL")
    if not url:
        return Client()
    if not os.environ.get("KNOWR_TOKEN_FILE"):
        raise ValueError("KNOWR_URL needs KNOWR_TOKEN_FILE, a file that holds a token")
    return RemoteClient(url, token_from(os.environ["KNOWR_TOKEN_FILE"]))


def token_from(token_file: str) -> str:
    try:
        token = Path(token_file).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise ValueError("can't read KNOWR_TOKEN_FILE") from None
    if not token.startswith("knowr_") or any(character.isspace() for character in token):
        raise ValueError("KNOWR_TOKEN_FILE doesn't hold a knowr token")
    return token
