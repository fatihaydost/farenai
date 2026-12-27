"""M7 Telegram Bot API push delivery & inline 👍/👎 callback verification (P3, C2, C3, m3)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets as py_secrets
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from faren.fetch.http_fetcher import _build_pinned_url
from faren.fetch.ssrf import (
    DNSResolver,
    FetchPolicy,
    ResolvedTarget,
    SSRFBlockedError,
    SystemDNSResolver,
    validate_and_resolve_url,
)
from faren.ids import new_ulid
from faren.llm import model_config as _model_config
from faren.llm.redaction import redact_secrets
from faren.notify.templates import Locale, strip_url_like_text
from faren.radar.models import AlertSeverity
from faren.storage.db import Database
from faren.storage.repositories import (
    TELEGRAM_CALLBACK_TOKEN_TTL_DAYS,
    AlertRow,
    AppSettingsRepository,
    AuditLogRepository,
    FeedbackRepository,
    FeedbackRow,
    RadarBriefRow,
    RecordRepository,
    TelegramCallbackTokenRepository,
    TelegramCallbackTokenRow,
)
from faren.time import format_sqlite_utc, parse_sqlite_utc, validate_utc_datetime
from faren.urls import is_safe_clickable_http_url

logger = logging.getLogger(__name__)

TELEGRAM_ENABLED_SETTING_KEY: str = "telegram_enabled"
TELEGRAM_LAST_SENT_AT_KEY: str = "telegram_last_sent_at"
TELEGRAM_LAST_ERROR_KEY: str = "telegram_last_error"
TELEGRAM_UPDATE_OFFSET_KEY: str = "telegram_update_offset"

DEFAULT_TELEGRAM_API_BASE_URL: str = "https://api.telegram.org"
TELEGRAM_CALL_TIMEOUT_S: float = 10.0
TELEGRAM_MAX_RESPONSE_BYTES: int = 1 * 1024 * 1024  # 1 MiB raw & decompressed cap (C2)
TELEGRAM_MAX_MESSAGE_CHARS: int = 3_800
TELEGRAM_MAX_ALERT_LINKS: int = 5
TELEGRAM_MAX_CALLBACK_ITEMS: int = 3
TELEGRAM_LAST_ERROR_MAX_CHARS: int = 512
TELEGRAM_POLL_INTERVAL_S: float = 30.0

_TELEGRAM_CHAT_ID_RE: re.Pattern[str] = re.compile(r"^-?\d{1,20}$")
_CALLBACK_DATA_RE: re.Pattern[str] = re.compile(r"^fb:(u|d):([A-Za-z0-9_-]{12,48})$")


class TelegramServiceError(Exception):
    """Base error for ``TelegramService`` operations."""


class TelegramNotConfiguredError(TelegramServiceError):
    """Raised when Telegram credentials are absent or invalid (409)."""


class TelegramDeliveryError(TelegramServiceError):
    """Raised when an upstream Telegram Bot API call fails (502)."""


@dataclass(frozen=True, slots=True)
class TelegramConfig:
    """Validated Telegram Bot API runtime configuration."""

    bot_token: str
    chat_id: str
    api_base_url: str = DEFAULT_TELEGRAM_API_BASE_URL


@dataclass(frozen=True, slots=True)
class TelegramStatus:
    """Read-only non-sensitive status projected into ``TelegramStatusDTO`` (m3)."""

    configured: bool
    enabled: bool
    masked_chat_id: str | None
    last_sent_at: datetime | None
    last_error: str | None


@dataclass(frozen=True, slots=True)
class TelegramTestResult:
    """Result of ``POST /api/telegram/test``."""

    ok: bool
    message_id: int | None
    sent_at: datetime


@dataclass(frozen=True, slots=True)
class TelegramPollResult:
    """Result of ``POST /api/telegram/poll-callbacks``."""

    processed: int
    ignored: int
    updated_feedback_ids: tuple[str, ...]


class _BorrowedAsyncTransport(httpx.AsyncBaseTransport):
    """Wrapper so closing an ephemeral ``httpx.AsyncClient`` never closes a shared transport."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        return None


def mask_chat_id(chat_id: str) -> str:
    """Mask ``chat_id`` revealing at most the trailing 4 digits (m3)."""
    cleaned = chat_id.strip()
    if len(cleaned) <= 4:
        return "****"
    return ("*" * (len(cleaned) - 4)) + cleaned[-4:]


