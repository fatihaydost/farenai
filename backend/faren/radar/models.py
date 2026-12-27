"""Core radar change event, health metrics, M3 analyst/alert/feedback, and scheduler contracts."""

from __future__ import annotations

import asyncio
import math
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from faren.time import UtcDatetime, validate_utc_datetime
from faren.urls import is_safe_clickable_http_url

MAX_FETCH_BACKOFF_EXP: int = 5
MIN_SCHEDULE_INTERVAL_S: int = 60
DEFAULT_APPROVED_SCHEDULE_INTERVAL_S: int = 3600
MAX_SCHEDULE_INTERVAL_S: int = 86_400
MAX_ANALYST_ITEMS_FOR_LLM: int = 15

_MAX_ALERT_LINK_LABEL_LENGTH: int = 160
_MAX_FEEDBACK_NOTE_LENGTH: int = 280

GraduationState = Literal["exploring", "probation", "scripted"]
HealthState = Literal[
    "healthy",
    "suspect",
    "confirmed_drift",
    "repairing",
    "probation",
    "needs_attention",
]
ChangeKind = Literal["new", "changed", "gone", "bulk_summary", "incident"]
RunStatus = Literal[
    "ok",
    "fetch_error",
    "extract_error",
    "quarantined",
    "needs_attention",
    "interrupted",
    "sandbox_unavailable",
]
AlertSeverity = Literal["high", "medium", "low"]
BriefStatus = Literal["pending", "ok", "fallback_host"]
FeedbackVote = Literal["up", "down"]
RunTriggerKind = Literal["manual", "scheduled"]


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _has_control_or_newline(value: str) -> bool:
    return any(
        ch in ("\r", "\n")
        or ord(ch) < 0x20
        or 0x7F <= ord(ch) <= 0x9F
        or unicodedata.category(ch) in {"Cc", "Zl", "Zp"}
        for ch in value
    )


def _require_single_line(
    value: str,
    field_name: str,
    *,
    max_length: int | None = None,
) -> str:
    if _has_control_or_newline(value):
        raise ValueError(f"{field_name} must be single-line and contain no control characters")
    trimmed = value.strip()
    if not trimmed:
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    if max_length is not None and len(trimmed) > max_length:
        raise ValueError(
            f"{field_name} must be at most {max_length} characters (got {len(trimmed)})"
        )
    return trimmed


def _validate_optional_single_line(
    value: str | None,
    field_name: str,
    *,
    max_length: int | None = None,
    blank_to_none: bool = False,
) -> str | None:
    if value is None:
        return None
    if _has_control_or_newline(value):
        raise ValueError(f"{field_name} must be single-line and contain no control characters")
    trimmed = value.strip()
    if not trimmed:
        if blank_to_none:
            return None
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    if max_length is not None and len(trimmed) > max_length:
        raise ValueError(
            f"{field_name} must be at most {max_length} characters (got {len(trimmed)})"
        )
    return trimmed


def _reject_bool_and_non_finite(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for numeric field")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Numeric field must be finite")
    return value


def compute_next_run_at(
    now: datetime,
    *,
    interval_s: int,
    consecutive_fetch_errors: int = 0,
    jitter_s: float = 0.0,
) -> datetime:
    """Compute the next scheduled UTC run time with capped exponential fetch-error backoff (C1)."""
    now_utc = validate_utc_datetime(now)

    if isinstance(interval_s, bool) or not isinstance(interval_s, int):
        raise ValueError(f"interval_s must be an int (not bool), got {interval_s!r}")
    if not (MIN_SCHEDULE_INTERVAL_S <= interval_s <= MAX_SCHEDULE_INTERVAL_S):
        raise ValueError(
            f"interval_s must be between {MIN_SCHEDULE_INTERVAL_S} and "
            f"{MAX_SCHEDULE_INTERVAL_S}, got {interval_s!r}"
        )

    if isinstance(consecutive_fetch_errors, bool) or not isinstance(consecutive_fetch_errors, int):
        raise ValueError(
            f"consecutive_fetch_errors must be an int (not bool), got {consecutive_fetch_errors!r}"
        )
    if consecutive_fetch_errors < 0:
        raise ValueError(f"consecutive_fetch_errors must be >= 0, got {consecutive_fetch_errors!r}")

    if isinstance(jitter_s, bool) or not isinstance(jitter_s, (int, float)):
        raise ValueError(f"jitter_s must be a finite non-negative number, got {jitter_s!r}")
    jitter_float = float(jitter_s)
    if not math.isfinite(jitter_float) or jitter_float < 0.0:
        raise ValueError(f"jitter_s must be finite and >= 0.0, got {jitter_s!r}")

    backoff_exp = min(consecutive_fetch_errors, MAX_FETCH_BACKOFF_EXP)
    backoff_s = min(interval_s * (2**backoff_exp), MAX_SCHEDULE_INTERVAL_S)
    return now_utc + timedelta(seconds=backoff_s + jitter_float)


