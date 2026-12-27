"""ModelConfigRepository, default OpenRouter :free chains, .env loader, and B-R1 guard."""

from __future__ import annotations

import copy
import ipaddress
import json
import logging
import math
import os
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationInfo,
    field_validator,
)

from faren.fetch.ssrf import classify_ip_blocked
from faren.llm.models import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_TIMEOUT_S,
    MIN_MAX_TOKENS,
    LLMRouterError,
    ModelTarget,
    ProviderKind,
    ResponseFormatMode,
    RoleName,
    RouterConfig,
)
from faren.time import (
    UtcDatetime,
    format_sqlite_utc,
    parse_sqlite_utc,
    validate_utc_datetime,
)

logger = logging.getLogger(__name__)

FAREN_ALLOW_PAID_MODELS_ENV: str = "FAREN_ALLOW_PAID_MODELS"
OPENROUTER_API_KEY_ENV: str = "OPENROUTER_API_KEY"
TELEGRAM_BOT_TOKEN_ENV: str = "TELEGRAM_BOT_TOKEN"
TELEGRAM_CHAT_ID_ENV: str = "TELEGRAM_CHAT_ID"
TELEGRAM_API_BASE_URL_ENV: str = "TELEGRAM_API_BASE_URL"
DEFAULT_TELEGRAM_SECRETS_ENV_PATH: Path | None = None
DEFAULT_OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
DEFAULT_SECRETS_ENV_PATH: Path = Path("~/.config/faren/.env")
FAREN_SECRETS_PATH_ENV: str = "FAREN_SECRETS_PATH"

# Muse Ember lost its free variant in December 2026 (OpenRouter answers 404).
DEFAULT_FREE_PRIMARY_MODEL: str = "nvidia/nemotron-3.5-super-vl:free"
DEFAULT_FREE_SECONDARY_MODEL: str = "nvidia/nemotron-3.5-lightning:free"

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_OPENROUTER_HOST: str = "openrouter.ai"
_OPENROUTER_FREE_MODEL_SLUG_RE: re.Pattern[str] = re.compile(
    r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+:free$"
)
_OPENROUTER_FREE_EXTRA_BODY_ALLOWLIST: frozenset[str] = frozenset(
    {"reasoning", "include_reasoning", "usage", "provider", "models"}
)
_INLINE_COMMENT_RE: re.Pattern[str] = re.compile(r"\s+#")
_EXPORT_PREFIX_RE: re.Pattern[str] = re.compile(r"^export\s+")
_ROLE_ADAPTER: TypeAdapter[RoleName] = TypeAdapter(RoleName)


class PaidModelNotAllowedError(LLMRouterError):
    """Raised when a model target violates the default :free paid-model billing guard (B-R1)."""

    def __init__(
        self,
        message: str,
        *,
        target_name: str | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> None:
        self.target_name = target_name
        self.provider = provider
        self.model = model
        super().__init__(message)


def _require_non_blank(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _reject_bool_and_non_finite(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for numeric field")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Numeric field must be finite")
    return value


def _validate_optional_http_url(value: str | None) -> str | None:
    if value is None:
        return None
    _require_non_blank(value, "base_url")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("base_url must not contain whitespace or control characters")
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"base_url {value!r} must be an absolute http:// or https:// URL")
    _ = parsed.port
    return value


def _parse_http_scheme_and_host(base_url: str | None) -> tuple[str, str] | None:
    if base_url is None or not isinstance(base_url, str) or not base_url.strip():
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in base_url):
        return None
    try:
        parsed = urlsplit(base_url)
        _ = parsed.port
    except ValueError:
        return None
    # M5 r3: Unconditionally reject URL userinfo (prevents host confusion & key exfiltration).
    if parsed.username is not None or parsed.password is not None:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc:
        return None
    hostname = parsed.hostname
    if hostname is None:
        return None
    return scheme, hostname.lower()


