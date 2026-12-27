"""Domain models, strict validators, and redact-before-truncate helpers for M6a MCP."""

from __future__ import annotations

import json
import math
import re
import socket
from collections.abc import Iterable, Mapping
from ipaddress import IPv4Address, IPv6Address
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from faren.fetch.ssrf import (
    FetchPolicy,
    SSRFBlockedError,
    _is_plain_loopback,
    _normalize_dns_hostname,
    classify_ip_blocked,
)
from faren.llm.redaction import redact_secrets
from faren.sources.models import is_forbidden_secret_header_name
from faren.storage.repositories import (
    MCP_SERVER_DISCOVERED_TOOLS_MAX_BYTES,
    MCP_SERVER_LAST_ERROR_MAX_CHARS,
    MCP_TOOL_CALL_ARGS_MAX_BYTES,
    MCP_TOOL_CALL_ERROR_MAX_BYTES,
    MCP_TOOL_CALL_RESULT_MAX_BYTES,
    McpServerRow,
    McpToolPolicy,
)
from faren.time import UtcDatetime

McpTransport = Literal["streamable_http"]

MCP_PROTOCOL_VERSION: str = "2025-03-26"
MCP_MAX_DISCOVERED_TOOLS: int = 100
MCP_MAX_LIST_PAGES: int = 5
MCP_MAX_RESPONSE_BYTES: int = 2 * 1024 * 1024
MCP_TOOL_DESCRIPTION_MAX_CHARS: int = 500
MCP_TOOL_SCHEMA_MAX_BYTES: int = 16_384
MCP_DISCOVERED_TOOLS_MAX_BYTES: int = MCP_SERVER_DISCOVERED_TOOLS_MAX_BYTES
MCP_SESSION_ID_MAX_LEN: int = 256
MCP_MAX_SERVER_NAME_LEN: int = 120

MCP_TOOL_NAME_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9._:-]{1,128}$", re.ASCII)
MCP_AUTH_PREFIX_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9._-]{0,32}$", re.ASCII)
MCP_HEADER_NAME_RE: re.Pattern[str] = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,128}$", re.ASCII)

VALID_MCP_TOOL_POLICIES: frozenset[str] = frozenset({"disabled", "read_only", "require_approval"})


def _has_whitespace_or_control(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in value)


def _is_legacy_ipv4_shorthand(host: str) -> bool:
    try:
        socket.inet_aton(host)
    except OSError:
        return False
    return True


def validate_mcp_tool_name(name: str) -> str:
    """Validate an MCP tool name against ``^[A-Za-z0-9._:-]{1,128}$``."""
    if not isinstance(name, str) or MCP_TOOL_NAME_RE.fullmatch(name) is None:
        raise ValueError(
            f"Invalid MCP tool name {name!r}; expected 1-128 ASCII chars matching "
            "'^[A-Za-z0-9._:-]{1,128}$'"
        )
    return name


def validate_mcp_auth_prefix(prefix: str) -> str:
    """Validate optional MCP auth header prefix (``^[A-Za-z0-9._-]{0,32}$``)."""
    if not isinstance(prefix, str) or MCP_AUTH_PREFIX_RE.fullmatch(prefix) is None:
        raise ValueError(
            f"Invalid auth_prefix {prefix!r}; expected 0-32 ASCII chars matching "
            "'^[A-Za-z0-9._-]{0,32}$'"
        )
    return prefix


def validate_mcp_auth_header_name(header_name: str) -> str:
    """Validate MCP auth header name (reject forbidden hop-by-hop, Host, Cookie, CRLF)."""
    if not isinstance(header_name, str) or MCP_HEADER_NAME_RE.fullmatch(header_name) is None:
        raise ValueError(f"Invalid HTTP auth_header_name {header_name!r}")
    if is_forbidden_secret_header_name(header_name):
        raise ValueError(f"HTTP header {header_name!r} is forbidden for MCP auth")
    if header_name.strip().lower() == "cookie":
        raise ValueError("HTTP header 'Cookie' is not permitted for MCP server auth")
    return header_name