def _validate_telegram_api_base_url(
    raw_url: str,
    *,
    dev_loopback_allow: frozenset[tuple[str, int]],
    self_bind_port: int | None,
) -> str | None:
    """Allow ONLY ``https://api.telegram.org`` or exact ``dev_loopback_allow`` (C2)."""
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        return DEFAULT_TELEGRAM_API_BASE_URL
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in cleaned):
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    if parsed.query or parsed.fragment or (parsed.path and parsed.path != "/"):
        return None
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None

    if parsed.scheme == "https" and host == "api.telegram.org" and port in (None, 443):
        return DEFAULT_TELEGRAM_API_BASE_URL

    if parsed.scheme in ("http", "https"):
        try:
            ip_obj = ip_address(host)
        except ValueError:
            return None
        resolved_port = port if port is not None else (443 if parsed.scheme == "https" else 80)
        if ip_obj.is_loopback and self_bind_port is not None and resolved_port == self_bind_port:
            return None
        if (str(ip_obj), resolved_port) in dev_loopback_allow:
            return f"{parsed.scheme}://{parsed.netloc}"
    return None


def load_telegram_config(
    *,
    env: Mapping[str, str] | None = None,
    secrets_path: Path | None = None,
    dev_loopback_allow: frozenset[tuple[str, int]] = frozenset(),
    self_bind_port: int | None = None,
) -> tuple[TelegramConfig | None, tuple[str, ...]]:
    """Load Telegram config independently of ``llm`` and return secrets to redact (C2).

    Even when ``TELEGRAM_CHAT_ID`` or ``TELEGRAM_API_BASE_URL`` is invalid, any loaded
    ``TELEGRAM_BOT_TOKEN`` (and ``f"bot{token}"``) is returned so ``SecretRedactionRegistry``
    always scrubs it.
    """
    effective_secrets_path = secrets_path
    if (
        effective_secrets_path is None
        and _model_config.DEFAULT_TELEGRAM_SECRETS_ENV_PATH is not None
    ):
        effective_secrets_path = _model_config.DEFAULT_TELEGRAM_SECRETS_ENV_PATH

    bot_token = _model_config.load_env_var_from_secrets_file(
        _model_config.TELEGRAM_BOT_TOKEN_ENV,
        env=env,
        secrets_path=effective_secrets_path,
        warn_on_missing=False,
    )
    chat_id = _model_config.load_env_var_from_secrets_file(
        _model_config.TELEGRAM_CHAT_ID_ENV,
        env=env,
        secrets_path=effective_secrets_path,
        warn_on_missing=False,
    )
    raw_base_url = _model_config.load_env_var_from_secrets_file(
        _model_config.TELEGRAM_API_BASE_URL_ENV,
        env=env,
        secrets_path=effective_secrets_path,
        warn_on_missing=False,
    )

    secrets_to_register: list[str] = []
    if bot_token:
        secrets_to_register.append(bot_token)
        secrets_to_register.append(f"bot{bot_token}")

    if not bot_token or not chat_id:
        return None, tuple(secrets_to_register)

    if not _TELEGRAM_CHAT_ID_RE.fullmatch(chat_id):
        logger.warning("Ignoring invalid TELEGRAM_CHAT_ID format")
        return None, tuple(secrets_to_register)

    validated_base = _validate_telegram_api_base_url(
        raw_base_url or DEFAULT_TELEGRAM_API_BASE_URL,
        dev_loopback_allow=dev_loopback_allow,
        self_bind_port=self_bind_port,
    )
    if validated_base is None:
        logger.warning("Ignoring disallowed TELEGRAM_API_BASE_URL")
        return None, tuple(secrets_to_register)

    return (
        TelegramConfig(
            bot_token=bot_token,
            chat_id=chat_id,
            api_base_url=validated_base,
        ),
        tuple(secrets_to_register),
    )


def _severity_prefix(severity: AlertSeverity, *, locale: Locale) -> str:
    if locale == "en":
        return {"high": "[High]", "medium": "[Medium]", "low": "[Update]"}[severity]
    return {"high": "[Yüksek]", "medium": "[Orta]", "low": "[Güncelleme]"}[severity]


def _truncate_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return text[:max_chars]
    return text[: max_chars - 1].rstrip() + "…"