def _parse_http_hostname(base_url: str | None) -> str | None:
    parsed = _parse_http_scheme_and_host(base_url)
    return parsed[1] if parsed is not None else None


def _is_valid_free_model_slug(slug: Any) -> bool:
    return isinstance(slug, str) and _OPENROUTER_FREE_MODEL_SLUG_RE.fullmatch(slug) is not None


def is_loopback_base_url(base_url: str | None) -> bool:
    """Return True iff ``base_url`` targets ``127.0.0.1``, ``localhost``, or ``::1``."""
    hostname = _parse_http_hostname(base_url)
    return hostname is not None and hostname in _LOOPBACK_HOSTS


def is_openrouter_host(base_url: str | None) -> bool:
    """Return True iff ``base_url`` is ``None`` or ``https://openrouter.ai`` (default port 443, no userinfo)."""  # noqa: E501
    if base_url is None:
        return True
    parsed_sh = _parse_http_scheme_and_host(base_url)
    if parsed_sh is None or parsed_sh[0] != "https" or parsed_sh[1] != _OPENROUTER_HOST:
        return False
    parsed = urlsplit(base_url)
    return parsed.port in (None, 443)


def validate_target_base_url_security(
    target: ModelTarget,
    *,
    self_bind_port: int | None = None,
) -> None:
    """Enforce unconditional SSRF and API-key-exfiltration guards on ``target.base_url`` (M5 C1/r3).

    Runs EVEN when ``FAREN_ALLOW_PAID_MODELS=1``:
    - ``provider == "openrouter"`` MUST point only at ``None`` or ``https://openrouter.ai`` (443, no userinfo).
    - ``provider == "openai_compat"`` MUST specify a valid HTTP(S) URL without userinfo/control chars;
      loopback targets cannot target ``self_bind_port`` (self-SSRF), and non-loopback targets MUST use
      ``https://`` and cannot target private/link-local/metadata IP literals.
    """  # noqa: E501
    if target.provider == "fake":
        return

    if target.provider == "openrouter":
        if not is_openrouter_host(target.base_url):
            raise PaidModelNotAllowedError(
                f"OpenRouter target {target.name!r} has disallowed base_url {target.base_url!r}; "
                f"only {DEFAULT_OPENROUTER_BASE_URL} (HTTPS port 443, no userinfo) is permitted",
                target_name=target.name,
                provider=target.provider,
                model=target.model,
            )
        return

    if target.provider == "openai_compat":
        parsed_sh = _parse_http_scheme_and_host(target.base_url)
        if parsed_sh is None or target.base_url is None:
            raise PaidModelNotAllowedError(
                f"openai_compat target {target.name!r} has invalid or unsafe base_url "
                f"{target.base_url!r} (userinfo and control characters are forbidden)",
                target_name=target.name,
                provider=target.provider,
                model=target.model,
            )
        scheme, hostname = parsed_sh
        parsed = urlsplit(target.base_url)
        effective_port = (
            parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
        )
        if hostname in _LOOPBACK_HOSTS:
            if self_bind_port is not None and effective_port == self_bind_port:
                raise PaidModelNotAllowedError(
                    f"Loopback openai_compat target {target.name!r} cannot target FarenAI's own "
                    f"API port ({self_bind_port})",
                    target_name=target.name,
                    provider=target.provider,
                    model=target.model,
                )
            return

        if scheme != "https":
            raise PaidModelNotAllowedError(
                f"Remote openai_compat target {target.name!r} must use https:// (got {scheme!r})",
                target_name=target.name,
                provider=target.provider,
                model=target.model,
            )
        try:
            ip_obj = ipaddress.ip_address(hostname)
        except ValueError:
            ip_obj = None
        if ip_obj is not None:
            blocked_reason = classify_ip_blocked(ip_obj)
            if blocked_reason is not None:
                raise PaidModelNotAllowedError(
                    f"Remote openai_compat target {target.name!r} targets blocked IP "
                    f"{hostname!r} ({blocked_reason})",
                    target_name=target.name,
                    provider=target.provider,
                    model=target.model,
                )