def validate_mcp_session_id(session_id: str) -> str:
    """Validate ``Mcp-Session-Id`` as printable ASCII ``0x21..0x7E``, length ``1..256``."""
    if not isinstance(session_id, str) or not (1 <= len(session_id) <= MCP_SESSION_ID_MAX_LEN):
        raise ValueError(
            f"Mcp-Session-Id must be 1-{MCP_SESSION_ID_MAX_LEN} printable ASCII characters"
        )
    if any(not (0x21 <= ord(ch) <= 0x7E) for ch in session_id):
        raise ValueError("Mcp-Session-Id contains whitespace or non-printable ASCII characters")
    return session_id


def validate_mcp_endpoint_url_static(
    url: str,
    *,
    policy: FetchPolicy,
    self_bind_port: int | None = None,
) -> str:
    """Statically validate an MCP Streamable HTTP endpoint URL without DNS I/O (M1/C3)."""
    if not isinstance(url, str) or not url or _has_whitespace_or_control(url):
        raise ValueError("endpoint_url must be non-empty without whitespace or control characters")

    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise ValueError(f"Malformed endpoint_url: {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(
            f"Unsupported endpoint_url scheme {parsed.scheme!r} (only https:// for remote or "
            "allowlisted dev loopback http:// is permitted)"
        )
    if not parsed.netloc:
        raise ValueError("endpoint_url is missing authority/host")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("endpoint_url must not contain userinfo '@'")
    if "\\" in parsed.netloc:
        raise ValueError("endpoint_url must not contain backslashes in authority")
    if parsed.netloc.endswith(":"):
        raise ValueError("endpoint_url has an empty port in authority")

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in endpoint_url: {exc}") from exc

    default_port = 443 if scheme == "https" else 80
    if explicit_port is not None:
        if not (1 <= explicit_port <= 65535):
            raise ValueError(f"Port out of range ({explicit_port}) in endpoint_url")
        port = explicit_port
    else:
        port = default_port

    raw_hostname = parsed.hostname
    if not raw_hostname:
        raise ValueError("endpoint_url is missing hostname")
    if "%" in raw_hostname:
        raise ValueError("endpoint_url must not contain percent-encoded or scoped hosts")

    is_ipv6_literal = parsed.netloc.startswith("[")
    literal_ip: IPv4Address | IPv6Address | None = None
    if is_ipv6_literal:
        try:
            literal_ip = IPv6Address(raw_hostname)
        except ValueError as exc:
            raise ValueError(f"Invalid IPv6 literal {raw_hostname!r} in endpoint_url") from exc
    else:
        try:
            ascii_host = _normalize_dns_hostname(url, raw_hostname)
        except SSRFBlockedError as exc:
            raise ValueError(f"Invalid hostname in endpoint_url: {exc.reason}") from exc

        if ascii_host == "localhost" or ascii_host.endswith(".localhost"):
            raise ValueError(
                "Hostname 'localhost' is blocked (use an allowlisted literal loopback IP:port "
                "for local dev servers)"
            )

        try:
            literal_ip = IPv4Address(ascii_host)
        except ValueError:
            if _is_legacy_ipv4_shorthand(ascii_host):
                raise ValueError(
                    f"Non-canonical numeric IP literal {raw_hostname!r} is blocked in endpoint_url"
                ) from None

    is_allowed_loopback = False
    if literal_ip is not None:
        canonical_ip = str(literal_ip)
        if _is_plain_loopback(literal_ip) and self_bind_port is not None and port == self_bind_port:
            raise ValueError(
                f"endpoint_url port {port} targets FarenAI's own loopback port and is blocked"
            )
        block_reason = classify_ip_blocked(literal_ip)
        if block_reason is not None:
            if _is_plain_loopback(literal_ip) and (canonical_ip, port) in policy.dev_loopback_allow:
                is_allowed_loopback = True
            else:
                raise ValueError(f"endpoint_url IP {canonical_ip!r} is blocked ({block_reason})")
        elif _is_plain_loopback(literal_ip) and (canonical_ip, port) in policy.dev_loopback_allow:
            is_allowed_loopback = True

    if scheme != "https" and not is_allowed_loopback:
        raise ValueError(
            "Remote MCP endpoint_url must use https:// (plain http:// is only allowed for "
            "configured dev loopback origins)"
        )
    return url


