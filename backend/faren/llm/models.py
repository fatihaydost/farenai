"""Pydantic v2 contracts and typed exception hierarchy for FarenAI's LLMRouter (ADR-002, C5)."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationInfo, field_validator

from faren.errors import ModelCorrectableError
from faren.time import UtcDatetime

RoleName = Literal["explorer", "repairer", "analyst", "canary"]
ProviderKind = Literal["openai_compat", "openrouter", "fake"]
ResponseFormatMode = Literal["json_object", "json_schema", "prompt_fenced"]
AttemptStatus = Literal[
    "ok",
    "rate_limited",
    "rate_limited_local",
    "server_error",
    "timeout",
    "connection_error",
    "provider_error",
    "truncated",
    "validation_error",
    "client_error",
    "circuit_open",
]

DEFAULT_TIMEOUT_S: float = 30.0
DEFAULT_MAX_TOKENS: int = 4096
MIN_MAX_TOKENS: int = 64
DEFAULT_CALL_DEADLINE_S: float = 60.0
DEFAULT_PASS_BACKOFF_S: float = 0.05
DEFAULT_MAX_SELF_CORRECTIONS: int = 1
DEFAULT_CB_FAILURE_THRESHOLD: int = 2
DEFAULT_CB_COOLDOWN_SECONDS: float = 60.0


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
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
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"base_url {value!r} must be an absolute http:// or https:// URL")
    return value


class ModelTarget(BaseModel):
    """Single configured provider/model endpoint within a role failover chain."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1)
    provider: ProviderKind = "openrouter"
    model: str = Field(..., min_length=1)
    base_url: str | None = None
    api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))
    extra_body: dict[str, Any] = Field(default_factory=dict)
    supports_structured_output: bool = True
    response_format_mode: ResponseFormatMode = "json_object"
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, gt=0.0, allow_inf_nan=False)
    max_tokens: int = Field(default=DEFAULT_MAX_TOKENS, ge=MIN_MAX_TOKENS)

    @field_validator("name", "model")
    @classmethod
    def _validate_non_blank_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        return _validate_optional_http_url(value)

    @field_validator("timeout_s", "max_tokens", mode="before")
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @property
    def uses_fenced_fallback(self) -> bool:
        """Return True when wire structured output should be disabled in favor of fenced JSON."""
        return (not self.supports_structured_output) or self.response_format_mode == "prompt_fenced"