_paid_models_choice: bool | None = None


def set_paid_models_choice(choice: bool | None) -> None:
    """Apply the switch from Settings; ``None`` leaves the decision to the environment."""
    global _paid_models_choice
    _paid_models_choice = choice


def are_paid_models_allowed(env: Mapping[str, str] | None = None) -> bool:
    """Whether targets that cost money may be used. An explicit ``env`` ignores the switch."""
    if env is None and _paid_models_choice is not None:
        return _paid_models_choice
    return (os.environ if env is None else env).get(FAREN_ALLOW_PAID_MODELS_ENV) == "1"


def assert_target_billing_allowed(
    target: ModelTarget,
    *,
    env: Mapping[str, str] | None = None,
    self_bind_port: int | None = None,
) -> None:
    """Enforce FarenAI's base_url security guard (C1) and ``:free``-only billing guard (B-R1)."""
    if target.provider == "fake":
        return

    # C1 / r3: Unconditional base_url security guard even when FAREN_ALLOW_PAID_MODELS=1.
    validate_target_base_url_security(target, self_bind_port=self_bind_port)

    if are_paid_models_allowed(env):
        return

    if target.provider == "openai_compat":
        if is_loopback_base_url(target.base_url):
            return
        host = _parse_http_hostname(target.base_url) or "<unset>"
        raise PaidModelNotAllowedError(
            f"Remote openai_compat target {target.name!r} (host={host!r}, model={target.model!r}) "
            "is blocked by default; use a loopback base_url or set "
            f"{FAREN_ALLOW_PAID_MODELS_ENV}=1",
            target_name=target.name,
            provider=target.provider,
            model=target.model,
        )

    if target.provider == "openrouter":
        if not is_openrouter_host(target.base_url):
            parsed = _parse_http_scheme_and_host(target.base_url)
            if parsed is not None and parsed[1] == _OPENROUTER_HOST and parsed[0] != "https":
                raise PaidModelNotAllowedError(
                    f"OpenRouter target {target.name!r} uses non-HTTPS scheme {parsed[0]!r} for "
                    f"base_url {target.base_url!r}; use {DEFAULT_OPENROUTER_BASE_URL} or set "
                    f"{FAREN_ALLOW_PAID_MODELS_ENV}=1",
                    target_name=target.name,
                    provider=target.provider,
                    model=target.model,
                )
            host = parsed[1] if parsed is not None else "<invalid>"
            raise PaidModelNotAllowedError(
                f"OpenRouter target {target.name!r} uses non-openrouter.ai host {host!r}; "
                f"point base_url at {DEFAULT_OPENROUTER_BASE_URL} or set "
                f"{FAREN_ALLOW_PAID_MODELS_ENV}=1",
                target_name=target.name,
                provider=target.provider,
                model=target.model,
            )

        if not _is_valid_free_model_slug(target.model):
            raise PaidModelNotAllowedError(
                f"OpenRouter target {target.name!r} model {target.model!r} is not a strict "
                "single-colon '<vendor>/<model>:free' slug; use a strict :free slug or set "
                f"{FAREN_ALLOW_PAID_MODELS_ENV}=1",
                target_name=target.name,
                provider=target.provider,
                model=target.model,
            )

        if not isinstance(target.extra_body, Mapping):
            raise PaidModelNotAllowedError(
                f"OpenRouter target {target.name!r} has invalid non-mapping extra_body",
                target_name=target.name,
                provider=target.provider,
                model=target.model,
            )

        for key, value in target.extra_body.items():
            if not isinstance(key, str):
                raise PaidModelNotAllowedError(
                    f"OpenRouter target {target.name!r} has non-string extra_body key {key!r}; "
                    f"remove it or set {FAREN_ALLOW_PAID_MODELS_ENV}=1",
                    target_name=target.name,
                    provider=target.provider,
                    model=target.model,
                )
            key_lower = key.strip().lower()
            if key_lower not in _OPENROUTER_FREE_EXTRA_BODY_ALLOWLIST:
                raise PaidModelNotAllowedError(
                    f"OpenRouter target {target.name!r} sets disallowed extra_body key {key!r}; "
                    "only allowlisted keys "
                    f"{sorted(_OPENROUTER_FREE_EXTRA_BODY_ALLOWLIST)} are permitted unless "
                    f"{FAREN_ALLOW_PAID_MODELS_ENV}=1 is set",
                    target_name=target.name,
                    provider=target.provider,
                    model=target.model,
                )
            if key_lower == "models":
                if (
                    not isinstance(value, list)
                    or not value
                    or not all(_is_valid_free_model_slug(item) for item in value)
                ):
                    raise PaidModelNotAllowedError(
                        f"OpenRouter target {target.name!r} extra_body[{key!r}] must be a "
                        "non-empty list of strict '<vendor>/<model>:free' slugs unless "
                        f"{FAREN_ALLOW_PAID_MODELS_ENV}=1 is set",
                        target_name=target.name,
                        provider=target.provider,
                        model=target.model,
                    )
        return

    raise PaidModelNotAllowedError(
        f"Unsupported provider {target.provider!r} on target {target.name!r} requires "
        f"{FAREN_ALLOW_PAID_MODELS_ENV}=1",
        target_name=target.name,
        provider=str(target.provider),
        model=str(target.model),
    )


