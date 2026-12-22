"""Zero-LangChain LLMRouter engine, transport protocol, and error taxonomy (ADR-002, C5)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from faren.errors import ModelCorrectableError
from faren.llm.budget_store import InMemoryTokenBudgetStore, TokenBudgetStore
from faren.llm.guards import (
    CircuitBreaker,
    TokenBudgetTracker,
    estimate_messages_tokens,
    extract_json_payload,
    is_truncated_reason,
    normalize_finish_reason,
)
from faren.llm.model_config import PaidModelNotAllowedError, assert_target_billing_allowed
from faren.llm.models import (
    AttemptRecord,
    AttemptStatus,
    BudgetExceededError,
    LLMBudgetPersistenceError,
    LLMChainExhaustedError,
    LLMRouterError,
    LLMTruncationError,
    LLMValidationError,
    LLMValidatorTimeoutError,
    ModelTarget,
    RoleName,
    RouterConfig,
    RouterResult,
)
from faren.llm.rate_limit import (
    KeyedRpmLimiter,
    LocalRpmLimitError,
    api_key_fingerprint,
)
from faren.llm.redaction import redact_secrets
from faren.llm.strict_schema import (
    NotStrictExpressibleError,
    build_strict_schema,
    unwrap_strict_payload,
)

_SCHEMA_NAME_RE: re.Pattern[str] = re.compile(r"[^A-Za-z0-9_-]")
_PERMANENT_CLIENT_ERROR_CODES: frozenset[int] = frozenset({401, 402, 404})
DEFAULT_TELEMETRY_MAXLEN: int = 1000


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for numeric field")
    return value


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _require_positive_finite(value: float, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{field_name} must be finite and > 0")
    return numeric


def _require_non_negative_finite(value: float, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{field_name} must be finite and >= 0")
    return numeric


def _require_int_at_least(value: int, minimum: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    if value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}")
    return value


class RawLLMOutcome(BaseModel):
    """Normalized single-attempt output returned by an ``LLMTransport`` implementation."""

    model_config = ConfigDict(extra="forbid")

    text: str = ""
    finish_reason: str | None = None
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)
    provider_error: str | None = None

    @field_validator(
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "reasoning_tokens",
        mode="before",
    )
    @classmethod
    def _validate_non_bool_ints(cls, value: Any) -> Any:
        return _reject_bool(value)


class TransportError(Exception):
    """Base exception raised by ``LLMTransport`` implementations on wire/provider failures."""

    def __init__(
        self,
        message: str = "LLM transport error",
        *,
        status_code: int | None = None,
    ) -> None:
        self._status_code: int | None = status_code
        super().__init__(message)

    @property
    def status_code(self) -> int | None:
        """Return associated HTTP status code if available."""
        return self._status_code


class TransportStatusError(TransportError):
    """Raised when an upstream LLM endpoint returns a non-2xx HTTP status code."""

    def __init__(
        self,
        status_code: int,
        message: str | None = None,
        *,
        retry_after_s: float | None = None,
    ) -> None:
        if isinstance(status_code, bool) or not isinstance(status_code, int):
            raise ValueError("status_code must be an integer")
        if not (100 <= status_code <= 599):
            raise ValueError(f"status_code must be between 100 and 599, got {status_code}")
        if retry_after_s is not None:
            retry_after_s = _require_non_negative_finite(retry_after_s, "retry_after_s")
        self._http_status: int = status_code
        self.retry_after_s: float | None = retry_after_s
        detail = message or f"LLM endpoint returned HTTP {status_code}"
        super().__init__(detail, status_code=status_code)

    @property
    def status_code(self) -> int:
        """Return the concrete HTTP status code."""
        return self._http_status


class TransportRateLimitError(TransportStatusError):
    """Raised when an upstream LLM endpoint responds with HTTP 429 Too Many Requests."""

    def __init__(
        self,
        message: str = "Rate limited by upstream LLM provider (HTTP 429)",
        *,
        status_code: int = 429,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(status_code, message, retry_after_s=retry_after_s)


class TransportTimeoutError(TransportError):
    """Raised when an LLM transport invocation exceeds its timeout."""

    def __init__(self, message: str = "LLM transport request timed out") -> None:
        super().__init__(message, status_code=None)


class TransportConnectionError(TransportError):
    """Raised when an LLM transport fails to establish or maintain a network connection."""

    def __init__(self, message: str = "LLM transport connection error") -> None:
        super().__init__(message, status_code=None)


class TransportProviderError(TransportError):
    """Raised on gateway HTTP 200 error payloads or empty choices (ADR-002 R2)."""

    def __init__(
        self,
        message: str = "Upstream provider returned an error payload or empty choices",
        *,
        status_code: int | None = 200,
    ) -> None:
        super().__init__(message, status_code=status_code)


@runtime_checkable
class LLMTransport(Protocol):
    """Async single-shot completion boundary invoked by ``LLMRouter`` (no internal retries)."""

    async def invoke(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        temperature: float,
        timeout_s: float,
        response_format: dict[str, Any] | None,
    ) -> RawLLMOutcome:
        """Invoke ``target`` once and return a ``RawLLMOutcome`` or raise a ``TransportError``."""
        ...


def _resolve_total_tokens(outcome: RawLLMOutcome) -> int:
    if outcome.total_tokens > 0:
        return outcome.total_tokens
    return outcome.prompt_tokens + outcome.completion_tokens


def _valid_http_status(code: int | None) -> int | None:
    if code is not None and 100 <= code <= 599:
        return code
    return None


def _build_response_format(
    target: ModelTarget,
    response_model: type[BaseModel],
) -> dict[str, Any] | None:
    if target.uses_fenced_fallback:
        return None
    if target.response_format_mode == "json_schema":
        try:
            schema = build_strict_schema(response_model)
        except NotStrictExpressibleError:
            return {"type": "json_object"}
        return {
            "type": "json_schema",
            "json_schema": {
                "name": _SCHEMA_NAME_RE.sub("_", response_model.__name__)[:64],
                "schema": schema,
                "strict": True,
            },
        }
    return {"type": "json_object"}


def _names_schema(exc: TransportError) -> bool:
    text = str(exc).lower()
    return "response_format" in text or "json_schema" in text


def _prepare_messages_for_target(
    messages: list[dict[str, str]],
    target: ModelTarget,
    response_model: type[BaseModel],
) -> list[dict[str, str]]:
    copied = [dict(msg) for msg in messages]
    if not target.uses_fenced_fallback:
        return copied

    schema_json = json.dumps(
        response_model.model_json_schema(),
        ensure_ascii=False,
        sort_keys=True,
    )
    instruction = (
        "Respond with a single valid JSON object inside a ```json ... ``` fenced block "
        "that strictly conforms to this JSON Schema (no extra keys):\n"
        f"{schema_json}"
    )
    if copied and copied[0].get("role") == "system":
        existing = copied[0].get("content", "")
        copied[0]["content"] = f"{existing}\n\n{instruction}" if existing else instruction
    else:
        copied.insert(0, {"role": "system", "content": instruction})
    return copied


def _build_self_correction_feedback(exc: Exception) -> str:
    return (
        f"Your previous response failed validation ({type(exc).__name__}: {exc}). "
        "Correct the error and return ONLY a valid JSON object matching the required schema."
    )


def _classify_transport_error(
    exc: TransportError,
) -> tuple[AttemptStatus, int | None, bool, float | None]:
    if isinstance(exc, TransportRateLimitError):
        return ("rate_limited", _valid_http_status(exc.status_code), False, exc.retry_after_s)
    if isinstance(exc, TransportStatusError):
        code = exc.status_code
        if code == 429:
            return ("rate_limited", 429, False, exc.retry_after_s)
        if code in _PERMANENT_CLIENT_ERROR_CODES:
            return ("client_error", code, True, None)
        if code >= 500:
            return ("server_error", code, False, None)
        if 400 <= code < 500:
            return ("client_error", code, False, None)
        return ("provider_error", code, False, None)
    if isinstance(exc, TransportTimeoutError):
        return ("timeout", None, False, None)
    if isinstance(exc, TransportConnectionError):
        return ("connection_error", None, False, None)
    if isinstance(exc, TransportProviderError):
        return ("provider_error", _valid_http_status(exc.status_code), False, None)
    return ("provider_error", _valid_http_status(exc.status_code), False, None)


def _is_target_eligible_for_pass2(
    target_name: str,
    *,
    permanent_failed_targets: set[str],
    circuit_breaker: CircuitBreaker,
    pass1_rate_limit_retry_at: dict[str, float | None],
    pass1_local_rpm_denied: set[str],
    deadline: float,
) -> bool:
    if target_name in permanent_failed_targets:
        return False
    if target_name in pass1_local_rpm_denied:
        return False
    if circuit_breaker.is_open(target_name):
        return False
    if target_name in pass1_rate_limit_retry_at:
        retry_at = pass1_rate_limit_retry_at[target_name]
        if retry_at is None or retry_at >= deadline:
            return False
    return True


async def _finalize_reservation(
    store: TokenBudgetStore,
    reservation_id: str,
    *,
    entered_network: bool,
    provider_usage_tokens: int | None,
    estimated_prompt_tokens: int,
) -> None:
    if not entered_network:
        await store.release(reservation_id)
    elif provider_usage_tokens is not None:
        await store.settle(reservation_id, provider_usage_tokens)
    else:
        await store.settle(reservation_id, estimated_prompt_tokens)


def _collect_targets_secrets(
    chains: Mapping[RoleName, list[ModelTarget]],
    extra_targets: Iterable[ModelTarget] = (),
) -> tuple[str, ...]:
    secrets: list[str] = []
    for chain in chains.values():
        for target in chain:
            raw_key = target.api_key.get_secret_value()
            if raw_key:
                secrets.append(raw_key)
    for target in extra_targets:
        raw_key = target.api_key.get_secret_value()
        if raw_key:
            secrets.append(raw_key)
    return tuple(secrets)


def _redact_transport_error(exc: TransportError, secrets: Sequence[str]) -> TransportError:
    redacted_msg = redact_secrets(str(exc), secrets)
    if isinstance(exc, TransportRateLimitError):
        return TransportRateLimitError(
            redacted_msg,
            status_code=exc.status_code,
            retry_after_s=exc.retry_after_s,
        )
    if isinstance(exc, TransportStatusError):
        return TransportStatusError(
            exc.status_code,
            redacted_msg,
            retry_after_s=exc.retry_after_s,
        )
    if isinstance(exc, TransportTimeoutError):
        return TransportTimeoutError(redacted_msg)
    if isinstance(exc, TransportConnectionError):
        return TransportConnectionError(redacted_msg)
    if isinstance(exc, TransportProviderError):
        return TransportProviderError(redacted_msg, status_code=exc.status_code)
    return TransportError(redacted_msg, status_code=exc.status_code)


def _redact_attempt_records(
    attempts: Sequence[AttemptRecord],
    secrets: Sequence[str],
) -> list[AttemptRecord] | None:
    changed = False
    sanitized: list[AttemptRecord] = []
    for attempt in attempts:
        if attempt.error_message is not None:
            redacted = redact_secrets(attempt.error_message, secrets)
            if redacted != attempt.error_message:
                sanitized.append(attempt.model_copy(update={"error_message": redacted}))
                changed = True
                continue
        sanitized.append(attempt)
    return sanitized if changed else None


_logger = logging.getLogger(__name__)


def _redact_router_error(exc: LLMRouterError, secrets: Sequence[str]) -> LLMRouterError:
    raw_msg = str(exc)
    redacted_msg = redact_secrets(raw_msg, secrets)
    if isinstance(exc, PaidModelNotAllowedError):
        redacted_target = (
            redact_secrets(exc.target_name, secrets) if exc.target_name is not None else None
        )
        redacted_model = redact_secrets(exc.model, secrets) if exc.model is not None else None
        if (
            redacted_msg == raw_msg
            and redacted_target == exc.target_name
            and redacted_model == exc.model
        ):
            return exc
        return PaidModelNotAllowedError(
            redacted_msg,
            target_name=redacted_target,
            provider=exc.provider,
            model=redacted_model,
        )
    if isinstance(exc, BudgetExceededError):
        redacted_key = redact_secrets(exc.budget_key, secrets)
        if redacted_msg == raw_msg and redacted_key == exc.budget_key:
            return exc
        return BudgetExceededError(
            redacted_key,
            used=exc.used,
            reserved=exc.reserved,
            requested=exc.requested,
            daily_limit=exc.daily_limit,
            message=redacted_msg,
        )
    if isinstance(exc, LocalRpmLimitError):
        redacted_fp = (
            redact_secrets(exc.key_fingerprint, secrets)
            if exc.key_fingerprint is not None
            else None
        )
        if redacted_msg == raw_msg and redacted_fp == exc.key_fingerprint:
            return exc
        return LocalRpmLimitError(
            exc.wait_s,
            key_fingerprint=redacted_fp,
            remaining_s=exc.remaining_s,
            message=redacted_msg,
        )
    if isinstance(exc, LLMTruncationError):
        redacted_target = (
            redact_secrets(exc.target_name, secrets) if exc.target_name is not None else None
        )
        sanitized_attempts = _redact_attempt_records(exc.attempts, secrets)
        if (
            redacted_msg == raw_msg
            and redacted_target == exc.target_name
            and sanitized_attempts is None
        ):
            return exc
        return LLMTruncationError(
            redacted_msg,
            target_name=redacted_target,
            finish_reason=exc.finish_reason,
            completion_tokens=exc.completion_tokens,
            attempts=sanitized_attempts if sanitized_attempts is not None else exc.attempts,
        )
    if isinstance(exc, LLMValidationError):
        redacted_raw = redact_secrets(exc.raw_text, secrets) if exc.raw_text is not None else None
        if redacted_msg == raw_msg and redacted_raw == exc.raw_text:
            return exc
        return LLMValidationError(redacted_msg, raw_text=redacted_raw)
    if isinstance(exc, LLMChainExhaustedError):
        inner = exc.last_exception if exc.last_exception is not None else exc.last_error
        sanitized_inner = _sanitize_last_error(inner, secrets)
        sanitized_attempts = _redact_attempt_records(exc.attempts, secrets)
        if redacted_msg == raw_msg and sanitized_inner == inner and sanitized_attempts is None:
            return exc
        return LLMChainExhaustedError(
            exc.role,
            sanitized_attempts if sanitized_attempts is not None else exc.attempts,
            sanitized_inner,
        )
    if isinstance(exc, LLMValidatorTimeoutError):
        return exc if redacted_msg == raw_msg else LLMValidatorTimeoutError(redacted_msg)
    if isinstance(exc, LLMBudgetPersistenceError):
        return exc if redacted_msg == raw_msg else LLMBudgetPersistenceError(redacted_msg)
    if redacted_msg == raw_msg:
        return exc
    return LLMRouterError(redacted_msg)


def _sanitize_last_error(
    last_error: str | Exception | None,
    secrets: Sequence[str],
) -> str | Exception | None:
    if last_error is None:
        return None
    if isinstance(last_error, str):
        return redact_secrets(last_error, secrets)
    if isinstance(last_error, TransportError):
        return _redact_transport_error(last_error, secrets)
    if isinstance(last_error, LLMRouterError):
        return _redact_router_error(last_error, secrets)
    if isinstance(last_error, ModelCorrectableError):
        return ModelCorrectableError(redact_secrets(str(last_error), secrets))
    return redact_secrets(str(last_error), secrets)


def _assert_billing_allowed_redacted(
    target: ModelTarget,
    *,
    env: Mapping[str, str] | None,
    secrets: Sequence[str],
    self_bind_port: int | None = None,
) -> None:
    try:
        assert_target_billing_allowed(target, env=env, self_bind_port=self_bind_port)
    except PaidModelNotAllowedError as exc:
        redacted = _redact_router_error(exc, secrets)
        if redacted is not exc:
            raise redacted from None
        raise


class LLMRouter:
    """Thin, zero-LangChain structured completion router with failover, CB, and budget guards."""

    def __init__(
        self,
        config: RouterConfig,
        transport: LLMTransport,
        budget_tracker: TokenBudgetTracker | None = None,
        clock: Callable[[], float] | None = None,
        *,
        budget_store: TokenBudgetStore | None = None,
        global_daily_token_budget: int | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        rpm_limiter: KeyedRpmLimiter | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        if budget_tracker is not None and budget_store is not None:
            raise ValueError(
                "Cannot pass both budget_tracker and budget_store to LLMRouter; supply at most one"
            )
        if global_daily_token_budget is not None:
            global_daily_token_budget = _require_int_at_least(
                global_daily_token_budget,
                0,
                "global_daily_token_budget",
            )

        init_secrets = _collect_targets_secrets(config.chains)
        for chain in config.chains.values():
            for target in chain:
                _assert_billing_allowed_redacted(target, env=env, secrets=init_secrets)

        self._config: RouterConfig = config
        self._transport: LLMTransport = transport
        self._env: Mapping[str, str] | None = env
        self._clock: Callable[[], float] = clock or time.monotonic
        if budget_store is not None:
            self._budget_store: TokenBudgetStore = budget_store
        elif budget_tracker is not None:
            self._budget_store = InMemoryTokenBudgetStore(tracker=budget_tracker)
        else:
            self._budget_store = InMemoryTokenBudgetStore()
        self._global_daily_token_budget: int | None = global_daily_token_budget
        self._circuit_breaker: CircuitBreaker = circuit_breaker or CircuitBreaker(
            config.circuit_breaker,
            clock=self._clock,
        )
        self._sleep: Callable[[float], Awaitable[None]] = sleep_fn or asyncio.sleep
        self._rpm_limiter: KeyedRpmLimiter | None = rpm_limiter
        self._rejected_schemas: set[tuple[str, str, str]] = set()
        self._telemetry: deque[AttemptRecord] = deque(maxlen=DEFAULT_TELEMETRY_MAXLEN)

    @property
    def config(self) -> RouterConfig:
        """Return router configuration."""
        return self._config

    def update_config(
        self,
        new_config: RouterConfig,
        *,
        self_bind_port: int | None = None,
    ) -> None:
        """Validate ``new_config`` under B-R1/SSRF guards and swap router config atomically (C1)."""
        next_secrets = _collect_targets_secrets(new_config.chains)
        for chain in new_config.chains.values():
            for target in chain:
                _assert_billing_allowed_redacted(
                    target,
                    env=self._env,
                    secrets=next_secrets,
                    self_bind_port=self_bind_port,
                )
        self._config = new_config

    @property
    def budget_store(self) -> TokenBudgetStore:
        """Return the unified async reserve-then-settle token budget store."""
        return self._budget_store

    @property
    def budget_tracker(self) -> TokenBudgetTracker | None:
        """Return the backing in-memory ``TokenBudgetTracker`` if configured, else ``None``."""
        if isinstance(self._budget_store, InMemoryTokenBudgetStore):
            return self._budget_store.tracker
        return None

    @property
    def global_daily_token_budget(self) -> int | None:
        """Return the optional global daily UTC token cap across all sources."""
        return self._global_daily_token_budget

    @property
    def circuit_breaker(self) -> CircuitBreaker:
        """Return the per-target circuit breaker."""
        return self._circuit_breaker

    @property
    def rpm_limiter(self) -> KeyedRpmLimiter | None:
        """Return the optional per-API-key RPM token bucket limiter."""
        return self._rpm_limiter

    @property
    def telemetry(self) -> list[AttemptRecord]:
        """Return a snapshot list of every attempt recorded across router calls."""
        return list(self._telemetry)

    def _configured_secrets(
        self,
        extra_targets: Iterable[ModelTarget] = (),
    ) -> tuple[str, ...]:
        """Collect all non-empty configured target API keys dynamically across all chains."""
        return _collect_targets_secrets(self._config.chains, extra_targets)

    async def complete_structured[T: BaseModel](
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[T],
        budget_key: str,
        daily_token_budget: int | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        validator: Callable[[T], Awaitable[Any]] | None = None,
        allow_self_correction: bool = True,
        max_total_attempts: int | None = None,
        call_deadline_s: float | None = None,
        exclude_target_names: AbstractSet[str] = frozenset(),
    ) -> RouterResult[T]:
        """Execute a structured completion across ``role``'s failover chain (ADR-002 R1/R2/R5)."""
        _require_non_blank(budget_key, "budget_key")
        temperature = _require_non_negative_finite(temperature, "temperature")
        if max_tokens is not None:
            max_tokens = _require_int_at_least(max_tokens, 1, "max_tokens")
        if daily_token_budget is not None:
            daily_token_budget = _require_int_at_least(
                daily_token_budget,
                0,
                "daily_token_budget",
            )
        if max_total_attempts is not None:
            max_total_attempts = _require_int_at_least(
                max_total_attempts,
                1,
                "max_total_attempts",
            )

        if isinstance(exclude_target_names, (str, bytes, bytearray)) or not isinstance(
            exclude_target_names, AbstractSet
        ):
            raise TypeError(
                "exclude_target_names must be a set or frozenset of target names, "
                f"got {type(exclude_target_names).__name__}"
            )
        excluded_names: frozenset[str] = frozenset(exclude_target_names)
        if not all(isinstance(name, str) for name in excluded_names):
            raise TypeError("exclude_target_names entries must all be strings")

        # C1: Capture one immutable RouterConfig snapshot at entry so live hot-reloads
        # never tear an in-flight completion across passes.
        cfg = self._config
        effective_deadline_s = (
            _require_positive_finite(call_deadline_s, "call_deadline_s")
            if call_deadline_s is not None
            else cfg.call_deadline_s
        )

        raw_chain = cfg.chains.get(role, [])
        seen_secrets: set[str] = set(self._configured_secrets(raw_chain))

        def _active_secrets() -> tuple[str, ...]:
            seen_secrets.update(self._configured_secrets(raw_chain))
            return tuple(seen_secrets)

        if not raw_chain:
            raise LLMChainExhaustedError(
                role,
                [],
                redact_secrets(
                    f"No model targets configured for role {role!r}",
                    _active_secrets(),
                ),
            )

        chain = [target for target in raw_chain if target.name not in excluded_names]
        if not chain:
            raise LLMChainExhaustedError(
                role,
                [],
                redact_secrets(
                    f"All model targets configured for role {role!r} were excluded",
                    _active_secrets(),
                ),
            )

        # Enforce paid-model billing guard at invoke time before touching RPM/budget/network (R7d).
        invoke_secrets = _active_secrets()
        for target in chain:
            _assert_billing_allowed_redacted(target, env=self._env, secrets=invoke_secrets)

        chain_len = len(chain)
        hard_cap = min(max_total_attempts or chain_len * 2, chain_len * 2)
        base_messages = [dict(msg) for msg in messages]

        call_start = self._clock()
        deadline = call_start + effective_deadline_s

        attempts: list[AttemptRecord] = []
        network_attempts = 0
        self_corrections_used = 0
        last_error: str | Exception | None = None
        pass1_rate_limit_retry_at: dict[str, float | None] = {}
        pass1_local_rpm_denied: set[str] = set()
        permanent_failed_targets: set[str] = set()
        deadline_exceeded = False

        for pass_idx in range(2):
            if network_attempts >= hard_cap or deadline_exceeded:
                break

            if pass_idx == 1:
                remaining = deadline - self._clock()
                if remaining <= 0.0:
                    last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                    deadline_exceeded = True
                    break

                any_eligible = any(
                    _is_target_eligible_for_pass2(
                        target.name,
                        permanent_failed_targets=permanent_failed_targets,
                        circuit_breaker=self._circuit_breaker,
                        pass1_rate_limit_retry_at=pass1_rate_limit_retry_at,
                        pass1_local_rpm_denied=pass1_local_rpm_denied,
                        deadline=deadline,
                    )
                    for target in chain
                )
                if not any_eligible:
                    break

                if cfg.pass_backoff_s > 0.0:
                    await self._sleep(min(cfg.pass_backoff_s, remaining))
                    if deadline - self._clock() <= 0.0:
                        last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                        deadline_exceeded = True
                        break

            for target in chain:
                if network_attempts >= hard_cap or deadline_exceeded:
                    break

                if pass_idx == 1:
                    if target.name in permanent_failed_targets:
                        continue
                    if target.name in pass1_local_rpm_denied:
                        continue
                    if self._circuit_breaker.is_open(target.name):
                        continue
                    if target.name in pass1_rate_limit_retry_at:
                        retry_at = pass1_rate_limit_retry_at[target.name]
                        if retry_at is None or retry_at >= deadline:
                            continue
                        now = self._clock()
                        if now >= deadline:
                            last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                            deadline_exceeded = True
                            break
                        wait_s = max(0.0, retry_at - now)
                        if wait_s > 0.0:
                            await self._sleep(wait_s)
                            if deadline - self._clock() <= 0.0:
                                last_error = (
                                    f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                                )
                                deadline_exceeded = True
                                break
                elif self._circuit_breaker.is_open(target.name):
                    cooldown_left = self._circuit_breaker.remaining_cooldown(target.name)
                    skip_msg = redact_secrets(
                        (
                            f"Circuit breaker open for target {target.name!r} "
                            f"({cooldown_left:.1f}s remaining)"
                        ),
                        _active_secrets(),
                    )
                    skip_record = AttemptRecord(
                        role=role,
                        budget_key=budget_key,
                        target_name=target.name,
                        provider=target.provider,
                        model=target.model,
                        attempt_number=len(attempts) + 1,
                        status="circuit_open",
                        used_fenced_fallback=target.uses_fenced_fallback,
                        error_type="CircuitOpenError",
                        error_message=skip_msg,
                    )
                    attempts.append(skip_record)
                    self._telemetry.append(skip_record)
                    last_error = skip_record.error_message
                    continue

                target_messages = [dict(msg) for msg in base_messages]
                effective_max_tokens = max_tokens if max_tokens is not None else target.max_tokens
                use_fenced = target.uses_fenced_fallback
                response_format = _build_response_format(target, response_model)
                schema_key = (target.name, target.model, response_model.__name__)
                format_fallback = (
                    response_format is not None
                    and response_format["type"] == "json_schema"
                    and schema_key in self._rejected_schemas
                )
                if format_fallback:
                    response_format = {"type": "json_object"}

                while network_attempts < hard_cap:
                    # Re-check billing guard right before RPM/budget/transport (R7d).
                    _assert_billing_allowed_redacted(
                        target, env=self._env, secrets=_active_secrets()
                    )

                    remaining = deadline - self._clock()
                    if remaining <= 0.0:
                        last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                        deadline_exceeded = True
                        break

                    # Acquire local per-API-key RPM token BEFORE budget reservation and network
                    # invoke so deadline-rejected attempts never reserve budget or trip CB (b2).
                    if self._rpm_limiter is not None:
                        key_fp = api_key_fingerprint(target.api_key.get_secret_value())
                        try:
                            await self._rpm_limiter.acquire(key_fp, deadline=deadline)
                        except LocalRpmLimitError as rpm_exc:
                            secrets = _active_secrets()
                            sanitized_rpm_exc = _redact_router_error(rpm_exc, secrets)
                            rpm_msg = str(sanitized_rpm_exc)
                            rpm_record = AttemptRecord(
                                role=role,
                                budget_key=budget_key,
                                target_name=target.name,
                                provider=target.provider,
                                model=target.model,
                                attempt_number=len(attempts) + 1,
                                status="rate_limited_local",
                                used_fenced_fallback=use_fenced,
                                response_format_fallback=format_fallback,
                                error_type=type(rpm_exc).__name__,
                                error_message=rpm_msg,
                            )
                            attempts.append(rpm_record)
                            self._telemetry.append(rpm_record)
                            last_error = sanitized_rpm_exc
                            if pass_idx == 0:
                                pass1_local_rpm_denied.add(target.name)
                            break

                        remaining = deadline - self._clock()
                        if remaining <= 0.0:
                            last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                            deadline_exceeded = True
                            break

                    request_messages = _prepare_messages_for_target(
                        target_messages,
                        target,
                        response_model,
                    )

                    # Reserve before network invoke; BudgetExceededError propagates directly (R5).
                    reservation_id: str | None = None
                    estimated_prompt_tokens = estimate_messages_tokens(request_messages)
                    if (
                        daily_token_budget is not None
                        or self._global_daily_token_budget is not None
                    ):
                        estimated_tokens = estimated_prompt_tokens + effective_max_tokens
                        try:
                            reservation_id = await self._budget_store.reserve(
                                budget_key,
                                estimated_tokens,
                                source_daily_limit=daily_token_budget,
                                global_daily_limit=self._global_daily_token_budget,
                            )
                        except LLMRouterError as router_exc:
                            redacted_router_exc = _redact_router_error(
                                router_exc, _active_secrets()
                            )
                            if redacted_router_exc is not router_exc:
                                raise redacted_router_exc from None
                            raise
                        except Exception as reserve_exc:
                            scrubbed_reserve = redact_secrets(
                                f"Failed to reserve LLM token budget "
                                f"({type(reserve_exc).__name__}): {reserve_exc}",
                                _active_secrets(),
                            )
                            raise LLMBudgetPersistenceError(scrubbed_reserve) from None

                    entered_network = False
                    actual_tokens = 0
                    provider_usage_tokens: int | None = None
                    outcome: RawLLMOutcome | None = None
                    transport_exc: TransportError | None = None
                    attempt_start = 0.0
                    attempt_timeout_s = target.timeout_s
                    try_unwinding = False

                    try:
                        attempt_start = self._clock()
                        remaining = deadline - attempt_start
                        if remaining <= 0.0:
                            last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                            deadline_exceeded = True
                            break

                        attempt_timeout_s = min(target.timeout_s, remaining)
                        network_attempts += 1
                        entered_network = True
                        async with asyncio.timeout(attempt_timeout_s):
                            outcome = await self._transport.invoke(
                                target,
                                request_messages,
                                max_tokens=effective_max_tokens,
                                temperature=temperature,
                                timeout_s=attempt_timeout_s,
                                response_format=response_format,
                            )
                        resolved_tokens = _resolve_total_tokens(outcome)
                        actual_tokens = resolved_tokens
                        if resolved_tokens > 0:
                            provider_usage_tokens = resolved_tokens
                    except TimeoutError:
                        transport_exc = TransportTimeoutError(
                            f"LLM target {target.name!r} timed out after {attempt_timeout_s:.3f}s"
                        )
                    except TransportError as exc:
                        transport_exc = exc
                    except LLMRouterError as router_exc:
                        try_unwinding = True
                        redacted_router_exc = _redact_router_error(router_exc, _active_secrets())
                        if redacted_router_exc is not router_exc:
                            raise redacted_router_exc from None
                        raise
                    except BaseException:
                        try_unwinding = True
                        raise
                    finally:
                        if reservation_id is not None:
                            try:
                                await asyncio.shield(
                                    _finalize_reservation(
                                        self._budget_store,
                                        reservation_id,
                                        entered_network=entered_network,
                                        provider_usage_tokens=provider_usage_tokens,
                                        estimated_prompt_tokens=estimated_prompt_tokens,
                                    )
                                )
                            except LLMRouterError as fin_router_exc:
                                scrubbed_fin = _redact_router_error(
                                    fin_router_exc, _active_secrets()
                                )
                                if try_unwinding:
                                    _logger.warning(
                                        "Failed to finalize LLM budget reservation %s while "
                                        "unwinding: %s",
                                        reservation_id,
                                        scrubbed_fin,
                                    )
                                else:
                                    raise scrubbed_fin from None
                            except Exception as fin_exc:
                                scrubbed_fin_msg = redact_secrets(
                                    f"Failed to finalize LLM budget reservation "
                                    f"{reservation_id} ({type(fin_exc).__name__}): {fin_exc}",
                                    _active_secrets(),
                                )
                                if try_unwinding:
                                    _logger.warning("%s", scrubbed_fin_msg)
                                else:
                                    raise LLMBudgetPersistenceError(scrubbed_fin_msg) from None

                    attempt_end = self._clock()
                    latency_ms = max(0.0, (attempt_end - attempt_start) * 1000.0)

                    if transport_exc is not None:
                        status, http_status, open_now, retry_after_s = _classify_transport_error(
                            transport_exc
                        )
                        scrubbed_transport_exc = _redact_transport_error(
                            transport_exc, _active_secrets()
                        )
                        err_record = AttemptRecord(
                            role=role,
                            budget_key=budget_key,
                            target_name=target.name,
                            provider=target.provider,
                            model=target.model,
                            attempt_number=len(attempts) + 1,
                            status=status,
                            latency_ms=latency_ms,
                            http_status=http_status,
                            used_fenced_fallback=use_fenced,
                            response_format_fallback=format_fallback,
                            error_type=type(transport_exc).__name__,
                            error_message=str(scrubbed_transport_exc),
                        )
                        attempts.append(err_record)
                        self._telemetry.append(err_record)
                        last_error = scrubbed_transport_exc
                        if (
                            transport_exc.status_code == 400
                            and response_format is not None
                            and response_format["type"] == "json_schema"
                        ):
                            # Providers often hide why they refused a schema, so any 400 gets one
                            # try in json_object mode. It costs no attempt and no breaker hit.
                            if _names_schema(transport_exc):
                                self._rejected_schemas.add(schema_key)
                            response_format = {"type": "json_object"}
                            format_fallback = True
                            network_attempts -= 1
                            _logger.warning(
                                "LLM target %s refused json_schema for %s; using json_object",
                                target.name,
                                response_model.__name__,
                            )
                            continue
                        if open_now:
                            self._circuit_breaker.open_immediately(target.name)
                            permanent_failed_targets.add(target.name)
                        else:
                            self._circuit_breaker.record_failure(target.name)
                        if status == "rate_limited" and pass_idx == 0:
                            pass1_rate_limit_retry_at[target.name] = (
                                attempt_end + retry_after_s if retry_after_s is not None else None
                            )
                        break

                    if outcome is None:
                        raise RuntimeError("LLM transport returned neither outcome nor exception")
                    normalized_finish = normalize_finish_reason(outcome.finish_reason)

                    # ADR-002 R2: HTTP 200 provider_error payload / empty choices.
                    if outcome.provider_error is not None:
                        err_msg = redact_secrets(
                            outcome.provider_error or "Provider returned an error payload",
                            _active_secrets(),
                        )
                        provider_exc = TransportProviderError(err_msg, status_code=200)
                        provider_record = AttemptRecord(
                            role=role,
                            budget_key=budget_key,
                            target_name=target.name,
                            provider=target.provider,
                            model=target.model,
                            attempt_number=len(attempts) + 1,
                            status="provider_error",
                            latency_ms=latency_ms,
                            prompt_tokens=outcome.prompt_tokens,
                            completion_tokens=outcome.completion_tokens,
                            total_tokens=actual_tokens,
                            reasoning_tokens=outcome.reasoning_tokens,
                            finish_reason=normalized_finish,
                            http_status=200,
                            used_fenced_fallback=use_fenced,
                            response_format_fallback=format_fallback,
                            error_type=type(provider_exc).__name__,
                            error_message=err_msg,
                        )
                        attempts.append(provider_record)
                        self._telemetry.append(provider_record)
                        last_error = provider_exc
                        self._circuit_breaker.record_failure(target.name)
                        break

                    # Explicit truncation check BEFORE JSON extraction or validator (ADR-002).
                    if is_truncated_reason(outcome.finish_reason):
                        secrets = _active_secrets()
                        trunc_msg = redact_secrets(
                            (
                                f"Response from {target.name!r} truncated "
                                f"(finish_reason={outcome.finish_reason!r}, "
                                f"completion_tokens={outcome.completion_tokens})"
                            ),
                            secrets,
                        )
                        trunc_record = AttemptRecord(
                            role=role,
                            budget_key=budget_key,
                            target_name=target.name,
                            provider=target.provider,
                            model=target.model,
                            attempt_number=len(attempts) + 1,
                            status="truncated",
                            latency_ms=latency_ms,
                            prompt_tokens=outcome.prompt_tokens,
                            completion_tokens=outcome.completion_tokens,
                            total_tokens=actual_tokens,
                            reasoning_tokens=outcome.reasoning_tokens,
                            finish_reason=normalized_finish,
                            http_status=200,
                            used_fenced_fallback=use_fenced,
                            response_format_fallback=format_fallback,
                            error_type="LLMTruncationError",
                            error_message=trunc_msg,
                        )
                        attempts.append(trunc_record)
                        self._telemetry.append(trunc_record)
                        last_error = LLMTruncationError(
                            trunc_msg,
                            target_name=redact_secrets(target.name, secrets),
                            finish_reason=normalized_finish,
                            completion_tokens=outcome.completion_tokens,
                            attempts=attempts,
                        )
                        break

                    # Narrow self-correction boundary (ADR-002 R1, C5): ONLY ModelCorrectableError
                    # and ValidationError trigger feedback; infrastructure errors propagate.
                    try:
                        json_payload = extract_json_payload(outcome.text)
                        if response_format is not None and response_format["type"] == "json_schema":
                            json_payload = unwrap_strict_payload(json_payload)
                        parsed: T = response_model.model_validate_json(json_payload)
                        validator_result: Any = None
                        if validator is not None:
                            remaining_after_invoke = deadline - self._clock()
                            if remaining_after_invoke <= 0.0:
                                raise LLMValidatorTimeoutError(
                                    f"Call deadline of {effective_deadline_s:.3f}s exceeded "
                                    "before async validator execution"
                                )
                            try:
                                async with asyncio.timeout(remaining_after_invoke):
                                    validator_result = await validator(parsed)
                            except TimeoutError as timeout_exc:
                                detail = redact_secrets(
                                    str(timeout_exc)
                                    or (
                                        f"Async validator exceeded remaining deadline of "
                                        f"{remaining_after_invoke:.3f}s"
                                    ),
                                    _active_secrets(),
                                )
                                raise LLMValidatorTimeoutError(detail) from None
                    except (ModelCorrectableError, ValidationError) as exc:
                        secrets = _active_secrets()
                        val_msg = redact_secrets(str(exc), secrets)
                        val_record = AttemptRecord(
                            role=role,
                            budget_key=budget_key,
                            target_name=target.name,
                            provider=target.provider,
                            model=target.model,
                            attempt_number=len(attempts) + 1,
                            status="validation_error",
                            latency_ms=latency_ms,
                            prompt_tokens=outcome.prompt_tokens,
                            completion_tokens=outcome.completion_tokens,
                            total_tokens=actual_tokens,
                            reasoning_tokens=outcome.reasoning_tokens,
                            finish_reason=normalized_finish,
                            http_status=200,
                            used_fenced_fallback=use_fenced,
                            response_format_fallback=format_fallback,
                            error_type=type(exc).__name__,
                            error_message=val_msg,
                        )
                        attempts.append(val_record)
                        self._telemetry.append(val_record)
                        if isinstance(exc, LLMValidationError):
                            last_error = LLMValidationError(
                                val_msg,
                                raw_text=(
                                    redact_secrets(exc.raw_text, secrets)
                                    if exc.raw_text is not None
                                    else None
                                ),
                            )
                        elif isinstance(exc, ModelCorrectableError):
                            last_error = ModelCorrectableError(val_msg)
                        else:
                            last_error = LLMValidationError(val_msg)
                        can_retry = (
                            allow_self_correction
                            and self_corrections_used < self._config.max_self_corrections_per_call
                            and network_attempts < hard_cap
                        )
                        if can_retry:
                            self_corrections_used += 1
                            feedback = redact_secrets(
                                _build_self_correction_feedback(exc),
                                secrets,
                            )
                            target_messages = [
                                *target_messages,
                                {
                                    "role": "assistant",
                                    "content": redact_secrets(outcome.text, secrets),
                                },
                                {"role": "user", "content": feedback},
                            ]
                            continue
                        break
                    except LLMRouterError as router_exc:
                        redacted_router_exc = _redact_router_error(router_exc, _active_secrets())
                        if redacted_router_exc is not router_exc:
                            raise redacted_router_exc from None
                        raise

                    ok_record = AttemptRecord(
                        role=role,
                        budget_key=budget_key,
                        target_name=target.name,
                        provider=target.provider,
                        model=target.model,
                        attempt_number=len(attempts) + 1,
                        status="ok",
                        latency_ms=latency_ms,
                        prompt_tokens=outcome.prompt_tokens,
                        completion_tokens=outcome.completion_tokens,
                        total_tokens=actual_tokens,
                        reasoning_tokens=outcome.reasoning_tokens,
                        finish_reason=normalized_finish,
                        http_status=200,
                        used_fenced_fallback=use_fenced,
                        response_format_fallback=format_fallback,
                    )
                    attempts.append(ok_record)
                    self._telemetry.append(ok_record)
                    self._circuit_breaker.record_success(target.name)

                    total_latency_ms = max(0.0, (self._clock() - call_start) * 1000.0)
                    return RouterResult[T](
                        parsed=parsed,
                        raw_text=outcome.text,
                        role=role,
                        budget_key=budget_key,
                        target_name=target.name,
                        provider=target.provider,
                        model=target.model,
                        attempts=attempts,
                        used_fenced_fallback=use_fenced,
                        prompt_tokens=sum(a.prompt_tokens for a in attempts),
                        completion_tokens=sum(a.completion_tokens for a in attempts),
                        total_tokens=sum(a.total_tokens for a in attempts),
                        reasoning_tokens=sum(a.reasoning_tokens for a in attempts),
                        total_latency_ms=total_latency_ms,
                        validator_result=validator_result,
                    )

        raise LLMChainExhaustedError(
            role,
            attempts,
            _sanitize_last_error(last_error, _active_secrets()),
        )


__all__ = [
    "LLMRouter",
    "LLMTransport",
    "RawLLMOutcome",
    "TransportConnectionError",
    "TransportError",
    "TransportProviderError",
    "TransportRateLimitError",
    "TransportStatusError",
    "TransportTimeoutError",
]