def redact_and_truncate_utf8(
    text: str,
    *,
    max_bytes: int,
    secrets: Iterable[str] = (),
) -> str:
    """Scrub secrets FIRST, then bound cleanly to ``<= max_bytes`` UTF-8 bytes (I1/M3)."""
    scrubbed = redact_secrets(text, secrets)
    encoded = scrubbed.encode("utf-8")
    if len(encoded) <= max_bytes:
        return scrubbed
    if max_bytes <= 3:
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    trimmed = encoded[: max_bytes - 3].decode("utf-8", errors="ignore")
    return f"{trimmed}..."


def redact_and_truncate_chars(
    text: str,
    *,
    max_chars: int,
    secrets: Iterable[str] = (),
) -> str:
    """Scrub secrets FIRST, then bound cleanly to ``<= max_chars`` Unicode characters."""
    scrubbed = redact_secrets(text, secrets)
    if len(scrubbed) <= max_chars:
        return scrubbed
    if max_chars <= 3:
        return scrubbed[:max_chars]
    return f"{scrubbed[: max_chars - 3]}..."


def required_tool_params(input_schema: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the top-level parameters an MCP tool cannot run without."""
    raw = input_schema.get("required")
    if not isinstance(raw, list):
        return ()
    return tuple(name for name in raw if isinstance(name, str) and name.strip())


def missing_tool_params(
    input_schema: Mapping[str, Any], arguments: Mapping[str, Any]
) -> tuple[str, ...]:
    """Return required parameters that ``arguments`` leaves out or blank."""
    return tuple(
        name
        for name in required_tool_params(input_schema)
        if arguments.get(name) is None
        or (isinstance(arguments[name], str) and not arguments[name].strip())
    )


def serialize_bounded_redacted_args(
    arguments: dict[str, Any],
    *,
    secrets: Iterable[str] = (),
    max_bytes: int = MCP_TOOL_CALL_ARGS_MAX_BYTES,
) -> str:
    """Validate JSON-object ``arguments`` fits in ``max_bytes``, then redact before storing."""
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be a JSON object")
    try:
        raw_json = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Tool arguments must be valid finite JSON: {exc}") from exc
    if len(raw_json.encode("utf-8")) > max_bytes:
        raise ValueError(f"Tool arguments exceed maximum size ({max_bytes} UTF-8 bytes)")

    scrubbed_json = redact_secrets(raw_json, secrets)
    if len(scrubbed_json.encode("utf-8")) <= max_bytes:
        try:
            parsed = json.loads(scrubbed_json)
            if isinstance(parsed, dict):
                return scrubbed_json
        except ValueError:
            pass
    # Fallback: preserve valid JSON object even if redaction expanded size or broke quoting.
    fallback = json.dumps({"_redacted": True}, separators=(",", ":"))
    return fallback


class McpDiscoveredTool(BaseModel):
    """Sanitized metadata for one MCP tool discovered from ``tools/list``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    read_only_hint: bool | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return validate_mcp_tool_name(value)

    @field_validator("description")
    @classmethod
    def _check_description(cls, value: str) -> str:
        if len(value) > MCP_TOOL_DESCRIPTION_MAX_CHARS:
            raise ValueError(f"description exceeds {MCP_TOOL_DESCRIPTION_MAX_CHARS} characters")
        return value

    @field_validator("input_schema")
    @classmethod
    def _check_input_schema(cls, value: dict[str, Any]) -> dict[str, Any]:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) > MCP_TOOL_SCHEMA_MAX_BYTES:
            raise ValueError(
                f"input_schema exceeds maximum size ({MCP_TOOL_SCHEMA_MAX_BYTES} UTF-8 bytes)"
            )
        return value


