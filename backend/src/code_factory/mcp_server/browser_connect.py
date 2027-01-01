"""Local browser-based OAuth connect for the MCP ``create_from_ticket`` tool.

When the HTTP MCP OAuth / Web UI is not running, the local STDIO MCP server
runs on the user's machine and shares the encrypted token store. If the
configured user has no Jira or GitHub connection yet (or reauthentication is
required), this module runs the normal OAuth authorization-code flow directly:
it binds a temporary loopback callback listener, opens the system browser,
validates the single-use state, exchanges the code, and persists the encrypted
tokens through the same helpers the Web UI callback routes use.

Only a loopback ``http://`` redirect URI is accepted, and tokens or codes are
never logged or returned in tool output.
"""

from __future__ import annotations

import asyncio
import errno
import inspect
import logging
import os
import socket
import webbrowser
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Protocol, Self
from urllib.parse import parse_qs, urlsplit

from ..core.config import Settings
from ..integrations.connect import (
    complete_atlassian_authorization,
    complete_github_authorization,
)
from ..integrations.errors import IntegrationError, IntegrationNotConfigured
from ..integrations.github.oauth import GitHubOAuthService
from ..integrations.oauth.pkce import states_match

logger = logging.getLogger(__name__)

ConnectProgress = Callable[[float, str], Awaitable[None]]

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_MAX_HEADER_BYTES = 16 * 1024
_MAX_TARGET_CHARS = 8192
_MAX_CODE_CHARS = 4096
_REQUEST_READ_TIMEOUT_SECONDS = 10.0
_CLOSE_TIMEOUT_SECONDS = 2.0
_PORT_UNAVAILABLE_ERRNOS = frozenset(
    {
        errno.EADDRINUSE,
        errno.EACCES,
        getattr(errno, "WSAEADDRINUSE", -1),
        getattr(errno, "WSAEACCES", -1),
    }
)
_PORT_UNAVAILABLE_WINERRORS = frozenset({10013, 10048})


class BrowserConnectError(Exception):
    """A local browser OAuth connection failed; the message is safe to return."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


@dataclass(frozen=True)
class ConnectOutcome:
    """Result of one completed local browser connection."""

    provider: str
    connected: bool = True
    account: str | None = None


class IntegrationConnector(Protocol):
    """Transport-boundary contract for auto-connecting a missing integration."""

    def supports(self, provider: str) -> bool:
        """Return whether this process can connect ``provider`` in a browser."""

    async def connect(
        self,
        provider: str,
        *,
        user_key: str,
        progress: ConnectProgress | None = None,
    ) -> ConnectOutcome:
        """Run the browser flow and persist the user's connection."""


@dataclass(frozen=True)
class _ProviderPlan:
    provider: str
    label: str
    oauth: Any
    redirect_uri: str
    dynamic_redirect: bool


@dataclass(frozen=True)
class _CallbackOutcome:
    code: str | None = None
    error: str | None = None


def _page(title: str, message: str) -> str:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{title}</title></head><body><h1>{title}</h1><p>{message}</p></body></html>"
    )


_SUCCESS_PAGES: dict[str, str] = {
    "Atlassian": _page(
        "Atlassian connected",
        "You can close this window and return to your assistant.",
    ),
    "GitHub": _page(
        "GitHub connected",
        "You can close this window and return to your assistant.",
    ),
}
_DENIED_PAGES: dict[str, str] = {
    "Atlassian": _page(
        "Atlassian was not connected",
        "Authorization was denied or cancelled in the browser. You can close this window.",
    ),
    "GitHub": _page(
        "GitHub was not connected",
        "Authorization was denied or cancelled in the browser. You can close this window.",
    ),
}
_PAGE_BAD_REQUEST = _page("Request rejected", "The authorization response was invalid.")
_PAGE_NOT_FOUND = _page("Not found", "No authorization callback is handled here.")
_PAGE_INVALID_STATE = _page(
    "Authorization could not be verified",
    "The authorization state is invalid or has expired. Close this window and try again.",
)
_PAGE_ALREADY_COMPLETED = _page(
    "Authorization already completed",
    "This callback has already been handled. You can close this window.",
)


def _parse_loopback_redirect(redirect_uri: str) -> tuple[str, int, str] | None:
    """Return ``(host, port, path)`` only for a safe loopback http redirect URI."""
    try:
        parsed = urlsplit(redirect_uri)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme != "http":
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    if parsed.hostname not in _LOOPBACK_HOSTS:
        return None
    if port is None:
        port = 80
    path = parsed.path or "/"
    return parsed.hostname, port, path


def _is_port_unavailable(exc: OSError) -> bool:
    if exc.errno in _PORT_UNAVAILABLE_ERRNOS:
        return True
    winerror = getattr(exc, "winerror", None)
    return winerror in _PORT_UNAVAILABLE_WINERRORS