class ChangeEvent(BaseModel):
    """Structured record-level, bulk-summary, or incident change emitted by a source run."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    record_key: str | None = None
    kind: ChangeKind
    changed_fields: list[str] = Field(default_factory=list)
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    quarantined: bool = False
    created_at: UtcDatetime

    @field_validator("event_id", "source_id", "run_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("record_key")
    @classmethod
    def _validate_record_key(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "record_key")
        return value

    @field_validator("changed_fields")
    @classmethod
    def _validate_changed_fields(cls, fields: list[str]) -> list[str]:
        seen: set[str] = set()
        for field_name in fields:
            _require_non_blank(field_name, "changed_fields item")
            if field_name in seen:
                raise ValueError(f"Duplicate field name {field_name!r} in changed_fields")
            seen.add(field_name)
        return fields

    @model_validator(mode="after")
    def _validate_kind_requirements(self) -> ChangeEvent:
        if self.kind == "changed" and not self.changed_fields:
            raise ValueError("ChangeEvent with kind='changed' requires non-empty changed_fields")
        if self.kind not in {"bulk_summary", "incident"} and self.record_key is None:
            raise ValueError(f"ChangeEvent with kind={self.kind!r} requires a non-empty record_key")
        return self


class HealthMetrics(BaseModel):
    """Per-run source health metrics and orthogonal Graduation/Health states (spec §3.6)."""

    model_config = ConfigDict(extra="forbid")

    record_count: int = Field(..., ge=0)
    rolling_median: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    key_overlap: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    required_fill_rate: float = Field(..., ge=0.0, le=1.0, allow_inf_nan=False)
    dom_fingerprint: str | None = None
    health_state: HealthState = "healthy"
    graduation_state: GraduationState = "exploring"

    @field_validator(
        "record_count",
        "rolling_median",
        "key_overlap",
        "required_fill_rate",
        mode="before",
    )
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("dom_fingerprint")
    @classmethod
    def _validate_dom_fingerprint(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "dom_fingerprint")
        return value


class RunResult(BaseModel):
    """Summary contract emitted at completion of a single source monitoring run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    spec_version: int = Field(..., ge=1)
    status: RunStatus
    started_at: UtcDatetime
    finished_at: UtcDatetime
    duration_ms: float = Field(..., ge=0.0, allow_inf_nan=False)
    records_extracted: int = Field(default=0, ge=0)
    changes_detected: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    health_metrics: HealthMetrics | None = None
    error_message: str | None = None

    @field_validator(
        "spec_version",
        "duration_ms",
        "records_extracted",
        "changes_detected",
        "llm_calls",
        "total_tokens",
        mode="before",
    )
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("run_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("error_message")
    @classmethod
    def _validate_error_message(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "error_message")
        return value

    @model_validator(mode="after")
    def _validate_timestamps(self) -> RunResult:
        if self.finished_at < self.started_at:
            raise ValueError("finished_at must be greater than or equal to started_at")
        return self


@runtime_checkable
class ScheduledRunExecutor(Protocol):
    """Shared execution boundary between ``RadarScheduler`` and ``SourceRunOrchestrator`` (C10)."""

    def get_source_lock(self, source_id: str) -> asyncio.Lock:
        """Return the per-source mutual-exclusion lock for ``source_id``."""
        ...

    async def run_source(
        self,
        source_id: str,
        *,
        trigger: RunTriggerKind = "manual",
        defer_analyst_dispatch: bool = False,
    ) -> RunResult:
        """Execute a monitoring run for ``source_id`` and return its ``RunResult``."""
        ...


class AlertLink(BaseModel):
    """Host-verified clickable record link attached to a Web or Telegram alert."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(..., min_length=1, max_length=_MAX_ALERT_LINK_LABEL_LENGTH)
    url: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    record_key: str = Field(..., min_length=1)

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str) -> str:
        return _require_single_line(value, "label", max_length=_MAX_ALERT_LINK_LABEL_LENGTH)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        if not is_safe_clickable_http_url(value):
            raise ValueError(f"AlertLink url must be a strict http:// or https:// URL: {value!r}")
        return value

    @field_validator("source_id", "record_key")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")


class ItemScore(BaseModel):
    """Grounded, host-verified scored change item inside a ``RadarBrief``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    record_key: str = Field(..., min_length=1)
    event_id: str | None = None
    title: str = Field(..., min_length=1)
    priority: AlertSeverity
    score: float = Field(..., ge=0.0, le=1.0, allow_inf_nan=False)
    reason: str = Field(..., min_length=1)
    url: str | None = None

    @field_validator("score", mode="before")
    @classmethod
    def _validate_score_input(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("source_id", "record_key")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("event_id")
    @classmethod
    def _validate_optional_event_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "event_id")
        return value

    @field_validator("title", "reason")
    @classmethod
    def _validate_single_line_text(cls, value: str, info: ValidationInfo) -> str:
        return _require_single_line(value, info.field_name or "text")

    @field_validator("url")
    @classmethod
    def _validate_optional_url(cls, value: str | None) -> str | None:
        if value is not None and not is_safe_clickable_http_url(value):
            raise ValueError(f"ItemScore url must be a strict http:// or https:// URL: {value!r}")
        return value


class RadarBrief(BaseModel):
    """Synthesized Analyst or host-fallback change summary for a Radar or standalone source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    brief_id: str = Field(..., min_length=1)
    radar_id: str | None = None
    source_id: str | None = None
    run_id: str | None = None
    headline: str = ""
    summary: str = ""
    items: list[ItemScore] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    change_event_ids: list[str] = Field(default_factory=list)
    analyst_model: str | None = None
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    status: BriefStatus = "pending"
    created_at: UtcDatetime

    @field_validator("brief_id")
    @classmethod
    def _validate_brief_id(cls, value: str) -> str:
        return _require_non_blank(value, "brief_id")

    @field_validator("radar_id", "source_id", "run_id", "analyst_model")
    @classmethod
    def _validate_optional_ids(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator("source_ids", "change_event_ids")
    @classmethod
    def _validate_id_lists(cls, values: list[str], info: ValidationInfo) -> list[str]:
        field_name = info.field_name or "identifier"
        for item in values:
            _require_non_blank(item, f"{field_name} item")
        return values

    @field_validator("llm_calls", "total_tokens", mode="before")
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_scope_and_status(self) -> RadarBrief:
        if self.radar_id is None and self.source_id is None:
            raise ValueError("RadarBrief requires at least one of radar_id or source_id")
        if self.status != "pending":
            _require_non_blank(self.headline, "headline")
            _require_non_blank(self.summary, "summary")
        return self


class WebAlert(BaseModel):
    """Host-templated Web notification contract rendered from a finalized ``RadarBrief``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    alert_id: str = Field(..., min_length=1)
    brief_id: str | None = None
    radar_id: str | None = None
    source_id: str | None = None
    run_id: str | None = None
    severity: AlertSeverity
    title: str = Field(..., min_length=1)
    body: str = Field(..., min_length=1)
    links: list[AlertLink] = Field(default_factory=list)
    probation_badge: str | None = None
    read_at: UtcDatetime | None = None
    created_at: UtcDatetime

    @field_validator("alert_id", "title", "body")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("brief_id", "radar_id", "source_id", "run_id")
    @classmethod
    def _validate_optional_ids(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator("probation_badge")
    @classmethod
    def _validate_probation_badge(cls, value: str | None) -> str | None:
        return _validate_optional_single_line(value, "probation_badge", max_length=64)

    @model_validator(mode="after")
    def _validate_scope(self) -> WebAlert:
        if self.radar_id is None and self.source_id is None:
            raise ValueError("WebAlert requires at least one of radar_id or source_id")
        return self


class FeedbackRecord(BaseModel):
    """User relevance feedback (up/down vote + optional note) for a tracked record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feedback_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    record_key: str = Field(..., min_length=1)
    event_id: str | None = None
    brief_id: str | None = None
    vote: FeedbackVote
    note: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @field_validator("feedback_id", "source_id", "record_key")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("event_id", "brief_id")
    @classmethod
    def _validate_optional_ids(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator("note")
    @classmethod
    def _validate_note(cls, value: str | None) -> str | None:
        return _validate_optional_single_line(
            value,
            "note",
            max_length=_MAX_FEEDBACK_NOTE_LENGTH,
            blank_to_none=True,
        )

    @model_validator(mode="after")
    def _validate_timestamps(self) -> FeedbackRecord:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be greater than or equal to created_at")
        return self


__all__ = [
    "MAX_ANALYST_ITEMS_FOR_LLM",
    "MAX_FETCH_BACKOFF_EXP",
    "MAX_SCHEDULE_INTERVAL_S",
    "DEFAULT_APPROVED_SCHEDULE_INTERVAL_S",
    "MIN_SCHEDULE_INTERVAL_S",
    "AlertLink",
    "AlertSeverity",
    "BriefStatus",
    "ChangeEvent",
    "ChangeKind",
    "FeedbackRecord",
    "FeedbackVote",
    "GraduationState",
    "HealthMetrics",
    "HealthState",
    "ItemScore",
    "RadarBrief",
    "RunResult",
    "RunStatus",
    "RunTriggerKind",
    "ScheduledRunExecutor",
    "WebAlert",
    "compute_next_run_at",
]