def _make_default_primary_target(*, api_key: str, base_url: str) -> ModelTarget:
    return ModelTarget(
        name="openrouter-nemotron-super-vl-free",
        provider="openrouter",
        model=DEFAULT_FREE_PRIMARY_MODEL,
        base_url=base_url,
        api_key=SecretStr(api_key),
        extra_body={"reasoning": {"enabled": False}},
        supports_structured_output=True,
        response_format_mode="json_object",
        timeout_s=DEFAULT_TIMEOUT_S,
        max_tokens=DEFAULT_MAX_TOKENS,
    )


def _make_default_secondary_target(*, api_key: str, base_url: str) -> ModelTarget:
    return ModelTarget(
        name="openrouter-nemotron-lightning-free",
        provider="openrouter",
        model=DEFAULT_FREE_SECONDARY_MODEL,
        base_url=base_url,
        api_key=SecretStr(api_key),
        extra_body={"reasoning": {"enabled": False}},
        supports_structured_output=True,
        response_format_mode="json_object",
        timeout_s=DEFAULT_TIMEOUT_S,
        max_tokens=DEFAULT_MAX_TOKENS,
    )


def default_free_router_config(
    *,
    api_key: str,
    base_url: str = DEFAULT_OPENROUTER_BASE_URL,
) -> RouterConfig:
    """Build default OpenRouter ``:free`` failover chains across all 4 roles (ADR-002 Spike 2).

    Configures explicit ``extra_body.reasoning`` caps per verified Spike 2 model and assigns
    distinct primary targets for ``explorer`` vs ``canary`` so independent verification uses a
    different model by default.
    """
    if not isinstance(api_key, str):
        raise TypeError("api_key must be a str")

    chains: dict[RoleName, list[ModelTarget]] = {
        "explorer": [
            _make_default_primary_target(api_key=api_key, base_url=base_url),
            _make_default_secondary_target(api_key=api_key, base_url=base_url),
        ],
        "repairer": [
            _make_default_primary_target(api_key=api_key, base_url=base_url),
            _make_default_secondary_target(api_key=api_key, base_url=base_url),
        ],
        "analyst": [
            _make_default_primary_target(api_key=api_key, base_url=base_url),
            _make_default_secondary_target(api_key=api_key, base_url=base_url),
        ],
        "canary": [
            _make_default_secondary_target(api_key=api_key, base_url=base_url),
            _make_default_primary_target(api_key=api_key, base_url=base_url),
        ],
    }
    return RouterConfig(chains=chains)