def _bind_listen_sockets(host: str, port: int) -> list[socket.socket]:
    """Bind every resolved loopback address for ``host:port`` and listen."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    addresses: list[tuple[int, int, int, tuple[Any, ...]]] = []
    seen: set[tuple[int, str]] = set()
    for family, socktype, proto, _, sockaddr in infos:
        key = (family, str(sockaddr[0]))
        if key in seen:
            continue
        seen.add(key)
        addresses.append((family, socktype, proto, sockaddr))
    sockets: list[socket.socket] = []
    last_error: OSError | None = None
    try:
        for family, socktype, proto, sockaddr in addresses:
            sock = socket.socket(family, socktype, proto)
            try:
                if os.name != "nt":
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(sockaddr)
                sock.listen(5)
                sock.setblocking(False)
            except OSError as exc:
                sock.close()
                if _is_port_unavailable(exc):
                    raise
                last_error = exc
                continue
            sockets.append(sock)
    except BaseException:
        for sock in sockets:
            sock.close()
        raise
    if not sockets:
        raise last_error or OSError("No loopback address could be bound.")
    return sockets


def _bind_ephemeral_sockets() -> tuple[list[socket.socket], int]:
    """Bind an IPv4 loopback listener on an OS-assigned port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        sock.listen(5)
        sock.setblocking(False)
        port = int(sock.getsockname()[1])
    except BaseException:
        sock.close()
        raise
    return [sock], port


def _safe_token(value: str | None) -> str | None:
    if not value or len(value) > 64:
        return None
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-")
    if not all(char in allowed for char in value):
        return None
    return value


def _first_param(params: dict[str, list[str]], name: str) -> str | None:
    values = params.get(name)
    if not values:
        return None
    return values[0]


async def _read_http_request(reader: asyncio.StreamReader) -> tuple[str, str] | None:
    """Read an HTTP request line and return ``(method, target)``."""
    data = bytearray()
    while b"\r\n\r\n" not in data:
        chunk = await reader.read(1024)
        if not chunk:
            return None
        data.extend(chunk)
        if len(data) > _MAX_HEADER_BYTES:
            return None
    head = bytes(data).split(b"\r\n\r\n", 1)[0].decode("latin-1", errors="replace")
    lines = head.split("\r\n")
    if not lines:
        return None
    parts = lines[0].split(" ")
    if len(parts) < 2 or len(parts[1]) > _MAX_TARGET_CHARS:
        return None
    return parts[0].upper(), parts[1]


_REASONS = {
    200: "OK",
    400: "Bad Request",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
}


async def _write_http_response(writer: asyncio.StreamWriter, status: int, body: str) -> None:
    payload = body.encode("utf-8")
    reason = _REASONS.get(status, "OK")
    headers = (
        f"HTTP/1.1 {status} {reason}\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(payload)}\r\n"
        "Cache-Control: no-store\r\n"
        "Referrer-Policy: no-referrer\r\n"
        "X-Content-Type-Options: nosniff\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    writer.write(headers + payload)
    await writer.drain()


class _LoopbackCallbackListener:
    """Temporary loopback HTTP listener for a single OAuth callback."""

    def __init__(
        self,
        *,
        sockets: list[socket.socket],
        path: str,
        expected_state: str,
        success_page: str,
        denied_page: str,
    ) -> None:
        self._sockets = sockets
        self._path = path
        self._expected_state = expected_state
        self._success_page = success_page
        self._denied_page = denied_page
        self._servers: list[asyncio.AbstractServer] = []
        self._writers: set[asyncio.StreamWriter] = set()
        self._result: asyncio.Future[_CallbackOutcome] | None = None
        self._completed = False

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def start(self) -> None:
        self._result = asyncio.get_running_loop().create_future()
        try:
            for sock in self._sockets:
                server = await asyncio.start_server(self._handle, sock=sock)
                self._servers.append(server)
        except BaseException:
            await self.close()
            raise

    async def wait(self, timeout: float) -> _CallbackOutcome:
        assert self._result is not None
        return await asyncio.wait_for(self._result, timeout=timeout)

    async def close(self) -> None:
        servers = list(self._servers)
        self._servers.clear()
        for server in servers:
            server.close()
        for writer in list(self._writers):
            try:
                writer.close()
            except Exception:  # noqa: BLE001 - best effort shutdown
                pass
        for sock in self._sockets:
            try:
                sock.close()
            except Exception:  # noqa: BLE001 - best effort shutdown
                pass
        for server in servers:
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=_CLOSE_TIMEOUT_SECONDS)
            except Exception:  # noqa: BLE001 - best effort shutdown
                pass

    def _finish(self, outcome: _CallbackOutcome) -> None:
        if self._result is not None and not self._result.done():
            self._result.set_result(outcome)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            request = await asyncio.wait_for(
                _read_http_request(reader), timeout=_REQUEST_READ_TIMEOUT_SECONDS
            )
            if request is None:
                await _write_http_response(writer, 400, _PAGE_BAD_REQUEST)
                return
            method, target = request
            if method != "GET":
                await _write_http_response(writer, 405, _PAGE_BAD_REQUEST)
                return
            parsed = urlsplit(target)
            if parsed.path != self._path:
                await _write_http_response(writer, 404, _PAGE_NOT_FOUND)
                return
            params = parse_qs(parsed.query, keep_blank_values=True)
            if not states_match(self._expected_state, _first_param(params, "state")):
                await _write_http_response(writer, 400, _PAGE_INVALID_STATE)
                return
            if self._completed:
                await _write_http_response(writer, 409, _PAGE_ALREADY_COMPLETED)
                return
            self._completed = True
            error = _first_param(params, "error")
            code = _first_param(params, "code")
            if error:
                await _write_http_response(writer, 200, self._denied_page)
                self._finish(_CallbackOutcome(error=_safe_token(error) or "error"))
                return
            if not code or len(code) > _MAX_CODE_CHARS:
                await _write_http_response(writer, 400, _PAGE_BAD_REQUEST)
                self._finish(_CallbackOutcome(error="missing_code"))
                return
            await _write_http_response(writer, 200, self._success_page)
            self._finish(_CallbackOutcome(code=code))
        except Exception:  # noqa: BLE001 - malformed callbacks must not crash the flow
            pass
        finally:
            self._writers.discard(writer)
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=_CLOSE_TIMEOUT_SECONDS)
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass


