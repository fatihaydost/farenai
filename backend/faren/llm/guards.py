"""Guards for LLMRouter: circuit breaker, reserve-then-settle budget, truncation, and JSON."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Literal

from faren.llm.models import BudgetExceededError, CircuitBreakerConfig, LLMValidationError

_FINISH_REASON_ALIASES: dict[str, str] = {
    "length": "length",
    "max_tokens": "length",
    "model_length": "length",
    "max_output_tokens": "length",
    "stop": "stop",
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_calls": "tool_calls",
    "tool_use": "tool_calls",
}

_FENCED_BLOCK_RE: re.Pattern[str] = re.compile(
    r"```([a-zA-Z0-9_-]*)[ \t]*\r?\n?(.*?)```",
    re.DOTALL,
)

_MAX_PROSE_SCAN_STARTS: int = 2_048


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _require_int_not_bool(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an int (bool is not allowed)")
    return value


class _NonFiniteJSONError(ValueError):
    """Internal sentinel raised when a JSON payload contains NaN/Infinity constants."""


def _reject_non_finite_constant(token: str) -> Any:
    raise _NonFiniteJSONError(f"Non-standard JSON constant {token!r} is not allowed")


@dataclass
class _CircuitState:
    consecutive_failures: int = 0
    opened_until: float | None = None


class CircuitBreaker:
    """Per-target circuit breaker with immediate open on permanent 4xx and half-open probe."""

    def __init__(
        self,
        config: CircuitBreakerConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config: CircuitBreakerConfig = config or CircuitBreakerConfig()
        self._clock: Callable[[], float] = clock or time.monotonic
        self._states: dict[str, _CircuitState] = {}
        self._lock = threading.Lock()

    @property
    def config(self) -> CircuitBreakerConfig:
        """Return the immutable circuit breaker configuration."""
        return self._config

    def is_open(self, key: str) -> bool:
        """Return True while ``key`` is in open cooldown; clears expired cooldown for probing."""
        _require_non_blank(key, "key")
        with self._lock:
            state = self._states.get(key)
            if state is None or state.opened_until is None:
                return False
            if self._clock() < state.opened_until:
                return True
            # Cooldown elapsed: allow a half-open probe while retaining consecutive_failures
            # so a failing probe immediately re-opens the circuit.
            state.opened_until = None
            return False

    def remaining_cooldown(self, key: str) -> float:
        """Return remaining open cooldown in seconds (0.0 if closed or elapsed)."""
        _require_non_blank(key, "key")
        with self._lock:
            state = self._states.get(key)
            if state is None or state.opened_until is None:
                return 0.0
            remaining = state.opened_until - self._clock()
            if remaining <= 0.0:
                state.opened_until = None
                return 0.0
            return remaining

    def record_failure(self, key: str) -> bool:
        """Record a transient failure for ``key`` and return True if the circuit is now open."""
        _require_non_blank(key, "key")
        with self._lock:
            state = self._states.setdefault(key, _CircuitState())
            state.consecutive_failures += 1
            if state.consecutive_failures >= self._config.failure_threshold:
                state.opened_until = self._clock() + self._config.cooldown_seconds
                return True
            return False

    def open_immediately(self, key: str) -> None:
        """Open ``key`` immediately for ``cooldown_seconds`` (ADR-002 R2 permanent 401/402/404)."""
        _require_non_blank(key, "key")
        with self._lock:
            state = self._states.setdefault(key, _CircuitState())
            state.consecutive_failures = max(
                state.consecutive_failures,
                self._config.failure_threshold,
            )
            state.opened_until = self._clock() + self._config.cooldown_seconds

    def record_success(self, key: str) -> None:
        """Reset failure count and close the circuit for ``key`` after a successful call."""
        _require_non_blank(key, "key")
        with self._lock:
            self._states.pop(key, None)


@dataclass(frozen=True)
class _BudgetReservation:
    day: str
    estimated: int
    source_key: str | None
    global_key: str | None


def _normalize_day_str(raw: date | datetime | str, field_name: str = "day_utc") -> str:
    if isinstance(raw, datetime):
        if raw.tzinfo is not None and raw.utcoffset() is not None:
            return raw.astimezone(UTC).date().isoformat()
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    if not isinstance(raw, str):
        raise ValueError(f"{field_name} must be a date, datetime, or YYYY-MM-DD str")
    _require_non_blank(raw, field_name)
    if len(raw) != 10 or date.fromisoformat(raw).isoformat() != raw:
        raise ValueError(f"{field_name} must be an ISO YYYY-MM-DD date string, got {raw!r}")
    return raw


class TokenBudgetTracker:
    """In-memory reserve-then-settle daily token budget guard keyed by ``budget_key`` (R5, C5)."""

    def __init__(self, *, today_fn: Callable[[], date | datetime | str] | None = None) -> None:
        self._today_fn: Callable[[], date | datetime | str] = today_fn or (
            lambda: datetime.now(UTC).date()
        )
        self._used: dict[tuple[str, str], int] = {}
        self._global_used: dict[tuple[str, str], int] = {}
        self._reservations: dict[str, _BudgetReservation] = {}
        self._lock = threading.Lock()

    def _current_day(self) -> str:
        raw = self._today_fn()
        return _normalize_day_str(raw, "day")

    def _reserved_for_locked(
        self,
        scope: Literal["source", "global"],
        budget_key: str,
        day: str,
    ) -> int:
        if scope == "source":
            return sum(
                res.estimated
                for res in self._reservations.values()
                if res.source_key == budget_key and res.day == day
            )
        return sum(
            res.estimated
            for res in self._reservations.values()
            if res.global_key == budget_key and res.day == day
        )

    def used_today(self, budget_key: str) -> int:
        """Return settled tokens consumed today for ``budget_key``."""
        _require_non_blank(budget_key, "budget_key")
        with self._lock:
            day = self._current_day()
            return self._used.get((budget_key, day), 0)

    def reserved_today(self, budget_key: str) -> int:
        """Return currently active unsettled reserved tokens today for ``budget_key``."""
        _require_non_blank(budget_key, "budget_key")
        with self._lock:
            day = self._current_day()
            return self._reserved_for_locked("source", budget_key, day)

    def daily_total(
        self,
        scope: Literal["source", "global"],
        budget_key: str,
        *,
        day_utc: str | None = None,
    ) -> int:
        """Return active reserved + settled tokens for ``(scope, budget_key, day_utc)``."""
        if scope not in ("source", "global"):
            raise ValueError(f"scope must be 'source' or 'global', got {scope!r}")
        _require_non_blank(budget_key, "budget_key")
        with self._lock:
            day = self._current_day() if day_utc is None else _normalize_day_str(day_utc, "day_utc")
            used_map = self._used if scope == "source" else self._global_used
            return used_map.get((budget_key, day), 0) + self._reserved_for_locked(
                scope, budget_key, day
            )

    def reserve(self, budget_key: str, estimated_tokens: int, daily_limit: int) -> str:
        """Reserve ``estimated_tokens`` against ``daily_limit`` before calling a provider.

        Raises ``BudgetExceededError`` without mutating state if ``used + reserved >= daily_limit``
        or ``used + reserved + estimated_tokens > daily_limit``.
        """
        limit = _require_int_not_bool(daily_limit, "daily_limit")
        if limit < 0:
            raise ValueError("daily_limit must be >= 0")
        return self.reserve_scoped(
            budget_key,
            estimated_tokens,
            source_daily_limit=limit,
            global_daily_limit=None,
        )

    def reserve_scoped(
        self,
        budget_key: str,
        estimated_tokens: int,
        *,
        source_daily_limit: int | None,
        global_daily_limit: int | None,
        global_key: str = "global",
    ) -> str:
        """Atomically check and reserve tokens against per-source and/or global daily caps."""
        _require_non_blank(budget_key, "budget_key")
        _require_non_blank(global_key, "global_key")
        est = _require_int_not_bool(estimated_tokens, "estimated_tokens")
        if est < 0:
            raise ValueError("estimated_tokens must be >= 0")

        src_limit: int | None = None
        if source_daily_limit is not None:
            src_limit = _require_int_not_bool(source_daily_limit, "source_daily_limit")
            if src_limit < 0:
                raise ValueError("source_daily_limit must be >= 0")

        glb_limit: int | None = None
        if global_daily_limit is not None:
            glb_limit = _require_int_not_bool(global_daily_limit, "global_daily_limit")
            if glb_limit < 0:
                raise ValueError("global_daily_limit must be >= 0")

        if src_limit is None and glb_limit is None:
            raise ValueError(
                "At least one of source_daily_limit or global_daily_limit must be provided"
            )

        with self._lock:
            day = self._current_day()

            if src_limit is not None:
                used_src = self._used.get((budget_key, day), 0)
                reserved_src = self._reserved_for_locked("source", budget_key, day)
                if (
                    used_src + reserved_src >= src_limit
                    or used_src + reserved_src + est > src_limit
                ):
                    raise BudgetExceededError(
                        budget_key,
                        used=used_src,
                        reserved=reserved_src,
                        requested=est,
                        daily_limit=src_limit,
                    )

            if glb_limit is not None:
                used_glb = self._global_used.get((global_key, day), 0)
                reserved_glb = self._reserved_for_locked("global", global_key, day)
                if (
                    used_glb + reserved_glb >= glb_limit
                    or used_glb + reserved_glb + est > glb_limit
                ):
                    raise BudgetExceededError(
                        global_key,
                        used=used_glb,
                        reserved=reserved_glb,
                        requested=est,
                        daily_limit=glb_limit,
                    )

            reservation_id = f"res_{uuid.uuid4().hex}"
            self._reservations[reservation_id] = _BudgetReservation(
                day=day,
                estimated=est,
                source_key=budget_key if src_limit is not None else None,
                global_key=global_key if glb_limit is not None else None,
            )
            return reservation_id

    def settle(self, reservation_id: str, actual_tokens: int) -> int:
        """Finalize ``reservation_id`` and record ``max(0, actual_tokens)`` on its original day.

        Idempotent: calling ``settle`` again for an already-settled, released, or unknown
        reservation leaves usage unchanged and returns ``0``.
        """
        _require_non_blank(reservation_id, "reservation_id")
        actual = _require_int_not_bool(actual_tokens, "actual_tokens")
        applied = max(0, actual)

        with self._lock:
            entry = self._reservations.pop(reservation_id, None)
            if entry is None:
                return 0
            if entry.source_key is not None:
                key = (entry.source_key, entry.day)
                self._used[key] = self._used.get(key, 0) + applied
            if entry.global_key is not None:
                key = (entry.global_key, entry.day)
                self._global_used[key] = self._global_used.get(key, 0) + applied
            return applied

    def release(self, reservation_id: str) -> int:
        """Release ``reservation_id`` strictly for pre-network failures without charging usage.

        Idempotent: returns released token count, or ``0`` if already settled/released/unknown.
        """
        _require_non_blank(reservation_id, "reservation_id")
        with self._lock:
            entry = self._reservations.pop(reservation_id, None)
            if entry is None:
                return 0
            return entry.estimated


def normalize_finish_reason(reason: str | None) -> str | None:
    """Normalize OpenAI, Anthropic, and gateway finish/stop reasons to canonical tokens."""
    if reason is None:
        return None
    cleaned = reason.strip().lower()
    if not cleaned:
        return None
    return _FINISH_REASON_ALIASES.get(cleaned, cleaned)


def is_truncated_reason(reason: str | None) -> bool:
    """Return True if a provider finish_reason / stop_reason indicates output truncation."""
    return normalize_finish_reason(reason) == "length"


def _try_decode_container(decoder: json.JSONDecoder, text: str) -> str | None:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        parsed = decoder.decode(stripped)
    except _NonFiniteJSONError as exc:
        raise LLMValidationError(str(exc), raw_text=text) from exc
    except RecursionError as exc:
        raise LLMValidationError(
            "JSON payload exceeds maximum nesting depth",
            raw_text=text,
        ) from exc
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(parsed, (dict, list)):
        return stripped
    return None


def _add_missing_closers(text: str) -> str | None:
    """Insert closing brackets a model forgot; ``None`` unless that alone can explain the error.

    Text that stops inside a string or after anything but a bracket has lost content, not
    brackets, and is left to fail.
    """
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[" or stripped[-1] not in "}]":
        return None
    closer_of = {"{": "}", "[": "]"}
    out: list[str] = []
    expected: list[str] = []
    in_string = escaped = False
    for char in stripped:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in closer_of:
            expected.append(closer_of[char])
        elif char in "}]":
            if char not in expected:
                return None
            while expected[-1] != char:
                out.append(expected.pop())
            expected.pop()
        out.append(char)
    if in_string:
        return None
    return "".join(out) + "".join(reversed(expected))


def extract_json_payload(text: str) -> str:
    """Extract and validate a JSON object or array from raw, fenced, or prose-wrapped LLM text.

    Raises ``LLMValidationError`` if no valid RFC-8259 JSON object or array can be extracted.
    """
    if not text or not text.strip():
        raise LLMValidationError("LLM output was empty; expected JSON payload", raw_text=text)

    cleaned = text.lstrip("\ufeff").strip()
    decoder = json.JSONDecoder(parse_constant=_reject_non_finite_constant)

    # 1. Fast path: raw JSON object or array.
    direct = _try_decode_container(decoder, cleaned)
    if direct is not None:
        return direct

    # 2. Markdown code fences: prefer explicit ```json blocks before untagged ``` blocks.
    json_blocks: list[str] = []
    untagged_blocks: list[str] = []
    for match in _FENCED_BLOCK_RE.finditer(cleaned):
        lang = match.group(1).strip().lower()
        body = match.group(2)
        if lang == "json":
            json_blocks.append(body)
        elif lang == "":
            untagged_blocks.append(body)

    for block in (*json_blocks, *untagged_blocks):
        extracted = _try_decode_container(decoder, block)
        if extracted is not None:
            return extracted

    # 3. Complete content whose closing brackets are missing (seen with small models).
    for block in (cleaned, *json_blocks):
        balanced = _add_missing_closers(block)
        extracted = _try_decode_container(decoder, balanced) if balanced is not None else None
        if extracted is not None:
            return extracted

    # 4. Prose-wrapped fallback: scan top-level JSON containers with string-aware raw_decode.
    last_close_brace = cleaned.rfind("}")
    last_close_bracket = cleaned.rfind("]")
    first_list_candidate: str | None = None

    idx = 0
    length = len(cleaned)
    attempts = 0
    while idx < length and attempts < _MAX_PROSE_SCAN_STARTS:
        next_obj = cleaned.find("{", idx) if idx <= last_close_brace else -1
        next_arr = cleaned.find("[", idx) if idx <= last_close_bracket else -1
        if next_obj == -1 and next_arr == -1:
            break
        if next_obj == -1:
            start = next_arr
        elif next_arr == -1:
            start = next_obj
        else:
            start = min(next_obj, next_arr)

        attempts += 1
        try:
            parsed, end_idx = decoder.raw_decode(cleaned, start)
        except _NonFiniteJSONError as exc:
            raise LLMValidationError(str(exc), raw_text=text) from exc
        except RecursionError as exc:
            raise LLMValidationError(
                "JSON payload exceeds maximum nesting depth",
                raw_text=text,
            ) from exc
        except json.JSONDecodeError as exc:
            # Advance past bytes already parsed inside an incomplete/malformed JSON structure
            # so nested sub-objects inside truncated JSON are never extracted as whole payloads.
            idx = max(start + 1, exc.pos)
            continue
        except ValueError:
            idx = start + 1
            continue

        if isinstance(parsed, dict):
            return cleaned[start:end_idx]
        if isinstance(parsed, list) and first_list_candidate is None:
            first_list_candidate = cleaned[start:end_idx]
        idx = end_idx

    if first_list_candidate is not None:
        return first_list_candidate

    raise LLMValidationError(
        "Could not extract a valid JSON object or array from LLM output",
        raw_text=text,
    )


def _utf8_byte_length(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, Mapping):
        return sum(_utf8_byte_length(k) + _utf8_byte_length(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return sum(_utf8_byte_length(item) for item in value)
    return len(str(value).encode("utf-8"))


def estimate_messages_tokens(messages: Sequence[Mapping[str, Any]]) -> int:
    """Conservatively estimate prompt tokens for chat messages without external tokenizer deps."""
    if not messages:
        return 0
    total = 2  # Assistant reply priming overhead.
    for msg in messages:
        byte_len = _utf8_byte_length(msg)
        total += 4 + (byte_len + 3) // 4
    return total


__all__ = [
    "CircuitBreaker",
    "TokenBudgetTracker",
    "estimate_messages_tokens",
    "extract_json_payload",
    "is_truncated_reason",
    "normalize_finish_reason",
]