class McpServerRecord(BaseModel):
    """Hydrated MCP server configuration, discovered tools, and default-deny tool policies."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    server_id: str
    name: str
    transport: McpTransport = "streamable_http"
    endpoint_url: str
    auth_secret_name: str | None = None
    auth_header_name: str = "Authorization"
    auth_prefix: str = ""
    enabled: bool = True
    timeout_s: float = 15.0
    discovered_tools: list[McpDiscoveredTool] = Field(default_factory=list)
    tool_policies: dict[str, McpToolPolicy] = Field(default_factory=dict)
    last_discovered_at: UtcDatetime | None = None
    last_error: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @classmethod
    def from_row(cls, row: McpServerRow) -> McpServerRecord:
        raw_tools = json.loads(row.discovered_tools_json)
        tools: list[McpDiscoveredTool] = []
        if isinstance(raw_tools, list):
            for item in raw_tools:
                if isinstance(item, dict):
                    tools.append(McpDiscoveredTool.model_validate(item))
        raw_policies = json.loads(row.tool_policies_json)
        policies: dict[str, McpToolPolicy] = {}
        if isinstance(raw_policies, dict):
            for k, v in raw_policies.items():
                if isinstance(k, str) and v in VALID_MCP_TOOL_POLICIES:
                    policies[k] = cast(McpToolPolicy, v)
        # Ensure every discovered tool has an explicit default-deny policy entry.
        effective_policies: dict[str, McpToolPolicy] = {
            tool.name: policies.get(tool.name, "disabled") for tool in tools
        }
        return cls(
            server_id=row.server_id,
            name=row.name,
            transport="streamable_http",
            endpoint_url=row.endpoint_url,
            auth_secret_name=row.auth_secret_name,
            auth_header_name=row.auth_header_name,
            auth_prefix=row.auth_prefix,
            enabled=row.enabled,
            timeout_s=row.timeout_s,
            discovered_tools=tools,
            tool_policies=effective_policies,
            last_discovered_at=row.last_discovered_at,
            last_error=row.last_error,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


class McpToolExecutionOutput(BaseModel):
    """Bounded, secret-scrubbed result returned by ``McpClientManager.call_tool``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok", "error", "timeout"]
    result_preview: str | None = None
    error_message: str | None = None
    duration_ms: int = Field(..., ge=0)

    @field_validator("duration_ms", mode="before")
    @classmethod
    def _reject_bool_duration(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("duration_ms cannot be bool")
        return value


def validate_timeout_s(timeout_s: float) -> float:
    """Validate MCP server timeout is finite and within ``[1.0, 60.0]`` seconds."""
    if isinstance(timeout_s, bool) or not math.isfinite(timeout_s):
        raise ValueError("timeout_s must be a finite number")
    if timeout_s < 1.0 or timeout_s > 60.0:
        raise ValueError("timeout_s must be between 1.0 and 60.0 seconds")
    return float(timeout_s)


__all__ = [
    "MCP_AUTH_PREFIX_RE",
    "MCP_DISCOVERED_TOOLS_MAX_BYTES",
    "MCP_HEADER_NAME_RE",
    "MCP_MAX_DISCOVERED_TOOLS",
    "MCP_MAX_LIST_PAGES",
    "MCP_MAX_RESPONSE_BYTES",
    "MCP_MAX_SERVER_NAME_LEN",
    "MCP_PROTOCOL_VERSION",
    "MCP_SERVER_LAST_ERROR_MAX_CHARS",
    "MCP_SESSION_ID_MAX_LEN",
    "MCP_TOOL_CALL_ARGS_MAX_BYTES",
    "MCP_TOOL_CALL_ERROR_MAX_BYTES",
    "MCP_TOOL_CALL_RESULT_MAX_BYTES",
    "MCP_TOOL_DESCRIPTION_MAX_CHARS",
    "MCP_TOOL_NAME_RE",
    "MCP_TOOL_SCHEMA_MAX_BYTES",
    "VALID_MCP_TOOL_POLICIES",
    "McpDiscoveredTool",
    "McpServerRecord",
    "McpToolExecutionOutput",
    "McpTransport",
    "redact_and_truncate_chars",
    "redact_and_truncate_utf8",
    "serialize_bounded_redacted_args",
    "validate_mcp_auth_header_name",
    "validate_mcp_auth_prefix",
    "validate_mcp_endpoint_url_static",
    "validate_mcp_session_id",
    "validate_mcp_tool_name",
    "validate_timeout_s",
]