def render_telegram_alert_message(
    *,
    alert: AlertRow,
    brief: RadarBriefRow | None = None,
    locale: Locale = "tr",
    secrets: Sequence[str] = (),
) -> str:
    """Render an entity-free plain-text Telegram alert with ONLY host-verified record URLs.

    Never uses ``parse_mode``; runs hardened ``strip_url_like_text`` + ``redact_secrets`` on all
    free-text fields so Telegram cannot auto-linkify attacker bare domains or ``tg://`` schemes.
    """
    prefix = _severity_prefix(alert.severity, locale=locale)
    clean_title = strip_url_like_text(redact_secrets(alert.title, secrets))
    if not clean_title:
        clean_title = "FarenAI change alert" if locale == "en" else "FarenAI değişiklik bildirimi"
    clean_body = strip_url_like_text(redact_secrets(alert.body, secrets))

    lines: list[str] = [f"{prefix} {clean_title}"]
    if alert.probation_badge:
        clean_badge = strip_url_like_text(redact_secrets(alert.probation_badge, secrets))
        if clean_badge:
            lines.append(f"({clean_badge})")
    if clean_body:
        lines.append("")
        lines.append(clean_body)

    verified_links: list[tuple[str, str]] = []
    seen_urls: set[str] = set()
    for raw_link in alert.links:
        if len(verified_links) >= TELEGRAM_MAX_ALERT_LINKS:
            break
        if not isinstance(raw_link, Mapping):
            continue
        raw_url = raw_link.get("url")
        if not isinstance(raw_url, str) or not is_safe_clickable_http_url(raw_url):
            continue
        if redact_secrets(raw_url, secrets) != raw_url:
            continue
        decoded_url = unquote(raw_url)
        if redact_secrets(decoded_url, secrets) != decoded_url:
            continue
        if raw_url in seen_urls:
            continue
        seen_urls.add(raw_url)
        raw_label = raw_link.get("label")
        label = (
            strip_url_like_text(redact_secrets(str(raw_label), secrets))
            if raw_label is not None
            else ""
        )
        if not label:
            label = "Record" if locale == "en" else "Kayıt"
        verified_links.append((_truncate_text(label, 120), raw_url))

    if verified_links:
        lines.append("")
        lines.append("Verified links:" if locale == "en" else "Doğrulanmış bağlantılar:")
        for label, url in verified_links:
            lines.append(f"- {label}")
            lines.append(url)
    elif brief is not None and brief.items:
        lines.append("")
        for raw_item in brief.items[:3]:
            if not isinstance(raw_item, Mapping):
                continue
            item_title = strip_url_like_text(
                redact_secrets(str(raw_item.get("title") or ""), secrets)
            )
            if item_title:
                lines.append(f"- {_truncate_text(item_title, 120)}")

    rendered = "\n".join(lines).strip()
    return _truncate_text(rendered, TELEGRAM_MAX_MESSAGE_CHARS)


def _parse_content_length(header_value: str | None) -> int | None:
    if header_value is None:
        return None
    cleaned = header_value.strip()
    if not cleaned.isdigit():
        return None
    return int(cleaned)