class CircuitBreakerConfig(BaseModel):
    """Per-target circuit breaker thresholds and cooldown settings (ADR-002 §2.4.6)."""

    model_config = ConfigDict(extra="forbid")

    failure_threshold: int = Field(default=DEFAULT_CB_FAILURE_THRESHOLD, ge=1)
    cooldown_seconds: float = Field(
        default=DEFAULT_CB_COOLDOWN_SECONDS, gt=0.0, allow_inf_nan=False
    )

    @field_validator("failure_threshold", "cooldown_seconds", mode="before")
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class RouterConfig(BaseModel):
    """Top-level role chains, circuit breaker, deadline, and retry configuration (ADR-002 R2)."""

    model_config = ConfigDict(extra="forbid")

    chains: dict[RoleName, list[ModelTarget]] = Field(default_factory=dict)
    circuit_breaker: CircuitBreakerConfig = Field(default_factory=CircuitBreakerConfig)
    pass_backoff_s: float = Field(default=DEFAULT_PASS_BACKOFF_S, ge=0.0, allow_inf_nan=False)
    max_self_corrections_per_call: int = Field(default=DEFAULT_MAX_SELF_CORRECTIONS, ge=0)
    call_deadline_s: float = Field(default=DEFAULT_CALL_DEADLINE_S, gt=0.0, allow_inf_nan=False)

    @field_validator(
        "pass_backoff_s",
        "max_self_corrections_per_call",
        "call_deadline_s",
        mode="before",
    )
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class AttemptRecord(BaseModel):
    """Telemetry record emitted for every LLMRouter attempt, including failures and skips (C5)."""

    model_config = ConfigDict(extra="forbid")

    role: RoleName
    budget_key: str = Field(..., min_length=1)
    target_name: str = Field(..., min_length=1)
    provider: ProviderKind
    model: str = Field(..., min_length=1)
    attempt_number: int = Field(..., ge=1)
    status: AttemptStatus
    latency_ms: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)
    finish_reason: str | None = None
    http_status: int | None = Field(default=None, ge=100, le=599)
    used_fenced_fallback: bool = False
    response_format_fallback: bool = False
    """True when the provider had rejected ``json_schema`` and ``json_object`` was used."""
    error_type: str | None = None
    error_message: str | None = None
    timestamp: UtcDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("budget_key", "target_name", "model")
    @classmethod
    def _validate_non_blank_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")

    @field_validator(
        "attempt_number",
        "latency_ms",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "reasoning_tokens",
        "http_status",
        mode="before",
    )
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class RouterResult[T](BaseModel):
    """Typed structured output envelope returned by ``LLMRouter.complete_structured``."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    parsed: T
    raw_text: str = ""
    role: RoleName
    budget_key: str = Field(..., min_length=1)
    target_name: str = Field(..., min_length=1)
    provider: ProviderKind
    model: str = Field(..., min_length=1)
    attempts: list[AttemptRecord] = Field(default_factory=list)
    used_fenced_fallback: bool = False
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)
    total_latency_ms: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    validator_result: Any = None

    @field_validator("budget_key", "target_name", "model")
    @classmethod
    def _validate_non_blank_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")

    @field_validator(
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "reasoning_tokens",
        "total_latency_ms",
        mode="before",
    )
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class LLMRouterError(Exception):
    """Base exception for all LLMRouter failures."""


class LLMBudgetPersistenceError(LLMRouterError):
    """Raised when token budget reservation or settlement fails at the persistence layer."""


class LLMValidatorTimeoutError(LLMRouterError, TimeoutError):
    """Raised when an async validator exceeds the remaining LLM call deadline."""


class BudgetExceededError(LLMRouterError):
    """Raised before any network call when a token reservation exceeds daily_limit."""

    def __init__(
        self,
        budget_key: str,
        *,
        used: int,
        reserved: int,
        requested: int,
        daily_limit: int,
        message: str | None = None,
    ) -> None:
        self.budget_key = budget_key
        self.used = used
        self.reserved = reserved
        self.requested = requested
        self.daily_limit = daily_limit
        detail = message or (
            f"Daily token budget exceeded for {budget_key!r}: "
            f"used={used} + reserved={reserved} + requested={requested} > limit={daily_limit}"
        )
        super().__init__(detail)


class LLMTruncationError(LLMRouterError):
    """Raised when an LLM stops early because output hit the token limit."""

    def __init__(
        self,
        message: str = "LLM response was truncated due to output token limit",
        *,
        target_name: str | None = None,
        finish_reason: str | None = None,
        completion_tokens: int = 0,
        attempts: list[AttemptRecord] | None = None,
    ) -> None:
        self.target_name = target_name
        self.finish_reason = finish_reason
        self.completion_tokens = completion_tokens
        self.attempts: list[AttemptRecord] = list(attempts) if attempts is not None else []
        super().__init__(message)


class LLMValidationError(LLMRouterError, ModelCorrectableError):
    """Raised when LLM output fails JSON extraction or schema validation (self-correctable)."""

    def __init__(self, message: str, *, raw_text: str | None = None) -> None:
        self.raw_text = raw_text
        super().__init__(message)


class LLMChainExhaustedError(LLMRouterError):
    """Raised when all failover targets/attempts for a role fail or the call deadline expires."""

    def __init__(
        self,
        role: RoleName,
        attempts: list[AttemptRecord],
        last_error: str | Exception | None = None,
    ) -> None:
        self.role: RoleName = role
        self.attempts: list[AttemptRecord] = list(attempts)
        self.last_error: str | None = str(last_error) if last_error is not None else None
        self.last_exception: Exception | None = (
            last_error if isinstance(last_error, Exception) else None
        )
        summary = f"LLM chain exhausted for role {role!r} after {len(self.attempts)} attempt(s)"
        if self.last_error:
            summary = f"{summary}: {self.last_error}"
        super().__init__(summary)


__all__ = [
    "DEFAULT_CALL_DEADLINE_S",
    "DEFAULT_CB_COOLDOWN_SECONDS",
    "DEFAULT_CB_FAILURE_THRESHOLD",
    "DEFAULT_MAX_SELF_CORRECTIONS",
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_PASS_BACKOFF_S",
    "DEFAULT_TIMEOUT_S",
    "MIN_MAX_TOKENS",
    "AttemptRecord",
    "AttemptStatus",
    "BudgetExceededError",
    "CircuitBreakerConfig",
    "LLMBudgetPersistenceError",
    "LLMChainExhaustedError",
    "LLMRouterError",
    "LLMTruncationError",
    "LLMValidationError",
    "LLMValidatorTimeoutError",
    "ModelTarget",
    "ProviderKind",
    "ResponseFormatMode",
    "RoleName",
    "RouterConfig",
    "RouterResult",
]