class ModelConfigRow(BaseModel):
    """Persisted representation of a single row in SQLite ``model_configs`` (no secrets stored)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: RoleName
    priority: int = Field(..., ge=0)
    target_name: str = Field(..., min_length=1)
    provider: ProviderKind = "openrouter"
    model: str = Field(..., min_length=1)
    base_url: str | None = None
    extra_body: dict[str, Any] = Field(default_factory=dict)
    supports_structured_output: bool = True
    response_format_mode: ResponseFormatMode = "json_object"
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, gt=0.0, allow_inf_nan=False)
    max_tokens: int = Field(default=DEFAULT_MAX_TOKENS, ge=MIN_MAX_TOKENS)
    enabled: bool = True
    updated_at: UtcDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("target_name", "model")
    @classmethod
    def _validate_non_blank_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        return _validate_optional_http_url(value)

    @field_validator("priority", "timeout_s", "max_tokens", mode="before")
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


def _decode_sqlite_bool(value: Any, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"model_configs.{field_name} must be 0 or 1, got {value!r}")


def _row_to_model_config(row: sqlite3.Row | tuple[Any, ...]) -> ModelConfigRow:
    (
        role_raw,
        priority_raw,
        target_name_raw,
        provider_raw,
        model_raw,
        base_url_raw,
        extra_body_json_raw,
        supports_structured_output_raw,
        response_format_mode_raw,
        timeout_s_raw,
        max_tokens_raw,
        enabled_raw,
        updated_at_raw,
    ) = row

    if not isinstance(extra_body_json_raw, str):
        raise ValueError("model_configs.extra_body_json must be a JSON string")
    try:
        parsed_extra = json.loads(extra_body_json_raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"model_configs.extra_body_json is not valid JSON: {exc}") from exc
    if not isinstance(parsed_extra, dict):
        raise ValueError("model_configs.extra_body_json must decode to a JSON object")

    return ModelConfigRow.model_validate(
        {
            "role": str(role_raw),
            "priority": priority_raw,
            "target_name": str(target_name_raw),
            "provider": str(provider_raw),
            "model": str(model_raw),
            "base_url": str(base_url_raw) if base_url_raw is not None else None,
            "extra_body": cast(dict[str, Any], parsed_extra),
            "supports_structured_output": _decode_sqlite_bool(
                supports_structured_output_raw,
                "supports_structured_output",
            ),
            "response_format_mode": str(response_format_mode_raw),
            "timeout_s": timeout_s_raw,
            "max_tokens": max_tokens_raw,
            "enabled": _decode_sqlite_bool(enabled_raw, "enabled"),
            "updated_at": parse_sqlite_utc(str(updated_at_raw)),
        }
    )


def _resolve_updated_at(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return validate_utc_datetime(now)


class ModelConfigRepository:
    """Transactional SQLite repository for ``model_configs`` (caller owns transaction)."""

    @staticmethod
    def upsert_row(conn: sqlite3.Connection, row: ModelConfigRow) -> ModelConfigRow:
        """Insert or update a single ``ModelConfigRow`` without committing or storing secrets."""
        validated = ModelConfigRow.model_validate(row.model_dump())
        extra_body_json = json.dumps(validated.extra_body, ensure_ascii=False, sort_keys=True)
        conn.execute(
            """
            INSERT INTO model_configs (
                role,
                priority,
                target_name,
                provider,
                model,
                base_url,
                extra_body_json,
                supports_structured_output,
                response_format_mode,
                timeout_s,
                max_tokens,
                enabled,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(role, target_name) DO UPDATE SET
                priority = excluded.priority,
                provider = excluded.provider,
                model = excluded.model,
                base_url = excluded.base_url,
                extra_body_json = excluded.extra_body_json,
                supports_structured_output = excluded.supports_structured_output,
                response_format_mode = excluded.response_format_mode,
                timeout_s = excluded.timeout_s,
                max_tokens = excluded.max_tokens,
                enabled = excluded.enabled,
                updated_at = excluded.updated_at
            """,
            (
                validated.role,
                validated.priority,
                validated.target_name,
                validated.provider,
                validated.model,
                validated.base_url,
                extra_body_json,
                int(validated.supports_structured_output),
                validated.response_format_mode,
                validated.timeout_s,
                validated.max_tokens,
                int(validated.enabled),
                format_sqlite_utc(validated.updated_at),
            ),
        )
        return validated

    @staticmethod
    def upsert_targets(
        conn: sqlite3.Connection,
        role: RoleName,
        targets: Sequence[ModelTarget],
        *,
        enabled: bool = True,
        start_priority: int = 0,
        now: datetime | None = None,
    ) -> list[ModelConfigRow]:
        """Upsert an ordered sequence of ``ModelTarget`` rows for ``role`` (no API keys stored)."""
        validated_role = _ROLE_ADAPTER.validate_python(role)
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a bool")
        if (
            isinstance(start_priority, bool)
            or not isinstance(start_priority, int)
            or start_priority < 0
        ):
            raise ValueError("start_priority must be a non-negative integer")

        updated_at = _resolve_updated_at(now)
        seen_names: set[str] = set()
        rows_to_write: list[ModelConfigRow] = []

        for offset, target in enumerate(targets):
            if not isinstance(target, ModelTarget):
                raise TypeError(f"Expected ModelTarget, got {type(target).__name__}")
            if target.name in seen_names:
                raise ValueError(
                    f"Duplicate target name {target.name!r} in upsert_targets for role "
                    f"{validated_role!r}"
                )
            seen_names.add(target.name)
            row = ModelConfigRow(
                role=validated_role,
                priority=start_priority + offset,
                target_name=target.name,
                provider=target.provider,
                model=target.model,
                base_url=target.base_url,
                extra_body=copy.deepcopy(target.extra_body),
                supports_structured_output=target.supports_structured_output,
                response_format_mode=target.response_format_mode,
                timeout_s=target.timeout_s,
                max_tokens=target.max_tokens,
                enabled=enabled,
                updated_at=updated_at,
            )
            rows_to_write.append(row)

        return [ModelConfigRepository.upsert_row(conn, row) for row in rows_to_write]

    @staticmethod
    def replace_role_targets(
        conn: sqlite3.Connection,
        role: RoleName,
        rows: Sequence[ModelConfigRow],
    ) -> list[ModelConfigRow]:
        """Atomically replace all ``model_configs`` rows for ``role`` (caller owns transaction)."""
        validated_role = _ROLE_ADAPTER.validate_python(role)
        seen_names: set[str] = set()
        validated_rows: list[ModelConfigRow] = []
        for row in rows:
            if not isinstance(row, ModelConfigRow):
                raise TypeError(f"Expected ModelConfigRow, got {type(row).__name__}")
            if row.role != validated_role:
                raise ValueError(
                    f"Row role {row.role!r} does not match target role {validated_role!r}"
                )
            if row.target_name in seen_names:
                raise ValueError(
                    f"Duplicate target_name {row.target_name!r} for role {validated_role!r}"
                )
            seen_names.add(row.target_name)
            validated_rows.append(row)

        conn.execute("DELETE FROM model_configs WHERE role = ?", (validated_role,))
        return [ModelConfigRepository.upsert_row(conn, row) for row in validated_rows]

    @staticmethod
    def upsert_router_config(
        conn: sqlite3.Connection,
        config: RouterConfig,
        *,
        enabled: bool = True,
        now: datetime | None = None,
    ) -> list[ModelConfigRow]:
        """Upsert every role chain in ``config`` into ``model_configs``."""
        updated_at = _resolve_updated_at(now)
        persisted: list[ModelConfigRow] = []
        for role, chain in config.chains.items():
            persisted.extend(
                ModelConfigRepository.upsert_targets(
                    conn,
                    role,
                    chain,
                    enabled=enabled,
                    now=updated_at,
                )
            )
        return persisted

    @staticmethod
    def set_enabled(
        conn: sqlite3.Connection,
        role: RoleName,
        target_name: str,
        enabled: bool,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Toggle ``enabled`` on ``(role, target_name)``; returns True iff a row was updated."""
        validated_role = _ROLE_ADAPTER.validate_python(role)
        _require_non_blank(target_name, "target_name")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a bool")
        updated_at = _resolve_updated_at(now)
        cursor = conn.execute(
            """
            UPDATE model_configs
            SET enabled = ?, updated_at = ?
            WHERE role = ? AND target_name = ?
            """,
            (int(enabled), format_sqlite_utc(updated_at), validated_role, target_name),
        )
        return cursor.rowcount > 0

    @staticmethod
    def list_rows(
        conn: sqlite3.Connection,
        *,
        role: RoleName | None = None,
        include_disabled: bool = False,
    ) -> list[ModelConfigRow]:
        """List persisted rows ordered by ``role ASC, priority ASC, target_name ASC``."""
        clauses: list[str] = []
        params: list[Any] = []
        if role is not None:
            validated_role = _ROLE_ADAPTER.validate_python(role)
            clauses.append("role = ?")
            params.append(validated_role)
        if not include_disabled:
            clauses.append("enabled = 1")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT role, priority, target_name, provider, model, base_url,
                   extra_body_json, supports_structured_output, response_format_mode,
                   timeout_s, max_tokens, enabled, updated_at
            FROM model_configs
            {where_sql}
            ORDER BY role ASC, priority ASC, target_name ASC
            """,
            tuple(params),
        ).fetchall()
        return [_row_to_model_config(row) for row in rows]

    @staticmethod
    def list_chains(
        conn: sqlite3.Connection,
        *,
        api_key_resolver: Callable[[ProviderKind, str], str | None] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> RouterConfig:
        """Load enabled ``model_configs`` into a ``RouterConfig`` and enforce ``B-R1`` on load."""
        effective_env: Mapping[str, str] = os.environ if env is None else env
        rows = ModelConfigRepository.list_rows(conn, include_disabled=False)
        chains: dict[RoleName, list[ModelTarget]] = {}

        for row in rows:
            if api_key_resolver is not None:
                resolved = api_key_resolver(row.provider, row.target_name)
                if resolved is not None and not isinstance(resolved, str):
                    raise TypeError(
                        f"api_key_resolver must return str | None, got {type(resolved).__name__}"
                    )
                api_key_value = resolved or ""
            elif row.provider == "openrouter":
                api_key_value = effective_env.get(OPENROUTER_API_KEY_ENV, "").strip()
            else:
                api_key_value = ""

            target = ModelTarget(
                name=row.target_name,
                provider=row.provider,
                model=row.model,
                base_url=row.base_url,
                api_key=SecretStr(api_key_value),
                extra_body=copy.deepcopy(row.extra_body),
                supports_structured_output=row.supports_structured_output,
                response_format_mode=row.response_format_mode,
                timeout_s=row.timeout_s,
                max_tokens=row.max_tokens,
            )
            assert_target_billing_allowed(target, env=effective_env)
            chains.setdefault(row.role, []).append(target)

        return RouterConfig(chains=chains)


def _parse_dotenv_value(raw_value: str) -> str:
    value = raw_value.lstrip()
    if not value:
        return ""

    quote = value[0]
    if quote in {'"', "'"}:
        chars: list[str] = []
        idx = 1
        while idx < len(value):
            ch = value[idx]
            if quote == '"' and ch == "\\" and idx + 1 < len(value):
                chars.append(value[idx + 1])
                idx += 2
                continue
            if ch == quote:
                return "".join(chars).strip()
            chars.append(ch)
            idx += 1
        return "".join(chars).strip()

    if value.startswith("#"):
        return ""
    without_comment = _INLINE_COMMENT_RE.split(value, maxsplit=1)[0]
    return without_comment.strip()


def resolve_secrets_env_path(
    *,
    env: Mapping[str, str] | None = None,
    default: Path | None = None,
) -> Path:
    """Return the secrets ``.env`` path: ``FAREN_SECRETS_PATH`` if set, else ``default``.

    ``default`` falls back to :data:`DEFAULT_SECRETS_ENV_PATH` (looked up at call time).
    """
    effective_env: Mapping[str, str] = os.environ if env is None else env
    override = effective_env.get(FAREN_SECRETS_PATH_ENV)
    if isinstance(override, str) and override.strip():
        return Path(override.strip())
    return default if default is not None else DEFAULT_SECRETS_ENV_PATH


def load_env_var_from_secrets_file(
    var_name: str,
    *,
    env: Mapping[str, str] | None = None,
    secrets_path: Path | None = None,
    warn_on_missing: bool = False,
) -> str | None:
    """Read ``var_name`` from ``env``/``os.environ`` or a ``.env`` file safely.

    When ``secrets_path`` is omitted, the file location comes from ``FAREN_SECRETS_PATH``
    (if set and non-blank) or :data:`DEFAULT_SECRETS_ENV_PATH`.
    Never prints, logs, or mutates ``os.environ``. Returns ``None`` if unset or missing.
    """
    effective_env: Mapping[str, str] = os.environ if env is None else env
    env_value = effective_env.get(var_name)
    if isinstance(env_value, str) and env_value.strip():
        return env_value.strip()

    explicit_override = (
        secrets_path is None
        and isinstance(effective_env.get(FAREN_SECRETS_PATH_ENV), str)
        and bool(effective_env[FAREN_SECRETS_PATH_ENV].strip())
    )
    if secrets_path is None:
        secrets_path = resolve_secrets_env_path(env=effective_env)
    resolved_path = Path(secrets_path).expanduser()
    if not resolved_path.is_file():
        if warn_on_missing and explicit_override:
            logger.warning(
                "%s points to missing file: %s",
                FAREN_SECRETS_PATH_ENV,
                resolved_path,
            )
        return None

    found_value: str | None = None
    content = resolved_path.read_text(encoding="utf-8-sig")
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = _EXPORT_PREFIX_RE.sub("", line, count=1).lstrip()
        key_part, sep, val_part = line.partition("=")
        if not sep:
            continue
        if key_part.strip() != var_name:
            continue
        parsed = _parse_dotenv_value(val_part)
        found_value = parsed if parsed else None

    return found_value


def load_openrouter_api_key(
    *,
    env: Mapping[str, str] | None = None,
    secrets_path: Path | None = None,
) -> str | None:
    """Read ``OPENROUTER_API_KEY`` from ``env``/``os.environ`` or a ``.env`` file safely."""
    return load_env_var_from_secrets_file(
        OPENROUTER_API_KEY_ENV,
        env=env,
        secrets_path=secrets_path,
        warn_on_missing=True,
    )


__all__ = [
    "DEFAULT_FREE_PRIMARY_MODEL",
    "DEFAULT_FREE_SECONDARY_MODEL",
    "DEFAULT_OPENROUTER_BASE_URL",
    "DEFAULT_SECRETS_ENV_PATH",
    "DEFAULT_TELEGRAM_SECRETS_ENV_PATH",
    "FAREN_ALLOW_PAID_MODELS_ENV",
    "FAREN_SECRETS_PATH_ENV",
    "OPENROUTER_API_KEY_ENV",
    "TELEGRAM_API_BASE_URL_ENV",
    "TELEGRAM_BOT_TOKEN_ENV",
    "TELEGRAM_CHAT_ID_ENV",
    "ModelConfigRepository",
    "ModelConfigRow",
    "PaidModelNotAllowedError",
    "are_paid_models_allowed",
    "assert_target_billing_allowed",
    "default_free_router_config",
    "is_loopback_base_url",
    "is_openrouter_host",
    "load_env_var_from_secrets_file",
    "load_openrouter_api_key",
    "resolve_secrets_env_path",
    "set_paid_models_choice",
    "validate_target_base_url_security",
]
