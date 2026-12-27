"""Pure ASGI localhost security guard for Host, Origin, Sec-Fetch-Site, and JSON writes."""

from __future__ import annotations

import json
from collections.abc import Iterable
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Receive, Scope, Send

ALLOWED_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
ALLOWED_SEC_FETCH_SITES: frozenset[str] = frozenset({"same-origin", "same-site", "none"})
MUTATING_HTTP_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
DEFAULT_DEV_UI_PORT: int = 5173

_HOST_FORBIDDEN_CHARS: frozenset[str] = frozenset({"@", "/", "\\", "?", "#", "%"})
_ORIGIN_FORBIDDEN_CHARS: frozenset[str] = frozenset({"@", "\\", "?", "#", "%"})


def _has_whitespace_or_control(value: str) -> bool:
    return not value.isascii() or any(
        ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value
    )


def _validate_tcp_port(port: int, *, label: str) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"Invalid {label} {port!r}; expected int in 1..65535")
    return port


def validate_port_allowlist(ports: Iterable[int]) -> frozenset[int]:
    """Validate and freeze an allowlist of TCP port numbers (1..65535)."""
    validated: set[int] = set()
    for port in ports:
        validated.add(_validate_tcp_port(port, label="allowed origin port"))
    return frozenset(validated)


def build_allowed_origin_ports(
    bind_port: int,
    dev_ui_port: int = DEFAULT_DEV_UI_PORT,
) -> frozenset[int]:
    """Build the dynamic allowlisted browser Origin port set ``{bind_port, dev_ui_port}``."""
    valid_bind_port = _validate_tcp_port(bind_port, label="bind_port")
    valid_dev_ui_port = _validate_tcp_port(dev_ui_port, label="dev_ui_port")
    return frozenset({valid_bind_port, valid_dev_ui_port})


DEFAULT_ALLOWED_ORIGIN_PORTS: frozenset[int] = build_allowed_origin_ports(8000, DEFAULT_DEV_UI_PORT)


def _extract_ascii_headers(
    raw_headers: Iterable[tuple[bytes, bytes]],
    target_name: bytes,
) -> list[str] | None:
    """Extract ASCII header values matching target_name; return None on non-ASCII/control bytes."""
    values: list[str] = []
    for raw_name, raw_value in raw_headers:
        if raw_name.lower() == target_name:
            try:
                decoded = raw_value.decode("ascii")
            except UnicodeDecodeError:
                return None
            if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in decoded):
                return None
            values.append(decoded)
    return values


def is_valid_localhost_host(host: str) -> bool:
    """Return True iff Host is an exact loopback authority with an optional valid port."""
    if not host or _has_whitespace_or_control(host):
        return False
    if any(ch in _HOST_FORBIDDEN_CHARS for ch in host):
        return False

    try:
        parsed = urlsplit(f"http://{host}")
        port = parsed.port
    except ValueError:
        return False

    if parsed.scheme != "http":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path != "" or parsed.query != "" or parsed.fragment != "":
        return False

    hostname = parsed.hostname
    if hostname not in ALLOWED_LOOPBACK_HOSTS:
        return False

    expected_host = "[::1]" if hostname == "::1" else hostname
    if port is None:
        return host.lower() == expected_host
    if not (1 <= port <= 65535):
        return False
    return host.lower() == f"{expected_host}:{port}"


def is_valid_localhost_origin(
    origin: str,
    allowed_ports: frozenset[int] = DEFAULT_ALLOWED_ORIGIN_PORTS,
) -> bool:
    """Return True iff Origin is an http loopback origin on an explicit allowlisted port."""
    if not origin or _has_whitespace_or_control(origin):
        return False
    if any(ch in _ORIGIN_FORBIDDEN_CHARS for ch in origin):
        return False

    try:
        parsed = urlsplit(origin)
        port = parsed.port
    except ValueError:
        return False

    if parsed.scheme != "http":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path != "" or parsed.query != "" or parsed.fragment != "":
        return False

    hostname = parsed.hostname
    if hostname not in ALLOWED_LOOPBACK_HOSTS:
        return False
    if port is None or port not in allowed_ports:
        return False

    expected_host = "[::1]" if hostname == "::1" else hostname
    return origin.lower() == f"http://{expected_host}:{port}"


def is_allowed_sec_fetch_site(value: str) -> bool:
    """Return True iff every Sec-Fetch-Site token is in {same-origin, same-site, none}."""
    if not value.isascii():
        return False
    tokens = [part.strip().lower() for part in value.split(",")]
    if not tokens or any(not token for token in tokens):
        return False
    return all(token in ALLOWED_SEC_FETCH_SITES for token in tokens)


def is_json_content_type(value: str) -> bool:
    """Return True iff the Content-Type media type (before optional ';') is application/json."""
    if not value or not value.isascii():
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    media_type = value.split(";", 1)[0].strip().lower()
    return media_type == "application/json"


async def _send_json_error_http(
    send: Send,
    *,
    status: int,
    detail: str,
    is_head: bool,
) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send(
        {
            "type": "http.response.body",
            "body": b"" if is_head else body,
            "more_body": False,
        }
    )