async def _notify(progress: ConnectProgress | None, percent: float, message: str) -> None:
    if progress is None:
        return
    try:
        await progress(percent, message)
    except Exception:  # noqa: BLE001 - progress is advisory
        pass


def _from_integration_error(label: str, exc: IntegrationError) -> BrowserConnectError:
    if isinstance(exc, IntegrationNotConfigured):
        return BrowserConnectError(
            "oauth_connect_unavailable",
            exc.message,
            details={"reason": exc.code},
        )
    return BrowserConnectError(
        "oauth_connect_failed",
        exc.message or f"{label} authorization failed.",
        details={"reason": exc.code},
    )


class LocalBrowserConnector:
    """Connect the local user's Jira or GitHub account through the browser."""

    def __init__(
        self,
        *,
        settings: Settings,
        app_state: Any,
        open_browser: Callable[[str], Any] | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self._settings = settings
        self._state = app_state
        self._open_browser = open_browser or webbrowser.open
        self._timeout = (
            timeout_seconds if timeout_seconds is not None else settings.mcp_connect_timeout_seconds
        )

    def supports(self, provider: str) -> bool:
        try:
            self._plan(provider)
        except BrowserConnectError:
            return False
        return True

    def _plan(self, provider: str) -> _ProviderPlan:
        settings = self._settings
        if provider == "atlassian":
            oauth = getattr(self._state, "atlassian_oauth", None)
            if oauth is None or not settings.atlassian_configured:
                raise BrowserConnectError(
                    "oauth_connect_unavailable",
                    "Atlassian is not configured for browser connection.",
                )
            if settings.atlassian_auth_mode == "3lo":
                return _ProviderPlan(
                    provider="atlassian",
                    label="Atlassian",
                    oauth=oauth,
                    redirect_uri=settings.atlassian_3lo_redirect_uri,
                    dynamic_redirect=False,
                )
            return _ProviderPlan(
                provider="atlassian",
                label="Atlassian",
                oauth=oauth,
                redirect_uri=settings.atlassian_redirect_uri,
                dynamic_redirect=not settings.atlassian_client_id,
            )
        if provider == "github":
            oauth = getattr(self._state, "github_oauth", None)
            if not isinstance(oauth, GitHubOAuthService):
                raise BrowserConnectError(
                    "oauth_connect_unavailable",
                    "GitHub browser connection requires the GitHub OAuth App mode.",
                )
            if not settings.github_client_id or settings.github_client_secret is None:
                raise BrowserConnectError(
                    "oauth_connect_unavailable",
                    "GitHub OAuth is not configured. Set CODE_FACTORY_GITHUB_CLIENT_ID and "
                    "CODE_FACTORY_GITHUB_CLIENT_SECRET.",
                )
            return _ProviderPlan(
                provider="github",
                label="GitHub",
                oauth=oauth,
                redirect_uri=settings.github_redirect_uri,
                dynamic_redirect=False,
            )
        raise BrowserConnectError(
            "oauth_connect_unsupported",
            f"Unsupported integration provider: {provider}.",
        )

    async def connect(
        self,
        provider: str,
        *,
        user_key: str,
        progress: ConnectProgress | None = None,
    ) -> ConnectOutcome:
        plan = self._plan(provider)
        listener, pending = self._open_listener(plan)
        await listener.start()
        try:
            await _notify(progress, 8, f"Opening the browser to connect {plan.label}")
            try:
                auth_url = plan.oauth.build_authorization_url(pending)
                if inspect.isawaitable(auth_url):
                    auth_url = await auth_url
            except IntegrationError as exc:
                raise _from_integration_error(plan.label, exc) from exc
            opened = False
            try:
                opened = bool(self._open_browser(auth_url))
            except Exception:  # noqa: BLE001 - browser launch is best effort
                opened = False
            if not opened:
                await _notify(
                    progress,
                    9,
                    f"Open this URL in a browser to connect {plan.label}: {auth_url}",
                )
            await _notify(progress, 10, f"Waiting for {plan.label} authorization in the browser")
            try:
                callback = await listener.wait(self._timeout)
            except TimeoutError:
                raise BrowserConnectError(
                    "oauth_connect_timeout",
                    (
                        f"Timed out waiting for {plan.label} authorization in the browser. "
                        "Run the tool again to retry."
                    ),
                ) from None
            if callback.error:
                if callback.error == "access_denied":
                    raise BrowserConnectError(
                        "oauth_denied",
                        f"{plan.label} authorization was denied or cancelled.",
                    )
                if callback.error == "missing_code":
                    raise BrowserConnectError(
                        "oauth_code_missing",
                        f"{plan.label} did not return an authorization code.",
                    )
                raise BrowserConnectError(
                    "oauth_connect_failed",
                    f"{plan.label} authorization failed.",
                    details={"reason": callback.error},
                )
            if not callback.code:
                raise BrowserConnectError(
                    "oauth_code_missing",
                    f"{plan.label} did not return an authorization code.",
                )
            account = await self._complete(
                plan,
                user_key=user_key,
                pending=pending,
                code=callback.code,
            )
            await _notify(progress, 14, f"{plan.label} connected; continuing launch")
            logger.info(
                "mcp_browser_oauth_connected",
                extra={"context": {"provider": provider}},
            )
            return ConnectOutcome(provider=provider, connected=True, account=account)
        finally:
            await listener.close()

    def _open_listener(self, plan: _ProviderPlan) -> tuple[_LoopbackCallbackListener, Any]:
        parsed = _parse_loopback_redirect(plan.redirect_uri)
        if parsed is None:
            raise BrowserConnectError(
                "oauth_connect_unavailable",
                f"{plan.label} needs a loopback http:// redirect URI for browser connection.",
            )
        host, port, path = parsed
        redirect_uri = plan.redirect_uri
        try:
            sockets = _bind_listen_sockets(host, port)
        except OSError:
            if not plan.dynamic_redirect:
                raise BrowserConnectError(
                    "oauth_redirect_port_unavailable",
                    (
                        f"The local callback port {port} for {plan.label} is already in use. "
                        "Stop the process using that port (for example the Code Factory "
                        "backend) and try again."
                    ),
                ) from None
            try:
                sockets, port = _bind_ephemeral_sockets()
            except OSError:
                raise BrowserConnectError(
                    "oauth_connect_failed",
                    f"Could not start the local {plan.label} callback listener.",
                ) from None
            redirect_uri = f"http://127.0.0.1:{port}{path}"
        if redirect_uri == plan.redirect_uri:
            pending = plan.oauth.new_pending()
        else:
            pending = plan.oauth.new_pending(redirect_uri=redirect_uri)
        try:
            listener = _LoopbackCallbackListener(
                sockets=sockets,
                path=path,
                expected_state=str(pending.state),
                success_page=_SUCCESS_PAGES[plan.label],
                denied_page=_DENIED_PAGES[plan.label],
            )
        except BaseException:
            for sock in sockets:
                sock.close()
            raise
        return listener, pending

    async def _complete(
        self,
        plan: _ProviderPlan,
        *,
        user_key: str,
        pending: Any,
        code: str,
    ) -> str | None:
        state = self._state
        try:
            if plan.provider == "atlassian":
                await complete_atlassian_authorization(
                    settings=self._settings,
                    oauth=plan.oauth,
                    tokens=state.tokens,
                    adapter=getattr(state, "atlassian", None),
                    users=getattr(state, "users", None),
                    user_key=user_key,
                    pending=pending,
                    code=code,
                )
                return None
            user = await complete_github_authorization(
                settings=self._settings,
                oauth=plan.oauth,
                tokens=state.tokens,
                adapter=getattr(state, "github", None),
                users=getattr(state, "users", None),
                user_key=user_key,
                pending=pending,
                code=code,
            )
            return user.login
        except IntegrationError as exc:
            raise _from_integration_error(plan.label, exc) from exc