class TelegramService:
    """Opt-in pinned-IP SSRF Telegram push alert & inline callback service (M7 P3)."""

    def __init__(
        self,
        *,
        db: Database,
        config: TelegramConfig | None = None,
        policy: FetchPolicy | None = None,
        self_bind_port: int | None = None,
        resolver: DNSResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        secrets_provider: Callable[[], Sequence[str]] | None = None,
        locale_resolver: Callable[[sqlite3.Connection], Locale] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        timeout_s: float = TELEGRAM_CALL_TIMEOUT_S,
        max_response_bytes: int = TELEGRAM_MAX_RESPONSE_BYTES,
    ) -> None:
        self._db = db
        self._config = config
        self._policy = policy if policy is not None else FetchPolicy()
        self._self_bind_port = self_bind_port
        self._resolver: DNSResolver = resolver if resolver is not None else SystemDNSResolver()
        self._transport = transport
        self._secrets_provider = secrets_provider
        self._locale_resolver = locale_resolver
        self._now_fn: Callable[[], datetime] = (
            now_fn if now_fn is not None else lambda: datetime.now(UTC)
        )
        self._timeout_s = timeout_s
        self._max_response_bytes = max_response_bytes

        self._poll_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._poller_task: asyncio.Task[None] | None = None
        self._closed: bool = False

    @property
    def configured(self) -> bool:
        return self._config is not None

    def _now(self) -> datetime:
        return validate_utc_datetime(self._now_fn())

    def _active_secrets(self) -> tuple[str, ...]:
        collected: list[str] = []
        if self._config is not None:
            collected.append(self._config.bot_token)
            collected.append(f"bot{self._config.bot_token}")
        if self._secrets_provider is not None:
            try:
                for item in self._secrets_provider():
                    if isinstance(item, str) and item:
                        collected.append(item)
            except Exception:
                pass
        return tuple(dict.fromkeys(collected))

    def _scrub_error(self, message: str) -> str:
        scrubbed = redact_secrets(message, self._active_secrets())
        single_line = " ".join(scrubbed.split())
        return _truncate_text(single_line, TELEGRAM_LAST_ERROR_MAX_CHARS)

    def _resolve_locale_tx(self, conn: sqlite3.Connection) -> Locale:
        if self._locale_resolver is None:
            return "tr"
        try:
            resolved = self._locale_resolver(conn)
            if resolved in ("tr", "en"):
                return resolved
        except Exception:
            pass
        return "tr"

    def _read_status_tx(self, conn: sqlite3.Connection) -> TelegramStatus:
        enabled_raw = AppSettingsRepository.get(conn, TELEGRAM_ENABLED_SETTING_KEY)
        enabled = enabled_raw == "1" and self._config is not None
        last_sent_raw = AppSettingsRepository.get(conn, TELEGRAM_LAST_SENT_AT_KEY)
        last_sent: datetime | None = None
        if last_sent_raw:
            try:
                last_sent = parse_sqlite_utc(last_sent_raw)
            except ValueError:
                last_sent = None
        last_error = AppSettingsRepository.get(conn, TELEGRAM_LAST_ERROR_KEY) or None
        masked = mask_chat_id(self._config.chat_id) if self._config is not None else None
        return TelegramStatus(
            configured=self._config is not None,
            enabled=enabled,
            masked_chat_id=masked,
            last_sent_at=last_sent,
            last_error=last_error,
        )

    async def get_status(self) -> TelegramStatus:
        return await self._db.run(self._read_status_tx)

    async def set_enabled(self, enabled: bool) -> TelegramStatus:
        if enabled and self._config is None:
            raise TelegramNotConfiguredError(
                "Telegram is not configured (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)"
            )
        now = self._now()
        active_secrets = self._active_secrets()

        def _tx(conn: sqlite3.Connection) -> TelegramStatus:
            AppSettingsRepository.set(
                conn,
                TELEGRAM_ENABLED_SETTING_KEY,
                "1" if enabled else "0",
                updated_at=now,
            )
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="telegram.settings_updated",
                resource_type="telegram",
                resource_id="default",
                detail={"enabled": enabled},
                created_at=now,
                secrets=active_secrets,
            )
            return self._read_status_tx(conn)

        return await self._db.run(_tx)

    def _create_client(self) -> httpx.AsyncClient:
        transport = (
            _BorrowedAsyncTransport(self._transport) if self._transport is not None else None
        )
        return httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            transport=transport,
            timeout=httpx.Timeout(self._timeout_s),
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def _resolve_endpoint(self, method: str) -> ResolvedTarget:
        if self._config is None:
            raise TelegramNotConfiguredError("Telegram is not configured")
        endpoint_url = f"{self._config.api_base_url}/bot{self._config.bot_token}/{method}"
        try:
            target = await validate_and_resolve_url(
                endpoint_url,
                policy=self._policy,
                resolver=self._resolver,
            )
        except SSRFBlockedError as exc:
            raise TelegramDeliveryError(
                f"Telegram endpoint blocked by SSRF policy: {exc.reason}"
            ) from exc

        pinned_ip_obj = ip_address(target.pinned_ip)
        is_allowed_loopback = (target.pinned_ip, target.port) in self._policy.dev_loopback_allow
        if (
            pinned_ip_obj.is_loopback
            and self._self_bind_port is not None
            and target.port == self._self_bind_port
        ):
            raise TelegramDeliveryError(
                "Telegram endpoint cannot target FarenAI's own loopback port"
            )
        if target.scheme != "https" and not is_allowed_loopback:
            raise TelegramDeliveryError(
                "Remote Telegram API calls must use https://api.telegram.org"
            )
        return target

    async def _call_bot_api(
        self,
        method: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Execute one bounded pinned-IP Telegram Bot API JSON POST (C2)."""
        target = await self._resolve_endpoint(method)
        pinned_url = _build_pinned_url(target)
        headers: dict[str, str] = {
            "Host": target.host_header,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        extensions: dict[str, Any] = {}
        if target.scheme == "https":
            extensions["sni_hostname"] = target.host

        try:
            async with asyncio.timeout(self._timeout_s):
                async with self._create_client() as client:
                    async with client.stream(
                        "POST",
                        pinned_url,
                        headers=headers,
                        json=dict(payload),
                        extensions=extensions,
                    ) as response:
                        if 300 <= response.status_code < 400:
                            raise TelegramDeliveryError(
                                f"Telegram API redirect ({response.status_code}) rejected"
                            )
                        declared_len = _parse_content_length(response.headers.get("content-length"))
                        if declared_len is not None and declared_len > self._max_response_bytes:
                            raise TelegramDeliveryError(
                                f"Telegram API response exceeded {self._max_response_bytes} bytes"
                            )
                        chunks: list[bytes] = []
                        total_bytes = 0
                        async for chunk in response.aiter_bytes():
                            if response.num_bytes_downloaded > self._max_response_bytes:
                                raise TelegramDeliveryError(
                                    f"Telegram API raw response exceeded "
                                    f"{self._max_response_bytes} bytes"
                                )
                            total_bytes += len(chunk)
                            if total_bytes > self._max_response_bytes:
                                raise TelegramDeliveryError(
                                    f"Telegram API response exceeded "
                                    f"{self._max_response_bytes} bytes"
                                )
                            chunks.append(chunk)

                        raw_body = b"".join(chunks)
                        status_code = response.status_code
        except TelegramServiceError:
            raise
        except TimeoutError as exc:
            raise TelegramDeliveryError(
                f"Telegram API {method} timed out after {self._timeout_s:.0f}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise TelegramDeliveryError(
                f"Telegram API {method} network error ({type(exc).__name__})"
            ) from exc

        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise TelegramDeliveryError(
                f"Telegram API {method} returned invalid JSON (HTTP {status_code})"
            ) from exc

        if not isinstance(parsed, dict):
            raise TelegramDeliveryError(f"Telegram API {method} returned non-object JSON")
        if status_code >= 400 or parsed.get("ok") is not True:
            desc = self._scrub_error(str(parsed.get("description") or f"HTTP {status_code}"))
            raise TelegramDeliveryError(f"Telegram API {method} failed: {desc}")
        return parsed

    def _record_delivery_outcome_tx(
        self,
        conn: sqlite3.Connection,
        *,
        ok: bool,
        now: datetime,
        error_message: str | None = None,
        action: str,
        resource_id: str,
        detail: Mapping[str, Any] = (),  # type: ignore[assignment]
    ) -> None:
        active_secrets = self._active_secrets()
        if ok:
            AppSettingsRepository.set(
                conn, TELEGRAM_LAST_SENT_AT_KEY, format_sqlite_utc(now), updated_at=now
            )
            AppSettingsRepository.set(conn, TELEGRAM_LAST_ERROR_KEY, "", updated_at=now)
        else:
            scrubbed_err = self._scrub_error(error_message or "Telegram delivery failed")
            AppSettingsRepository.set(conn, TELEGRAM_LAST_ERROR_KEY, scrubbed_err, updated_at=now)
        AuditLogRepository.insert(
            conn,
            actor="system" if action != "telegram.test_sent" else "user",
            action=action,
            resource_type="telegram",
            resource_id=resource_id,
            detail=dict(detail) if isinstance(detail, Mapping) else {},
            created_at=now,
            secrets=active_secrets,
        )

    async def send_test_message(self, *, locale: Locale | None = None) -> TelegramTestResult:
        """Send a calm localized test ping when configured (allowed even when disabled, m3)."""
        if self._config is None:
            raise TelegramNotConfiguredError(
                "Telegram is not configured (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)"
            )
        resolved_locale: Locale = (
            locale if locale is not None else await self._db.run(self._resolve_locale_tx)
        )
        text = (
            "FarenAI Telegram connection verified."
            if resolved_locale == "en"
            else "FarenAI Telegram bağlantısı doğrulandı."
        )
        now = self._now()
        try:
            resp = await self._call_bot_api(
                "sendMessage",
                {
                    "chat_id": self._config.chat_id,
                    "text": text,
                    "link_preview_options": {"is_disabled": True},
                },
            )
        except TelegramDeliveryError as exc:
            scrubbed = self._scrub_error(str(exc))
            await self._db.run(
                lambda conn: self._record_delivery_outcome_tx(
                    conn,
                    ok=False,
                    now=now,
                    error_message=scrubbed,
                    action="telegram.test_failed",
                    resource_id="default",
                    detail={"error": scrubbed},
                )
            )
            raise TelegramDeliveryError(scrubbed) from exc

        result_obj = resp.get("result")
        message_id = (
            int(result_obj["message_id"])
            if isinstance(result_obj, Mapping)
            and isinstance(result_obj.get("message_id"), int)
            and not isinstance(result_obj.get("message_id"), bool)
            else None
        )
        await self._db.run(
            lambda conn: self._record_delivery_outcome_tx(
                conn,
                ok=True,
                now=now,
                action="telegram.test_sent",
                resource_id="default",
                detail={"message_id": message_id},
            )
        )
        return TelegramTestResult(ok=True, message_id=message_id, sent_at=now)

    async def send_alert_now(
        self,
        *,
        brief: RadarBriefRow | None,
        alert: AlertRow,
        locale: Locale = "tr",
    ) -> bool:
        """Deliver one persisted alert with opaque inline ``👍/👎`` buttons if enabled."""
        if self._config is None or self._closed:
            return False

        status = await self.get_status()
        if not status.enabled:
            return False

        now = self._now()
        active_secrets = self._active_secrets()
        text = render_telegram_alert_message(
            alert=alert,
            brief=brief,
            locale=locale,
            secrets=active_secrets,
        )

        # Build up to 3 opaque <= 64-byte inline 👍/👎 feedback rows backed by SQLite tokens.
        callback_targets: list[tuple[str, str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for raw_item in brief.items if brief is not None else ():
            if len(callback_targets) >= TELEGRAM_MAX_CALLBACK_ITEMS:
                break
            if not isinstance(raw_item, Mapping):
                continue
            sid = raw_item.get("source_id")
            rkey = raw_item.get("record_key")
            if not isinstance(sid, str) or not sid.strip():
                continue
            if not isinstance(rkey, str) or not rkey.strip():
                continue
            pair = (sid.strip(), rkey.strip())
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            raw_title = str(raw_item.get("title") or rkey)
            label = _truncate_text(
                strip_url_like_text(redact_secrets(raw_title, active_secrets)) or rkey, 28
            )
            callback_targets.append((pair[0], pair[1], label))

        def _insert_tokens_tx(conn: sqlite3.Connection) -> list[list[dict[str, str]]]:
            keyboard: list[list[dict[str, str]]] = []
            expires_at = now + timedelta(days=TELEGRAM_CALLBACK_TOKEN_TTL_DAYS)
            for sid, rkey, label in callback_targets:
                if RecordRepository.get(conn, sid, rkey) is None:
                    continue
                token = py_secrets.token_urlsafe(15)
                TelegramCallbackTokenRepository.insert(
                    conn,
                    TelegramCallbackTokenRow(
                        token=token,
                        alert_id=alert.alert_id,
                        brief_id=brief.brief_id if brief is not None else None,
                        source_id=sid,
                        record_key=rkey,
                        created_at=now,
                        expires_at=expires_at,
                    ),
                )
                keyboard.append(
                    [
                        {"text": f"👍 {label}", "callback_data": f"fb:u:{token}"},
                        {"text": "👎", "callback_data": f"fb:d:{token}"},
                    ]
                )
            return keyboard

        keyboard_rows = await self._db.run(_insert_tokens_tx)
        payload: dict[str, Any] = {
            "chat_id": self._config.chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if keyboard_rows:
            payload["reply_markup"] = {"inline_keyboard": keyboard_rows}

        try:
            resp = await self._call_bot_api("sendMessage", payload)
        except TelegramDeliveryError as exc:
            scrubbed = self._scrub_error(str(exc))
            logger.warning("Telegram alert delivery failed for %s: %s", alert.alert_id, scrubbed)
            await self._db.run(
                lambda conn: self._record_delivery_outcome_tx(
                    conn,
                    ok=False,
                    now=now,
                    error_message=scrubbed,
                    action="telegram.send_failed",
                    resource_id=alert.alert_id,
                    detail={"error": scrubbed},
                )
            )
            return False

        result_obj = resp.get("result")
        message_id = (
            int(result_obj["message_id"])
            if isinstance(result_obj, Mapping)
            and isinstance(result_obj.get("message_id"), int)
            and not isinstance(result_obj.get("message_id"), bool)
            else None
        )
        await self._db.run(
            lambda conn: self._record_delivery_outcome_tx(
                conn,
                ok=True,
                now=now,
                action="telegram.alert_sent",
                resource_id=alert.alert_id,
                detail={
                    "message_id": message_id,
                    "brief_id": brief.brief_id if brief is not None else None,
                },
            )
        )
        return True

    def schedule_alert_delivery(
        self,
        *,
        brief: RadarBriefRow | None,
        alert: AlertRow,
        locale: Locale = "tr",
    ) -> asyncio.Task[None] | None:
        """Schedule best-effort non-blocking post-commit Telegram delivery (C3)."""
        if self._config is None or self._closed:
            return None

        async def _runner() -> None:
            try:
                await self.send_alert_now(brief=brief, alert=alert, locale=locale)
            except asyncio.CancelledError:
                raise
            except AssertionError:
                raise
            except Exception as exc:
                logger.warning(
                    "Background Telegram delivery failed for %s (%s): %s",
                    alert.alert_id,
                    type(exc).__name__,
                    self._scrub_error(str(exc)),
                )

        task: asyncio.Task[None] = asyncio.create_task(
            _runner(), name=f"faren-telegram-{alert.alert_id}"
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _answer_callback_best_effort(self, callback_query_id: str, text: str) -> None:
        try:
            await self._call_bot_api(
                "answerCallbackQuery",
                {"callback_query_id": callback_query_id, "text": text},
            )
        except Exception as exc:
            logger.debug(
                "answerCallbackQuery best-effort failed: %s",
                self._scrub_error(str(exc)),
            )

    async def poll_callbacks(self) -> TelegramPollResult:
        """Poll one bounded batch of ``callback_query`` updates safely under ``_poll_lock`` (C3)."""
        if self._config is None:
            raise TelegramNotConfiguredError(
                "Telegram is not configured (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)"
            )

        async with self._poll_lock:
            stored_offset = await self._db.run(self._read_offset_tx)
            payload: dict[str, Any] = {
                "timeout": 0,
                "limit": 50,
                "allowed_updates": ["callback_query"],
            }
            if stored_offset > 0:
                payload["offset"] = stored_offset

            resp = await self._call_bot_api("getUpdates", payload)
            raw_updates = resp.get("result")
            if not isinstance(raw_updates, list) or not raw_updates:
                return TelegramPollResult(processed=0, ignored=0, updated_feedback_ids=())

            processed = 0
            ignored = 0
            updated_ids: list[str] = []
            max_update_id: int | None = None
            answers_to_send: list[tuple[str, str]] = []
            now = self._now()
            active_secrets = self._active_secrets()
            expected_chat_id = self._config.chat_id

            def _apply_updates_tx(conn: sqlite3.Connection) -> int | None:
                nonlocal processed, ignored
                locale = self._resolve_locale_tx(conn)
                local_max: int | None = None

                for update in raw_updates:
                    if not isinstance(update, Mapping):
                        continue
                    uid = update.get("update_id")
                    if not isinstance(uid, int) or isinstance(uid, bool):
                        continue
                    if local_max is None or uid > local_max:
                        local_max = uid

                    cb = update.get("callback_query")
                    if not isinstance(cb, Mapping):
                        ignored += 1
                        continue
                    cb_id = cb.get("id")
                    message = cb.get("message")
                    chat = message.get("chat") if isinstance(message, Mapping) else None
                    chat_id_raw = chat.get("id") if isinstance(chat, Mapping) else None
                    chat_id_str = (
                        str(chat_id_raw)
                        if isinstance(chat_id_raw, (int, str)) and not isinstance(chat_id_raw, bool)
                        else None
                    )

                    # C3 fail-closed: foreign chat_id or missing message -> NO answerCallbackQuery
                    # oracle, NO feedback write, scrubbed audit, AND still advance offset!
                    if chat_id_str != expected_chat_id:
                        ignored += 1
                        AuditLogRepository.insert(
                            conn,
                            actor="system",
                            action="feedback.telegram_rejected",
                            resource_type="telegram",
                            resource_id=f"upd_{uid}",
                            detail={"reason": "unauthorized_or_missing_chat"},
                            created_at=now,
                            secrets=active_secrets,
                        )
                        continue

                    data = cb.get("data")
                    match = _CALLBACK_DATA_RE.fullmatch(data) if isinstance(data, str) else None
                    if match is None:
                        ignored += 1
                        if isinstance(cb_id, str) and cb_id:
                            answers_to_send.append(
                                (
                                    cb_id,
                                    "Unsupported action."
                                    if locale == "en"
                                    else "Desteklenmeyen işlem.",
                                )
                            )
                        continue

                    vote_code, token_str = match.group(1), match.group(2)
                    vote: Any = "up" if vote_code == "u" else "down"
                    tok_row = TelegramCallbackTokenRepository.get(conn, token_str)
                    if tok_row is None or tok_row.expires_at <= now:
                        ignored += 1
                        if isinstance(cb_id, str) and cb_id:
                            answers_to_send.append(
                                (
                                    cb_id,
                                    "Feedback link expired."
                                    if locale == "en"
                                    else "Geri bildirim bağlantısının süresi dolmuş.",
                                )
                            )
                        continue

                    if RecordRepository.get(conn, tok_row.source_id, tok_row.record_key) is None:
                        ignored += 1
                        if isinstance(cb_id, str) and cb_id:
                            answers_to_send.append(
                                (
                                    cb_id,
                                    "Record no longer exists."
                                    if locale == "en"
                                    else "Kayıt artık mevcut değil.",
                                )
                            )
                        continue

                    # C3: preserve existing Web feedback note when Telegram tap has note=None
                    persisted_fb = FeedbackRepository.upsert(
                        conn,
                        FeedbackRow(
                            feedback_id=f"fb_{new_ulid()}",
                            source_id=tok_row.source_id,
                            record_key=tok_row.record_key,
                            brief_id=tok_row.brief_id,
                            vote=vote,
                            note=None,
                            created_at=now,
                            updated_at=now,
                        ),
                        preserve_note_when_none=True,
                    )
                    AuditLogRepository.insert(
                        conn,
                        actor="user",
                        action="feedback.telegram",
                        resource_type="feedback",
                        resource_id=persisted_fb.feedback_id,
                        detail={
                            "source_id": tok_row.source_id,
                            "vote": vote,
                        },
                        created_at=now,
                        secrets=active_secrets,
                    )
                    processed += 1
                    updated_ids.append(persisted_fb.feedback_id)
                    if isinstance(cb_id, str) and cb_id:
                        ack = (
                            ("Marked relevant." if vote == "up" else "Marked not relevant.")
                            if locale == "en"
                            else (
                                "İlgili olarak kaydedildi."
                                if vote == "up"
                                else "İlgisiz kaydedildi."
                            )
                        )
                        answers_to_send.append((cb_id, ack))

                # Advance telegram_update_offset monotonically inside the same tx (C3)
                if local_max is not None:
                    current_stored = self._read_offset_tx(conn)
                    next_offset = max(current_stored, local_max + 1)
                    AppSettingsRepository.set(
                        conn,
                        TELEGRAM_UPDATE_OFFSET_KEY,
                        str(next_offset),
                        updated_at=now,
                    )
                return local_max

            max_update_id = await self._db.run(_apply_updates_tx)
            _ = max_update_id

            for cb_id, ack_text in answers_to_send:
                await self._answer_callback_best_effort(cb_id, ack_text)

            return TelegramPollResult(
                processed=processed,
                ignored=ignored,
                updated_feedback_ids=tuple(updated_ids),
            )

    @staticmethod
    def _read_offset_tx(conn: sqlite3.Connection) -> int:
        raw = AppSettingsRepository.get(conn, TELEGRAM_UPDATE_OFFSET_KEY)
        if raw is not None and raw.strip().isdigit():
            return int(raw.strip())
        return 0

    def start_poller(self, *, interval_s: float = TELEGRAM_POLL_INTERVAL_S) -> None:
        """Start optional background callback polling (only when scheduler is enabled)."""
        if self._config is None or self._closed or self._poller_task is not None:
            return

        async def _loop() -> None:
            while not self._closed:
                await asyncio.sleep(interval_s)
                if self._closed:
                    break
                if self._poll_lock.locked():
                    continue
                try:
                    status = await self.get_status()
                    if status.enabled:
                        await self.poll_callbacks()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug(
                        "Background Telegram callback check skipped: %s",
                        self._scrub_error(str(exc)),
                    )

        self._poller_task = asyncio.create_task(_loop(), name="faren-telegram-poller")

    async def stop_poller(self) -> None:
        """Phase-1 shutdown: stop background poller before closing Analyst (C3)."""
        if self._poller_task is not None:
            self._poller_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poller_task
            self._poller_task = None

    async def close(self, *, timeout_s: float = 5.0) -> None:
        """Phase-2 shutdown: drain/cancel tracked post-commit alert tasks after Analyst (C3)."""
        self._closed = True
        await self.stop_poller()
        pending = list(self._tasks)
        if not pending:
            return
        done, still_pending = await asyncio.wait(pending, timeout=timeout_s)
        for task in still_pending:
            task.cancel()
        if still_pending:
            await asyncio.gather(*still_pending, return_exceptions=True)
        for task in done:
            try:
                task.result()
            except AssertionError:
                raise
            except BaseException:
                pass


__all__ = [
    "DEFAULT_TELEGRAM_API_BASE_URL",
    "TELEGRAM_CALL_TIMEOUT_S",
    "TELEGRAM_ENABLED_SETTING_KEY",
    "TELEGRAM_LAST_ERROR_KEY",
    "TELEGRAM_LAST_SENT_AT_KEY",
    "TELEGRAM_MAX_ALERT_LINKS",
    "TELEGRAM_MAX_CALLBACK_ITEMS",
    "TELEGRAM_MAX_MESSAGE_CHARS",
    "TELEGRAM_MAX_RESPONSE_BYTES",
    "TELEGRAM_UPDATE_OFFSET_KEY",
    "TelegramConfig",
    "TelegramDeliveryError",
    "TelegramNotConfiguredError",
    "TelegramPollResult",
    "TelegramService",
    "TelegramServiceError",
    "TelegramStatus",
    "TelegramTestResult",
    "load_telegram_config",
    "mask_chat_id",
    "render_telegram_alert_message",
]