class LocalhostGuardMiddleware:
    """Pure ASGI middleware enforcing loopback Host, Origin port allowlist, Sec-Fetch-Site, and JSON writes.

    For any mutating HTTP method (``POST``, ``PUT``, ``PATCH``, ``DELETE``):
    - Requires exactly one valid allowlisted ``Origin`` header (missing ``Origin`` returns 403
      even when ``Sec-Fetch-Site: same-site``).
    - Requires exactly one ``Content-Type`` header whose media type (before optional ``;``)
      lowercases to ``application/json`` (otherwise returns 415 Unsupported Media Type).

    Never emits ``Access-Control-Allow-*`` headers and passes valid requests straight through
    without wrapping or buffering ``receive``/``send`` so SSE streams flush immediately.
    """  # noqa: E501

    def __init__(
        self,
        app: ASGIApp,
        *,
        allowed_origin_ports: Iterable[int] = DEFAULT_ALLOWED_ORIGIN_PORTS,
        public_origins: Iterable[str] = (),
    ) -> None:
        """``public_origins`` adds the exact browser addresses of a self-hosted server."""
        self._app = app
        self._public_origins = frozenset(public_origins)
        self._public_hosts = frozenset(origin.split("://", 1)[1] for origin in self._public_origins)
        self._allowed_origin_ports = validate_port_allowlist(allowed_origin_ports)

    @property
    def allowed_origin_ports(self) -> frozenset[int]:
        """Allowlisted TCP ports accepted in browser Origin headers."""
        return self._allowed_origin_ports

    def _validate_request_headers(
        self,
        raw_headers: Iterable[tuple[bytes, bytes]],
        *,
        require_origin: bool = False,
        require_json_content_type: bool = False,
        allow_cross_site: bool = False,
    ) -> tuple[int, str] | None:
        headers = list(raw_headers)

        host_values = _extract_ascii_headers(headers, b"host")
        if host_values is None or len(host_values) != 1:
            return (403, "Forbidden Host header")
        if (
            not is_valid_localhost_host(host_values[0])
            and host_values[0].lower() not in self._public_hosts
        ):
            return (403, "Forbidden Host header")

        origin_values = _extract_ascii_headers(headers, b"origin")
        if origin_values is None or len(origin_values) > 1:
            return (403, "Forbidden Origin header")
        if require_origin and len(origin_values) != 1:
            return (403, "Missing required Origin header")
        if (
            len(origin_values) == 1
            and origin_values[0] not in self._public_origins
            and not is_valid_localhost_origin(origin_values[0], self._allowed_origin_ports)
        ):
            return (403, "Forbidden Origin header")

        sec_fetch_values = _extract_ascii_headers(headers, b"sec-fetch-site")
        if sec_fetch_values is None:
            return (403, "Forbidden Sec-Fetch-Site header")
        for value in () if allow_cross_site else sec_fetch_values:
            if not is_allowed_sec_fetch_site(value):
                return (403, "Forbidden Sec-Fetch-Site header")

        if require_json_content_type:
            content_type_values = _extract_ascii_headers(headers, b"content-type")
            if content_type_values is None or len(content_type_values) != 1:
                return (415, "Unsupported Media Type; expected Content-Type: application/json")
            if not is_json_content_type(content_type_values[0]):
                return (415, "Unsupported Media Type; expected Content-Type: application/json")

        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return

        raw_headers: Iterable[tuple[bytes, bytes]] = scope.get("headers", ())
        if scope_type == "http":
            method = str(scope.get("method", "")).upper()
            is_mutating = method in MUTATING_HTTP_METHODS
            # A link in a Telegram message opens the interface from another site.
            is_interface = (
                bool(self._public_origins)
                and method in ("GET", "HEAD")
                and not str(scope.get("path", "")).startswith("/api")
            )
            rejection = self._validate_request_headers(
                raw_headers,
                require_origin=is_mutating,
                require_json_content_type=is_mutating,
                allow_cross_site=is_interface,
            )
            if rejection is not None:
                status, detail = rejection
                await _send_json_error_http(
                    send,
                    status=status,
                    detail=detail,
                    is_head=method == "HEAD",
                )
                return
        else:
            rejection = self._validate_request_headers(raw_headers)
            if rejection is not None:
                _, detail = rejection
                await send({"type": "websocket.close", "code": 1008, "reason": detail})
                return

        await self._app(scope, receive, send)


__all__ = [
    "ALLOWED_LOOPBACK_HOSTS",
    "ALLOWED_SEC_FETCH_SITES",
    "DEFAULT_ALLOWED_ORIGIN_PORTS",
    "DEFAULT_DEV_UI_PORT",
    "MUTATING_HTTP_METHODS",
    "LocalhostGuardMiddleware",
    "build_allowed_origin_ports",
    "is_allowed_sec_fetch_site",
    "is_json_content_type",
    "is_valid_localhost_host",
    "is_valid_localhost_origin",
    "validate_port_allowlist",
]
