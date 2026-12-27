"""Frozen HTTP API Data Transfer Objects (DTOs) with cursor pagination and M2c contracts."""

from __future__ import annotations

import math
import unicodedata
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from faren.actions.models import McpTransport
from faren.browser.config import BrowserSandboxMode
from faren.llm.models import MIN_MAX_TOKENS, ResponseFormatMode, RoleName
from faren.providers import ProviderModel, ProviderPreset
from faren.radar.models import (
    DEFAULT_APPROVED_SCHEDULE_INTERVAL_S,
    MAX_SCHEDULE_INTERVAL_S,
    MIN_SCHEDULE_INTERVAL_S,
    AlertSeverity,
    BriefStatus,
    ChangeKind,
    FeedbackVote,
    GraduationState,
    HealthState,
    RunStatus,
)
from faren.records.models import (
    DISALLOWED_KEY_FIELD_TYPES,
    Expectations,
    RecordSchema,
    RecordStatus,
)
from faren.sources.models import (
    MAX_SUMMARY_LENGTH,
    ExtractorSpec,
    FetchPlan,
    FetchTier,
    Learning,
    SourceSpec,
    SpecAuthor,
)
from faren.storage.repositories import (
    PREFERENCE_RULE_PATTERN_MAX_CHARS,
    PREFERENCE_RULE_PATTERN_MIN_CHARS,
    AppLocale,
    ExploreSessionState,
    McpToolCallStatus,
    McpToolInvocationKind,
    McpToolPolicy,
    PendingActionStatus,
    PreferenceRuleKind,
    PreferenceRuleOrigin,
    ProbationOutcome,
    RadarStatus,
    RepairAttemptStatus,
    RepairTriggerReason,
)
from faren.storage.secrets import SecretKind
from faren.time import UtcDatetime
from faren.urls import is_safe_clickable_http_url

RunRowStatus = Literal[
    "running",
    "ok",
    "fetch_error",
    "extract_error",
    "quarantined",
    "needs_attention",
    "interrupted",
    "sandbox_unavailable",
]
SandboxImagePinSource = Literal["env", "file", "none"]
ExtractorKind = Literal["builtin", "code"]
CanaryDiffStatus = Literal["matched", "mismatch", "missing"]
EditableProviderKind = Literal["openrouter", "openai_compat"]
ModelConfigSourceKind = Literal["database", "default"]
ProviderKeySource = Literal["stored", "file", "none"]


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


def _validate_unique_non_blank_fields(fields: list[str], *, label: str) -> list[str]:
    seen: set[str] = set()
    for field_name in fields:
        _require_non_blank(field_name, f"{label} item")
        if field_name in seen:
            raise ValueError(f"Duplicate field name {field_name!r} in {label}")
        seen.add(field_name)
    return fields


def _has_control_or_newline(value: str) -> bool:
    return any(
        ch in ("\r", "\n")
        or ord(ch) < 0x20
        or 0x7F <= ord(ch) <= 0x9F
        or unicodedata.category(ch) in {"Cc", "Zl", "Zp"}
        for ch in value
    )


def _validate_optional_single_line_text(
    value: str | None,
    *,
    field_name: str,
    max_length: int,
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
    if len(trimmed) > max_length:
        raise ValueError(
            f"{field_name} must be at most {max_length} characters (got {len(trimmed)})"
        )
    return trimmed


class HealthResponse(BaseModel):
    """Read-only health check payload reporting SQLite WAL mode, schema, sandbox pin, and LLM."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok"] = "ok"
    version: str
    db_journal_mode: str
    schema_version: str | None
    dev_loopback_allow: list[str] = Field(default=[])
    sandbox_image_pin_source: SandboxImagePinSource = "none"
    llm_configured: bool = False
    browser_available: bool = False
    browser_sandbox_mode: BrowserSandboxMode = "unavailable"


class LatestRunSummaryDTO(BaseModel):
    """Server-computed counts of non-quarantined changes from the latest run (m2 / C1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    new_count: int = Field(..., ge=0)
    changed_count: int = Field(..., ge=0)
    gone_count: int = Field(..., ge=0)
    total_events: int = Field(..., ge=0)

    @field_validator("new_count", "changed_count", "gone_count", "total_events", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_total_events(self) -> LatestRunSummaryDTO:
        expected = self.new_count + self.changed_count + self.gone_count
        if self.total_events != expected:
            raise ValueError(
                f"total_events ({self.total_events}) must equal "
                f"new_count + changed_count + gone_count ({expected})"
            )
        return self


class CanaryDiffRowDTO(BaseModel):
    """Single field-level comparison row emitted by the independent Canary verifier."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    field: str
    canary_value: Any = None
    extractor_value: Any = None
    status: CanaryDiffStatus


class ProbationVerificationDTO(BaseModel):
    """Persisted probation Canary verification record returned by probation & detail APIs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    verification_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    spec_version: int = Field(..., ge=1)
    run_id: str | None = None
    bundle_id: str | None = None
    record_set_fingerprint: str = Field(..., min_length=1)
    outcome: ProbationOutcome
    overlap_score: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    grounded_canary_count: int = Field(default=0, ge=0)
    canary_model: str | None = None
    used_distinct_model: bool | None = None
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    diff_table: list[CanaryDiffRowDTO] = Field(default=[])
    detail: str = ""
    created_at: UtcDatetime

    @field_validator("verification_id", "source_id", "record_set_fingerprint")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("run_id", "bundle_id", "canary_model")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator("diff_table", mode="before")
    @classmethod
    def _coerce_null_diff_table(cls, value: Any) -> Any:
        if value is None:
            return []
        return value

    @field_validator(
        "spec_version",
        "overlap_score",
        "grounded_canary_count",
        "llm_calls",
        "total_tokens",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SourceSummaryDTO(BaseModel):
    """Summary projection of a monitored source returned by ``GET /api/sources``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    seed_url: str = Field(..., min_length=1)
    active_spec_version: int | None = Field(default=None, ge=1)
    extractor_kind: ExtractorKind | None = None
    fetch_tier: FetchTier | None = None
    graduation_state: GraduationState
    health_state: HealthState
    is_stale: bool
    baseline_established: bool
    consecutive_suspect_runs: int = Field(..., ge=0)
    active_record_count: int = Field(..., ge=0)
    probation_verified_runs: int = Field(default=0, ge=0)
    probation_required_runs: int = Field(default=2, ge=1)
    latest_explore_state: ExploreSessionState | None = None
    last_run_at: UtcDatetime | None = None
    last_healthy_at: UtcDatetime | None = None
    last_run_status: RunRowStatus | None = None
    radar_id: str | None = None
    schedule_enabled: bool = False
    schedule_interval_s: int = Field(
        default=1800,
        ge=MIN_SCHEDULE_INTERVAL_S,
        le=MAX_SCHEDULE_INTERVAL_S,
    )
    notify_on_gone: bool = False
    next_run_at: UtcDatetime | None = None
    consecutive_fetch_errors: int = Field(default=0, ge=0)

    @field_validator("source_id", "name", "seed_url")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("radar_id")
    @classmethod
    def _validate_radar_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "radar_id")
        return value

    @field_validator(
        "active_spec_version",
        "consecutive_suspect_runs",
        "active_record_count",
        "probation_verified_runs",
        "probation_required_runs",
        "schedule_interval_s",
        "consecutive_fetch_errors",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class RepairAttemptSummaryDTO(BaseModel):
    """Read-only repair attempt summary exposed on ``SourceDetailDTO`` (D6, p6; omits raw patch)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: str = Field(..., min_length=1)
    from_spec_version: int = Field(..., ge=1)
    to_spec_version: int | None = Field(default=None, ge=2)
    trigger_reason: RepairTriggerReason
    attempt_number: int = Field(..., ge=1, le=2)
    status: RepairAttemptStatus
    shadow_overlap_score: float | None = Field(default=None, ge=0.0, le=1.0)
    shadow_fill_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    shadow_record_count: int | None = Field(default=None, ge=0)
    model: str | None = None
    detail: str | None = None
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    duration_ms: float | None = Field(default=None, ge=0.0)
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None

    @field_validator("attempt_id")
    @classmethod
    def _validate_attempt_id(cls, value: str) -> str:
        return _require_non_blank(value, "attempt_id")

    @field_validator(
        "from_spec_version",
        "to_spec_version",
        "attempt_number",
        "shadow_overlap_score",
        "shadow_fill_rate",
        "shadow_record_count",
        "llm_calls",
        "total_tokens",
        "duration_ms",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SourceRepairTriggerRequest(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/repair`` (accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceRepairStartResponse(BaseModel):
    """202 Accepted response returned by ``POST /api/sources/{source_id}/repair``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    health_state: HealthState
    from_spec_version: int = Field(..., ge=1)
    broken_bundle_id: str = Field(..., min_length=1)
    repair_attempts_today: int = Field(..., ge=0)
    max_daily_repair_attempts: int = Field(..., ge=1)
    queued_at: UtcDatetime

    @field_validator("source_id", "broken_bundle_id")
    @classmethod
    def _validate_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator(
        "from_spec_version",
        "repair_attempts_today",
        "max_daily_repair_attempts",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SourceDetailDTO(SourceSummaryDTO):
    """Detailed source projection returned by ``GET /api/sources/{source_id}``."""

    record_schema: RecordSchema | None = None
    record_key: list[str] = Field(default=[])
    schema_locked: bool = False
    last_error_message: str | None = None
    latest_run_summary: LatestRunSummaryDTO | None = None
    latest_probation_failure: ProbationVerificationDTO | None = None
    repair_attempts_for_incident: int = Field(default=0, ge=0)
    latest_repair_attempt: RepairAttemptSummaryDTO | None = None

    @field_validator("repair_attempts_for_incident", mode="before")
    @classmethod
    def _validate_repair_attempts_for_incident(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("record_key")
    @classmethod
    def _validate_record_key(cls, fields: list[str]) -> list[str]:
        return _validate_unique_non_blank_fields(fields, label="record_key")

    @field_validator("last_error_message")
    @classmethod
    def _validate_last_error_message(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "last_error_message")
        return value


class RecordDTO(BaseModel):
    """Persisted record representation returned by ``GET /api/sources/{source_id}/records``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    record_key: str = Field(..., min_length=1)
    data: dict[str, Any]
    status: RecordStatus
    first_seen: UtcDatetime
    last_seen: UtcDatetime

    @field_validator("record_key")
    @classmethod
    def _validate_record_key(cls, value: str) -> str:
        return _require_non_blank(value, "record_key")

    @model_validator(mode="after")
    def _validate_timestamps(self) -> RecordDTO:
        if self.last_seen < self.first_seen:
            raise ValueError("last_seen must be greater than or equal to first_seen")
        return self


class RecordsListResponse(BaseModel):
    """Cursor-paginated records page returned by ``GET /api/sources/{source_id}/records``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    is_stale: bool
    records: list[RecordDTO]
    total_count: int = Field(..., ge=0)
    next_cursor: str | None = None

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")

    @field_validator("total_count", mode="before")
    @classmethod
    def _validate_total_count(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("next_cursor")
    @classmethod
    def _validate_next_cursor(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "next_cursor")
        return value


class ChangeEventDTO(BaseModel):
    """Structured change event representation returned by ``GET /api/sources/{source_id}/change-events``."""  # noqa: E501

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    record_key: str | None = None
    kind: ChangeKind
    changed_fields: list[str]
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
        return _validate_unique_non_blank_fields(fields, label="changed_fields")


class ChangeEventsListResponse(BaseModel):
    """Cursor-paginated change events page returned by ``GET /api/sources/{source_id}/change-events``."""  # noqa: E501

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    events: list[ChangeEventDTO]
    total_count: int = Field(..., ge=0)
    next_cursor: str | None = None

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")

    @field_validator("total_count", mode="before")
    @classmethod
    def _validate_total_count(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("next_cursor")
    @classmethod
    def _validate_next_cursor(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "next_cursor")
        return value


class RunTriggerRequest(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/run`` (M1 accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class RunTriggerResponse(BaseModel):
    """Result payload returned by ``POST /api/sources/{source_id}/run``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    status: RunStatus
    records_extracted: int = Field(..., ge=0)
    changes_detected: int = Field(..., ge=0)
    health_state: HealthState
    is_stale: bool
    duration_ms: float = Field(..., ge=0.0, allow_inf_nan=False)

    @field_validator("run_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("records_extracted", "changes_detected", "duration_ms", mode="before")
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SourceRebaselineRequest(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/rebaseline``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    confirm: Literal[True]

    @field_validator("confirm", mode="before")
    @classmethod
    def _require_strict_true(cls, value: Any) -> Any:
        if value is not True:
            raise ValueError("confirm must be boolean true")
        return value


class SourceRebaselineResponse(BaseModel):
    """Result payload returned by ``POST /api/sources/{source_id}/rebaseline``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: SourceDetailDTO
    run_id: str = Field(..., min_length=1)
    archived_count: int = Field(..., ge=0)
    new_baseline_count: int = Field(..., ge=0)

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str) -> str:
        return _require_non_blank(value, "run_id")

    @field_validator("archived_count", "new_baseline_count", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class ExploreCandidateSpecSummaryDTO(BaseModel):
    """Candidate SourceSpec summary shown during preview approval (omits raw extractor source)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(..., ge=1)
    record_schema: RecordSchema
    record_key: list[str] = Field(..., min_length=1)
    expectations: Expectations
    extractor_kind: ExtractorKind
    fetch_tier: FetchTier = "static_http"
    domain_changed: bool = False
    candidate_seed_url: str | None = None
    summary: str = Field(default="", max_length=MAX_SUMMARY_LENGTH)

    @field_validator("version", mode="before")
    @classmethod
    def _validate_version(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("record_key")
    @classmethod
    def _validate_record_key(cls, fields: list[str]) -> list[str]:
        return _validate_unique_non_blank_fields(fields, label="record_key")

    @model_validator(mode="after")
    def _validate_record_key_against_schema(self) -> ExploreCandidateSpecSummaryDTO:
        fields_by_name = self.record_schema.field_map()
        for key_field in self.record_key:
            field_def = fields_by_name.get(key_field)
            if field_def is None:
                raise ValueError(f"record_key field {key_field!r} is not defined in record_schema")
            if not field_def.required:
                raise ValueError(f"record_key field {key_field!r} must be a required schema field")
            if field_def.type in DISALLOWED_KEY_FIELD_TYPES:
                raise ValueError(
                    f"record_key field {key_field!r} has disallowed type {field_def.type!r} "
                    "(float and bool fields are forbidden in record_key)"
                )
        return self


class ExploreSessionDTO(BaseModel):
    """Public explore session representation returned by explore status and lifecycle routes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    state: ExploreSessionState
    goal: str | None = None
    feedback_note: str | None = None
    confirm_schema_reset: bool = False
    snapshot_bundle_id: str | None = None
    candidate_spec: ExploreCandidateSpecSummaryDTO | None = None
    preview_records: list[dict[str, Any]] = Field(default=[])
    preview_record_count: int = Field(default=0, ge=0)
    explorer_model: str | None = None
    turns_used: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    failure_reason: str | None = None
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    updated_at: UtcDatetime

    @field_validator("session_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("snapshot_bundle_id", "explorer_model", "failure_reason")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator("preview_record_count", "turns_used", "total_tokens", mode="before")
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_timestamps(self) -> ExploreSessionDTO:
        if self.updated_at < self.started_at:
            raise ValueError("updated_at must be greater than or equal to started_at")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must be greater than or equal to started_at")
        return self


class ExploreStartRequest(BaseModel):
    """Request payload for ``POST /api/sources/explore``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(..., min_length=1, max_length=120)
    seed_url: str = Field(..., min_length=1)
    goal: str | None = Field(default=None, max_length=500)
    fetch_tier: FetchTier | None = None
    secret_header_refs: dict[str, str] | None = Field(default=None, max_length=4)

    @field_validator("name", "seed_url")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")


class ExploreStartResponse(BaseModel):
    """Accepted response returned by ``POST /api/sources/explore``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: SourceSummaryDTO
    session: ExploreSessionDTO


class ExploreApproveRequest(BaseModel):
    """Request payload for ``POST /api/explore-sessions/{session_id}/approve`` (accepts ``{}``).

    ``untracked_fields`` lists proposed schema fields whose value changes should NOT raise
    change events (for example vote counts or ranks). It is applied before the schema is locked.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    untracked_fields: list[str] | None = Field(default=None, max_length=64)
    schedule_enabled: bool = True
    schedule_interval_s: int = Field(
        default=DEFAULT_APPROVED_SCHEDULE_INTERVAL_S,
        ge=MIN_SCHEDULE_INTERVAL_S,
        le=MAX_SCHEDULE_INTERVAL_S,
        strict=True,
    )

    @field_validator("untracked_fields")
    @classmethod
    def _validate_untracked_fields(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        for name in value:
            if not isinstance(name, str) or not name.strip() or len(name) > 64:
                raise ValueError("untracked_fields entries must be non-blank names (<= 64 chars)")
            if name in cleaned:
                raise ValueError(f"Duplicate untracked field {name!r}")
            cleaned.append(name)
        return cleaned


class ExploreApproveResponse(BaseModel):
    """Response payload returned by ``POST /api/explore-sessions/{session_id}/approve``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: SourceDetailDTO
    session: ExploreSessionDTO


class ExploreRejectRequest(BaseModel):
    """Request payload for ``POST /api/explore-sessions/{session_id}/reject``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feedback_note: str | None = Field(default=None, max_length=500)
    retry: bool = False


class ExploreRejectResponse(BaseModel):
    """Response payload returned by ``POST /api/explore-sessions/{session_id}/reject``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rejected_session: ExploreSessionDTO
    next_session: ExploreSessionDTO | None = None


class ReExploreRequest(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/re-explore``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feedback_note: str | None = Field(default=None, max_length=500)
    confirm_schema_reset: bool = False
    fetch_tier: FetchTier | None = None
    seed_url: str | None = Field(default=None, min_length=1)
    secret_header_refs: dict[str, str] | None = Field(default=None, max_length=4)


class ReplayRequest(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/replay``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str = Field(..., min_length=1)

    @field_validator("bundle_id")
    @classmethod
    def _validate_bundle_id(cls, value: str) -> str:
        return _require_non_blank(value, "bundle_id")


class ReplayVerificationResponse(BaseModel):
    """Verification-only deterministic replay outcome returned by ``POST /replay`` (C2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    bundle_id: str = Field(..., min_length=1)
    spec_version: int = Field(..., ge=1)
    outcome: ProbationOutcome
    probation_verified_runs: int = Field(..., ge=0)
    probation_required_runs: int = Field(..., ge=1)
    graduation_state: GraduationState
    overlap_score: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    grounded_canary_count: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    detail: str = ""

    @field_validator("source_id", "bundle_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator(
        "spec_version",
        "probation_verified_runs",
        "probation_required_runs",
        "overlap_score",
        "grounded_canary_count",
        "llm_calls",
        "total_tokens",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class ProbationStatusResponse(BaseModel):
    """Probation verification state and audit history for ``GET /api/sources/{id}/probation``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    active_spec_version: int | None = Field(default=None, ge=1)
    graduation_state: GraduationState
    probation_verified_runs: int = Field(..., ge=0)
    probation_required_runs: int = Field(..., ge=1)
    verifications: list[ProbationVerificationDTO] = Field(default=[])
    latest_failure: ProbationVerificationDTO | None = None

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")

    @field_validator(
        "active_spec_version",
        "probation_verified_runs",
        "probation_required_runs",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SourceScheduleUpdateRequest(BaseModel):
    """Request payload for ``PATCH /api/sources/{source_id}/schedule``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schedule_enabled: bool | None = None
    schedule_interval_s: int | None = Field(
        default=None,
        ge=MIN_SCHEDULE_INTERVAL_S,
        le=MAX_SCHEDULE_INTERVAL_S,
    )
    notify_on_gone: bool | None = None
    radar_id: str | None = None

    @field_validator("schedule_interval_s", mode="before")
    @classmethod
    def _validate_interval_input(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("radar_id")
    @classmethod
    def _validate_radar_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "radar_id")
        return value

    @model_validator(mode="after")
    def _reject_explicit_null_non_nullable(self) -> SourceScheduleUpdateRequest:
        for field_name in ("schedule_enabled", "schedule_interval_s", "notify_on_gone"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class BriefItemScoreDTO(BaseModel):
    """Host-verified scored change item inside a ``BriefDTO``."""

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
    def _validate_score(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("source_id", "record_key", "title", "reason")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("event_id")
    @classmethod
    def _validate_event_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "event_id")
        return value

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str | None) -> str | None:
        if value is not None and not is_safe_clickable_http_url(value):
            raise ValueError(
                f"BriefItemScoreDTO url must be a safe clickable http:// or https:// URL: {value!r}"
            )
        return value


class BriefDTO(BaseModel):
    """Synthesized Analyst or host-fallback change brief returned by ``GET /api/briefs``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    brief_id: str = Field(..., min_length=1)
    radar_id: str | None = None
    source_id: str | None = None
    run_id: str | None = None
    status: BriefStatus
    headline: str = ""
    summary: str = ""
    items: list[BriefItemScoreDTO] = Field(default=[])
    source_ids: list[str] = Field(default=[])
    change_event_ids: list[str] = Field(default=[])
    model_used: str | None = None
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    probation_badge: str | None = None
    created_at: UtcDatetime

    @field_validator("brief_id")
    @classmethod
    def _validate_brief_id(cls, value: str) -> str:
        return _require_non_blank(value, "brief_id")

    @field_validator("radar_id", "source_id", "run_id", "model_used", "probation_badge")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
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
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class BriefsListResponse(BaseModel):
    """Cursor-paginated briefs list returned by ``GET /api/briefs`` (D4)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[BriefDTO]
    next_cursor: str | None = None

    @field_validator("next_cursor")
    @classmethod
    def _validate_next_cursor(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "next_cursor")
        return value


class RadarSummaryDTO(BaseModel):
    """Summary projection of a multi-source Radar returned by ``GET /api/radars``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    radar_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    status: RadarStatus = "active"
    enabled: bool = True
    member_count: int = Field(default=0, ge=0)
    unread_alert_count: int = Field(default=0, ge=0)
    latest_brief_at: UtcDatetime | None = None
    latest_brief_headline: str | None = None
    batch_running: bool = False
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @field_validator("radar_id", "name")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("member_count", "unread_alert_count", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_consistency(self) -> RadarSummaryDTO:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be greater than or equal to created_at")
        if self.enabled != (self.status == "active"):
            raise ValueError("enabled must match status == 'active'")
        return self


class RadarDetailDTO(RadarSummaryDTO):
    """Detailed Radar projection returned by ``GET /api/radars/{radar_id}``."""

    sources: list[SourceSummaryDTO] = Field(default=[])
    recent_briefs: list[BriefDTO] = Field(default=[])


class RadarsListResponse(BaseModel):
    """Collection payload returned by ``GET /api/radars``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    radars: list[RadarSummaryDTO]


class RadarCreateRequest(BaseModel):
    """Request payload for ``POST /api/radars``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    source_ids: list[str] = Field(default=[])

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if _has_control_or_newline(value):
            raise ValueError("name must be single-line and contain no control characters")
        trimmed = _require_non_blank(value, "name").strip()
        if len(trimmed) > 120:
            raise ValueError("name must be at most 120 characters")
        return trimmed

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str) -> str:
        trimmed = value.strip()
        if len(trimmed) > 500:
            raise ValueError("description must be at most 500 characters")
        return trimmed

    @field_validator("source_ids")
    @classmethod
    def _validate_source_ids(cls, fields: list[str]) -> list[str]:
        return _validate_unique_non_blank_fields(fields, label="source_ids")


class RadarUpdateRequest(BaseModel):
    """Request payload for ``PATCH /api/radars/{radar_id}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    status: RadarStatus | None = None
    enabled: bool | None = None
    source_ids: list[str] | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if _has_control_or_newline(value):
            raise ValueError("name must be single-line and contain no control characters")
        trimmed = _require_non_blank(value, "name").strip()
        if len(trimmed) > 120:
            raise ValueError("name must be at most 120 characters")
        return trimmed

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if len(trimmed) > 500:
            raise ValueError("description must be at most 500 characters")
        return trimmed

    @field_validator("source_ids")
    @classmethod
    def _validate_source_ids(cls, fields: list[str] | None) -> list[str] | None:
        if fields is None:
            return None
        return _validate_unique_non_blank_fields(fields, label="source_ids")

    @model_validator(mode="after")
    def _validate_patch_fields(self) -> RadarUpdateRequest:
        for field_name in ("name", "description", "status", "enabled", "source_ids"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        if self.status is not None and self.enabled is not None:
            if self.enabled != (self.status == "active"):
                raise ValueError("status and enabled disagree; provide matching values or only one")
        return self


class RadarBatchRunRequest(BaseModel):
    """Request payload for ``POST /api/radars/{radar_id}/run`` (accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class RadarBatchStartResponse(BaseModel):
    """Accepted response payload returned by ``POST /api/radars/{radar_id}/run`` (HTTP 202)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    radar_id: str = Field(..., min_length=1)
    status: Literal["accepted"] = "accepted"
    accepted_source_ids: list[str] = Field(default=[])
    skipped_source_ids: list[str] = Field(default=[])
    started_at: UtcDatetime

    @field_validator("radar_id")
    @classmethod
    def _validate_radar_id(cls, value: str) -> str:
        return _require_non_blank(value, "radar_id")

    @field_validator("accepted_source_ids", "skipped_source_ids")
    @classmethod
    def _validate_id_lists(cls, fields: list[str], info: ValidationInfo) -> list[str]:
        return _validate_unique_non_blank_fields(fields, label=info.field_name or "source_ids")


class AlertLinkDTO(BaseModel):
    """Host-verified clickable record link attached to a Web alert."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(..., min_length=1, max_length=160)
    url: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    record_key: str = Field(..., min_length=1)

    @field_validator("label", "source_id", "record_key")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        if not is_safe_clickable_http_url(value):
            raise ValueError(
                f"AlertLinkDTO url must be a safe clickable http:// or https:// URL: {value!r}"
            )
        return value


class AlertDTO(BaseModel):
    """Host-templated Web alert returned by ``GET /api/alerts`` and ``POST /api/alerts/{id}/read``."""  # noqa: E501

    model_config = ConfigDict(extra="forbid", frozen=True)

    alert_id: str = Field(..., min_length=1)
    brief_id: str | None = None
    radar_id: str | None = None
    source_id: str | None = None
    run_id: str | None = None
    severity: AlertSeverity
    title: str = Field(..., min_length=1)
    body: str = Field(..., min_length=1)
    links: list[AlertLinkDTO] = Field(default=[])
    probation_badge: str | None = None
    read_at: UtcDatetime | None = None
    created_at: UtcDatetime

    @field_validator("alert_id", "title", "body")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("brief_id", "radar_id", "source_id", "run_id", "probation_badge")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value


class AlertsListResponse(BaseModel):
    """Cursor-paginated alerts page returned by ``GET /api/alerts`` (D4)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[AlertDTO]
    unread_count: int = Field(..., ge=0)
    next_cursor: str | None = None

    @field_validator("unread_count", mode="before")
    @classmethod
    def _validate_unread_count(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("next_cursor")
    @classmethod
    def _validate_next_cursor(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "next_cursor")
        return value


class AlertReadRequest(BaseModel):
    """Request payload for ``POST /api/alerts/{alert_id}/read`` (accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class AlertReadAllRequest(BaseModel):
    """Request payload for ``POST /api/alerts/read-all`` (accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class AlertsReadAllResponse(BaseModel):
    """Result payload returned by ``POST /api/alerts/read-all``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    updated_count: int = Field(..., ge=0)
    unread_count: int = Field(..., ge=0)

    @field_validator("updated_count", "unread_count", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class FeedbackDTO(BaseModel):
    """Persisted relevance vote and optional note returned by ``/api/feedback``."""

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

    @model_validator(mode="after")
    def _validate_timestamps(self) -> FeedbackDTO:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be greater than or equal to created_at")
        return self


class FeedbackCreateRequest(BaseModel):
    """Request payload for ``POST /api/feedback`` (upsert on ``(source_id, record_key)``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    record_key: str = Field(..., min_length=1)
    vote: FeedbackVote
    note: str | None = Field(default=None, max_length=280)
    event_id: str | None = None
    brief_id: str | None = None

    @field_validator("source_id", "record_key")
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
        return _validate_optional_single_line_text(
            value,
            field_name="note",
            max_length=280,
            blank_to_none=True,
        )


class FeedbackListResponse(BaseModel):
    """Collection payload returned by ``GET /api/feedback``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[FeedbackDTO]


# ---------------------------------------------------------------------------
# M5 DTOs: X-Ray, Specs, Manual Edit, Rollback, Snapshots, Usage, Secrets,
# Model Configs & Preferences
# ---------------------------------------------------------------------------


class DailyTokenUsagePointDTO(BaseModel):
    """Single UTC-day token and LLM call aggregation bucket."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    day_utc: str = Field(..., min_length=10, max_length=10)
    tokens: int = Field(..., ge=0)
    llm_calls: int = Field(..., ge=0)

    @field_validator("tokens", "llm_calls", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SourceUsageSummaryDTO(BaseModel):
    """Per-source 7-day UTC token usage and $0 steady-state run breakdown."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    days: list[DailyTokenUsagePointDTO]
    total_tokens_7d: int = Field(..., ge=0)
    total_llm_calls_7d: int = Field(..., ge=0)
    zero_llm_runs_7d: int = Field(..., ge=0)
    llm_runs_7d: int = Field(..., ge=0)

    @field_validator(
        "total_tokens_7d",
        "total_llm_calls_7d",
        "zero_llm_runs_7d",
        "llm_runs_7d",
        mode="before",
    )
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class WorkspaceUsageResponse(BaseModel):
    """Workspace-wide 7d/30d token usage returned by ``GET /api/usage``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    days_7d: list[DailyTokenUsagePointDTO]
    total_tokens_7d: int = Field(..., ge=0)
    total_tokens_30d: int = Field(..., ge=0)
    total_llm_calls_7d: int = Field(..., ge=0)
    total_llm_calls_30d: int = Field(..., ge=0)
    zero_llm_runs_30d: int = Field(..., ge=0)
    total_runs_30d: int = Field(..., ge=0)
    steady_state_zero_cost_ratio: float = Field(..., ge=0.0, le=1.0, allow_inf_nan=False)

    @field_validator(
        "total_tokens_7d",
        "total_tokens_30d",
        "total_llm_calls_7d",
        "total_llm_calls_30d",
        "zero_llm_runs_30d",
        "total_runs_30d",
        "steady_state_zero_cost_ratio",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class RunEventDTO(BaseModel):
    """Single persisted redacted X-Ray event row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str = Field(..., min_length=1)
    source_id: str | None = None
    radar_id: str | None = None
    run_id: str | None = None
    event_type: str = Field(..., min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: UtcDatetime


class SourceXRayResponse(BaseModel):
    """Agent X-Ray state, daily budgets, 7-day token strip, and persisted timeline."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    active_spec_version: int | None = Field(default=None, ge=1)
    graduation_state: GraduationState
    health_state: HealthState
    probation_verified_runs: int = Field(..., ge=0)
    probation_required_runs: int = Field(..., ge=1)
    health_canary_calls_today: int = Field(..., ge=0)
    max_daily_health_canary_calls: int = Field(..., ge=1)
    repair_attempts_today: int = Field(..., ge=0)
    max_daily_repair_attempts: int = Field(..., ge=1)
    usage_7d: SourceUsageSummaryDTO
    events: list[RunEventDTO]
    next_cursor: str | None = None


class SourceSpecVersionSummaryDTO(BaseModel):
    """Compact immutable ``SourceSpec`` version metadata for ``GET /api/sources/{id}/specs``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(..., ge=1)
    is_active: bool
    author: SpecAuthor
    summary: str
    fetch_tier: FetchTier
    extractor_kind: ExtractorKind
    schema_compatible_with_active: bool
    created_at: UtcDatetime


class SourceSpecListResponse(BaseModel):
    """Immutable spec version history list for a source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    active_spec_version: int | None = Field(default=None, ge=1)
    schema_locked: bool
    items: list[SourceSpecVersionSummaryDTO]


class SourceSpecDetailDTO(BaseModel):
    """Full immutable ``SourceSpec`` version detail."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    version: int = Field(..., ge=1)
    is_active: bool
    created_at: UtcDatetime
    spec: SourceSpec


class SourceSpecDiffResponse(BaseModel):
    """Unified extractor diff and structured plan/expectations changes between two versions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    from_version: int = Field(..., ge=1)
    to_version: int = Field(..., ge=1)
    extractor_unified_diff: str
    fetch_plan_changed: bool
    fetch_plan_diff: dict[str, Any] = Field(default_factory=dict)
    expectations_changed: bool
    expectations_diff: dict[str, Any] = Field(default_factory=dict)
    schema_changed: bool
    learnings_changed: bool


class DryRunResultDTO(BaseModel):
    """Sandbox dry-run execution outcome for manual spec edits."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    bundle_id: str | None = None
    records_extracted: int = Field(..., ge=0)
    preview_records: list[dict[str, Any]] = Field(default_factory=list)
    validation_errors: list[str] = Field(default_factory=list)
    stderr_tail: str = ""
    duration_ms: float = Field(..., ge=0.0, allow_inf_nan=False)


class ManualSpecEditPayloadDTO(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/specs/manual``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fetch_plan: FetchPlan | None = None
    expectations: Expectations | None = None
    extractor: ExtractorSpec | None = None
    record_schema: RecordSchema | None = None
    record_key: list[str] | None = None
    learnings: list[Learning] | None = None
    summary: str = Field(..., min_length=1, max_length=MAX_SUMMARY_LENGTH)
    dry_run: bool = False
    snapshot_bundle_id: str | None = None

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, value: str) -> str:
        return _require_non_blank(value, "summary")

    @field_validator("snapshot_bundle_id")
    @classmethod
    def _validate_bundle_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "snapshot_bundle_id")
        return value


class ManualSpecEditResponse(BaseModel):
    """Response payload for ``POST /api/sources/{source_id}/specs/manual``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dry_run_only: bool
    dry_run: DryRunResultDTO | None = None
    source: SourceDetailDTO | None = None
    spec: SourceSpecDetailDTO | None = None


class SpecRollbackRequest(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/specs/rollback``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_version: int = Field(..., ge=1)
    summary: str | None = Field(default=None, max_length=MAX_SUMMARY_LENGTH)

    @field_validator("target_version", mode="before")
    @classmethod
    def _validate_target_version(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("summary")
    @classmethod
    def _validate_optional_summary(cls, value: str | None) -> str | None:
        return _validate_optional_single_line_text(
            value,
            field_name="summary",
            max_length=MAX_SUMMARY_LENGTH,
            blank_to_none=True,
        )


class SpecRollbackResponse(BaseModel):
    """Response payload for ``POST /api/sources/{source_id}/specs/rollback``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: SourceDetailDTO
    spec: SourceSpecDetailDTO
    rolled_back_to_version: int = Field(..., ge=1)


class SnapshotDocMetaDTO(BaseModel):
    """Compact document metadata inside a persisted snapshot bundle."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    doc_index: int = Field(..., ge=0)
    url: str
    content_type: str
    status_code: int = Field(..., ge=100, le=599)
    is_pdf: bool
    xhr_count: int = Field(..., ge=0)
    xhr_urls: list[str] = Field(default_factory=list)


class SnapshotBundleSummaryDTO(BaseModel):
    """Snapshot bundle summary returned by ``GET /api/sources/{source_id}/snapshots``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    fetched_at: UtcDatetime
    document_count: int = Field(..., ge=0)
    size_bytes: int = Field(..., ge=0)
    pinned: bool
    is_last_healthy: bool
    documents: list[SnapshotDocMetaDTO] = Field(default_factory=list)


class SnapshotsListResponse(BaseModel):
    """Collection payload returned by ``GET /api/sources/{source_id}/snapshots``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    items: list[SnapshotBundleSummaryDTO]


class SnapshotPreviewResponse(BaseModel):
    """Bounded redacted snapshot document or XHR preview (max 32 KiB UTF-8)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    doc_index: int = Field(..., ge=0)
    xhr_index: int | None = Field(default=None, ge=0)
    url: str
    content_type: str
    size_bytes: int = Field(..., ge=0)
    is_pdf: bool
    truncated: bool
    preview_text: str


class SecretMetadataDTO(BaseModel):
    """Write-only public secret metadata (NEVER includes plaintext or ciphertext)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    secret_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1, max_length=64)
    kind: SecretKind
    allowed_domains: list[str]
    created_at: UtcDatetime
    updated_at: UtcDatetime
    referenced_by_source_ids: list[str] = Field(default_factory=list)
    referenced_by_mcp_server_ids: list[str] = Field(default_factory=list)


class SecretsListResponse(BaseModel):
    """Collection payload returned by ``GET /api/secrets``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[SecretMetadataDTO]


class SecretCreateRequest(BaseModel):
    """Write-only creation payload for ``POST /api/secrets``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(..., min_length=1, max_length=64)
    kind: SecretKind
    value: str = Field(..., min_length=1)
    allowed_domains: list[str] = Field(..., min_length=1)


class SecretUpdateRequest(BaseModel):
    """Write-only update/rotation payload for ``PUT /api/secrets/{name}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: SecretKind | None = None
    value: str | None = Field(default=None, min_length=1)
    allowed_domains: list[str] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> SecretUpdateRequest:
        if self.kind is None and self.value is None and self.allowed_domains is None:
            raise ValueError("Provide at least one of kind, value, or allowed_domains")
        return self


class SecretDeleteResponse(BaseModel):
    """Response payload for ``DELETE /api/secrets/{name}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    deleted: bool
    name: str = Field(..., min_length=1)


class ModelTargetDTO(BaseModel):
    """Editable model target preserving ``extra_body`` and structured-output settings (M5 C1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_name: str = Field(..., min_length=1, max_length=120)
    priority: int = Field(..., ge=1, le=1000)
    provider: EditableProviderKind
    model: str = Field(..., min_length=1, max_length=200)
    base_url: str | None = None
    extra_body: dict[str, Any] = Field(default_factory=dict)
    supports_structured_output: bool = True
    response_format_mode: ResponseFormatMode = "json_object"
    timeout_s: float = Field(default=30.0, gt=0.0, le=300.0, allow_inf_nan=False)
    max_tokens: int = Field(default=4096, ge=MIN_MAX_TOKENS, le=65536)
    enabled: bool = True

    @field_validator("target_name", "model")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("priority", "timeout_s", "max_tokens", mode="before")
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class RoleModelConfigDTO(BaseModel):
    """Ordered failover chain for one agent role."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: RoleName
    source: ModelConfigSourceKind
    targets: list[ModelTargetDTO]


class ModelConfigsListResponse(BaseModel):
    """All role model configurations and active billing guard flag."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    paid_models_allowed: bool
    llm_configured: bool
    roles: list[RoleModelConfigDTO]


class ModelConfigRoleUpdateRequest(BaseModel):
    """Request payload for ``PUT /api/model-configs/{role}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    targets: list[ModelTargetDTO] = Field(..., min_length=1, max_length=16)


class ModelConfigRoleUpdateResponse(BaseModel):
    """Response payload for ``PUT /api/model-configs/{role}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: RoleName
    source: ModelConfigSourceKind
    targets: list[ModelTargetDTO]
    reloaded: bool


class ProviderDTO(BaseModel):
    """A connected model provider; the key itself never leaves the server."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_id: str
    preset: ProviderPreset
    name: str
    base_url: str
    key_source: ProviderKeySource
    used_by_roles: list[RoleName]


class ProviderPresetDTO(BaseModel):
    """A kind of provider that can be connected, with where to get a key for it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    preset: ProviderPreset
    default_base_url: str | None
    key_url: str | None


class ProvidersListResponse(BaseModel):
    """Connected providers, the kinds that can be connected, and the free-only switch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[ProviderDTO]
    presets: list[ProviderPresetDTO]
    free_only: bool


class ProviderSaveRequest(BaseModel):
    """Connect a provider, or change one; an empty ``api_key`` keeps the stored key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    preset: ProviderPreset
    name: str | None = Field(default=None, max_length=80)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=4000)


class ProviderCheckRequest(ProviderSaveRequest):
    """Try a connection; ``provider_id`` lets the stored key stand in for an empty one."""

    provider_id: str | None = Field(default=None, max_length=64)


class ProviderCheckResponse(BaseModel):
    """Result of a connection check, which costs no tokens."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    latency_ms: int | None = None
    model_count: int = 0
    free_count: int = 0
    reason: Literal["key", "address", "timeout", "answer"] | None = None
    detail: str | None = None


class ProviderSaveResponse(BaseModel):
    """A saved provider; ``restart_required`` when FarenAI started without any model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: ProviderDTO
    restart_required: bool


class ProviderModelsResponse(BaseModel):
    """Models one provider offers, free ones first."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_id: str
    models: list[ProviderModel]


class ModelPolicyRequest(BaseModel):
    """Request payload for ``PUT /api/model-policy``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    free_only: bool


class PreferencesDTO(BaseModel):
    """Workspace preferences returned by ``GET /api/preferences``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ui_locale: AppLocale
    summarize_changes: bool = Field(
        ..., description="Whether a model writes the change summaries; off means $0 templates."
    )


class PreferencesUpdateRequest(BaseModel):
    """Request payload for ``PUT /api/preferences``; a setting left out keeps its value."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ui_locale: AppLocale | None = None
    summarize_changes: bool | None = None

    @model_validator(mode="after")
    def _require_a_setting(self) -> PreferencesUpdateRequest:
        if self.ui_locale is None and self.summarize_changes is None:
            raise ValueError("at least one preference is required")
        return self


# ---------------------------------------------------------------------------
# Today page
# ---------------------------------------------------------------------------


class TodayItemDTO(BaseModel):
    """One record that arrived or changed since the start of the reader's day."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    record_key: str
    kind: Literal["new", "changed"]
    title: str
    url: str | None
    seen_at: UtcDatetime
    published: date | None = Field(..., description="The record's own date, when it has one.")
    reason: str | None = Field(..., description="Sentence from an already written AI summary.")


class TodayLatestDTO(BaseModel):
    """Newest dated record of a source with nothing to report today."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str
    url: str | None
    published: date


class TodaySourceDTO(BaseModel):
    """What one source found today; counts cover items beyond the returned ones."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str
    new_count: int = Field(..., ge=0)
    changed_count: int = Field(..., ge=0)
    items: list[TodayItemDTO]
    latest: TodayLatestDTO | None


class TodayResponse(BaseModel):
    """Response payload for ``GET /api/today``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    since: UtcDatetime
    sources: list[TodaySourceDTO]


# ---------------------------------------------------------------------------
# M6a DTOs: MCP Server Registry, Default-Deny Tool Policies & Read-Only Tests
# ---------------------------------------------------------------------------


class McpDiscoveredToolDTO(BaseModel):
    """Sanitized metadata for a discovered MCP tool."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(..., min_length=1, max_length=128)
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    read_only_hint: bool | None = None


class McpServerDTO(BaseModel):
    """Registered Streamable HTTP MCP server with discovered tools and policies."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    server_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1, max_length=120)
    transport: McpTransport = "streamable_http"
    endpoint_url: str = Field(..., min_length=1)
    auth_secret_name: str | None = None
    auth_header_name: str = "Authorization"
    auth_prefix: str = ""
    enabled: bool = True
    timeout_s: float = Field(..., ge=1.0, le=60.0, allow_inf_nan=False)
    discovered_tools: list[McpDiscoveredToolDTO] = Field(default_factory=list)
    tool_policies: dict[str, McpToolPolicy] = Field(default_factory=dict)
    last_discovered_at: UtcDatetime | None = None
    last_error: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class McpServersListResponse(BaseModel):
    """Collection payload returned by ``GET /api/mcp-servers``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[McpServerDTO]


class McpServerCreateRequest(BaseModel):
    """Creation payload for ``POST /api/mcp-servers`` (remote Streamable HTTP only)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(..., min_length=1, max_length=120)
    endpoint_url: str = Field(..., min_length=1)
    transport: McpTransport = "streamable_http"
    auth_secret_name: str | None = Field(default=None, max_length=64)
    auth_header_name: str = Field(default="Authorization", min_length=1, max_length=128)
    auth_prefix: str = Field(default="", max_length=32)
    enabled: bool = True
    timeout_s: float = Field(default=15.0, ge=1.0, le=60.0, allow_inf_nan=False)

    @field_validator("timeout_s", mode="before")
    @classmethod
    def _validate_timeout(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("name", "endpoint_url", "auth_header_name")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("auth_secret_name")
    @classmethod
    def _validate_optional_secret(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            return None
        return value


class McpServerUpdateRequest(BaseModel):
    """Partial/full update payload for ``PUT /api/mcp-servers/{server_id}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str | None = Field(default=None, min_length=1, max_length=120)
    endpoint_url: str | None = Field(default=None, min_length=1)
    auth_secret_name: str | None = Field(default=None, max_length=64)
    auth_header_name: str | None = Field(default=None, min_length=1, max_length=128)
    auth_prefix: str | None = Field(default=None, max_length=32)
    enabled: bool | None = None
    timeout_s: float | None = Field(default=None, ge=1.0, le=60.0, allow_inf_nan=False)
    tool_policies: dict[str, McpToolPolicy] | None = None

    @field_validator("timeout_s", mode="before")
    @classmethod
    def _validate_timeout(cls, value: Any) -> Any:
        if value is None:
            return None
        return _reject_bool_and_non_finite(value)

    @field_validator("name", "endpoint_url", "auth_header_name")
    @classmethod
    def _validate_non_blank_when_present(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator("auth_secret_name")
    @classmethod
    def _validate_optional_secret(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _require_any_field(self) -> McpServerUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("Provide at least one field to update")
        return self


class McpServerDeleteResponse(BaseModel):
    """Response payload for ``DELETE /api/mcp-servers/{server_id}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    deleted: bool
    server_id: str = Field(..., min_length=1)


class McpServerDiscoverRequest(BaseModel):
    """Request payload for ``POST /api/mcp-servers/{server_id}/discover`` (accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class McpToolTestRequest(BaseModel):
    """Request payload for ``POST /api/mcp-servers/{server_id}/tools/{tool_name}/test``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    arguments: dict[str, Any] = Field(default_factory=dict)


class McpToolCallDTO(BaseModel):
    """Persisted bounded, redacted MCP tool call audit record."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    call_id: str = Field(..., min_length=1)
    server_id: str = Field(..., min_length=1)
    tool_name: str = Field(..., min_length=1, max_length=128)
    invocation_kind: McpToolInvocationKind
    args_json: str = "{}"
    status: McpToolCallStatus
    result_preview: str | None = None
    error_message: str | None = None
    duration_ms: int = Field(..., ge=0)
    created_at: UtcDatetime


class McpToolCallsListResponse(BaseModel):
    """Collection payload returned by ``GET /api/mcp-servers/{server_id}/calls``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    server_id: str = Field(..., min_length=1)
    items: list[McpToolCallDTO]


class PendingActionDTO(BaseModel):
    """Public HITL pending/executed/rejected/expired action record (M6b I1/m2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_id: str = Field(..., min_length=1)
    radar_id: str | None = None
    source_id: str | None = None
    brief_id: str | None = None
    server_id: str | None = None
    server_name_snapshot: str = Field(..., min_length=1, max_length=120)
    tool_name: str = Field(..., min_length=1, max_length=128)
    title: str = Field(..., min_length=1, max_length=160)
    rationale: str = ""
    proposed_args_json: str = "{}"
    executed_args_json: str | None = None
    status: PendingActionStatus
    tool_call_id: str | None = None
    result_preview: str | None = None
    error_message: str | None = None
    decision_note: str | None = None
    expires_at: UtcDatetime
    created_at: UtcDatetime
    decided_at: UtcDatetime | None = None
    executed_at: UtcDatetime | None = None


class PendingActionsListResponse(BaseModel):
    """Collection payload returned by ``GET /api/actions`` including live ``pending_count``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[PendingActionDTO]
    pending_count: int = Field(..., ge=0)


class ActionApproveRequest(BaseModel):
    """Request payload for ``POST /api/actions/{action_id}/approve`` (accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    arguments: dict[str, Any] | None = None
    decision_note: str | None = Field(default=None, max_length=500)


class ActionRejectRequest(BaseModel):
    """Request payload for ``POST /api/actions/{action_id}/reject`` (accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    decision_note: str | None = Field(default=None, max_length=500)


class SkillDTO(BaseModel):
    """Public user-defined (or built-in) Markdown+YAML Skill DTO (M6b H4)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    skill_id: str = Field(..., min_length=1)
    slug: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    instructions: str = Field(..., min_length=1, max_length=4000)
    tags: list[str] = Field(default_factory=list)
    scope_radar_id: str | None = None
    enabled: bool = True
    is_builtin: bool = False
    created_at: UtcDatetime
    updated_at: UtcDatetime


class SkillsListResponse(BaseModel):
    """Collection payload returned by ``GET /api/skills``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[SkillDTO]


class SkillCreateRequest(BaseModel):
    """Creation payload for ``POST /api/skills``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    instructions: str = Field(..., min_length=1, max_length=4000)
    tags: list[str] = Field(default_factory=list, max_length=10)
    scope_radar_id: str | None = None
    enabled: bool = True


class SkillUpdateRequest(BaseModel):
    """Partial update payload for ``PUT /api/skills/{skill_id}`` (C3 ``model_fields_set``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    instructions: str | None = Field(default=None, min_length=1, max_length=4000)
    tags: list[str] | None = Field(default=None, max_length=10)
    scope_radar_id: str | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> SkillUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("Provide at least one Skill field to update")
        for field_name in self.model_fields_set:
            if field_name != "scope_radar_id" and getattr(self, field_name) is None:
                raise ValueError(f"Field {field_name!r} must not be null")
        return self


class SkillDeleteResponse(BaseModel):
    """Response payload for ``DELETE /api/skills/{skill_id}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    deleted: bool
    skill_id: str = Field(..., min_length=1)


class SkillExportResponse(BaseModel):
    """Portable YAML-frontmatter Markdown export returned by ``GET /api/skills/{id}/export``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    skill_id: str = Field(..., min_length=1)
    slug: str = Field(..., min_length=1, max_length=64)
    markdown: str = Field(..., min_length=1)


class SkillImportRequest(BaseModel):
    """Import payload for ``POST /api/skills/import``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    markdown: str = Field(..., min_length=1)
    scope_radar_id: str | None = None


# ---------------------------------------------------------------------------
# M7 — Preference Rules, Telegram Delivery & Horizontal Template Gallery DTOs
# ---------------------------------------------------------------------------

TemplateFetchTierDTO = Literal["static_http", "browser"]


class PreferenceRuleDTO(BaseModel):
    """Serialized user-authored or distilled ``$0`` preference rule (M7 P2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str = Field(..., min_length=1)
    scope_radar_id: str | None = None
    source_id: str | None = None
    kind: PreferenceRuleKind
    pattern: str = Field(..., min_length=1, max_length=PREFERENCE_RULE_PATTERN_MAX_CHARS)
    field_name: str | None = None
    weight: float = Field(..., ge=0.0, le=1.0, allow_inf_nan=False)
    enabled: bool
    origin: PreferenceRuleOrigin
    created_at: UtcDatetime
    updated_at: UtcDatetime


class PreferenceRuleListResponse(BaseModel):
    """Response payload for ``GET /api/preference-rules``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[PreferenceRuleDTO] = Field(default_factory=list)


class PreferenceRuleCreateRequest(BaseModel):
    """Create payload for ``POST /api/preference-rules``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: PreferenceRuleKind
    pattern: str = Field(
        ...,
        min_length=PREFERENCE_RULE_PATTERN_MIN_CHARS,
        max_length=PREFERENCE_RULE_PATTERN_MAX_CHARS,
    )
    field_name: str | None = Field(default=None, max_length=64)
    weight: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    scope_radar_id: str | None = None
    source_id: str | None = None
    enabled: bool = True


class PreferenceRuleUpdateRequest(BaseModel):
    """Update payload for ``PUT /api/preference-rules/{rule_id}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: PreferenceRuleKind | None = None
    pattern: str | None = Field(
        default=None,
        min_length=PREFERENCE_RULE_PATTERN_MIN_CHARS,
        max_length=PREFERENCE_RULE_PATTERN_MAX_CHARS,
    )
    field_name: str | None = Field(default=None, max_length=64)
    weight: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    scope_radar_id: str | None = None
    source_id: str | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def _require_valid_fields(self) -> PreferenceRuleUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("Provide at least one preference rule field to update")
        nullable_fields = {"scope_radar_id", "source_id", "field_name"}
        for fname in self.model_fields_set:
            if fname not in nullable_fields and getattr(self, fname) is None:
                raise ValueError(f"Field {fname!r} must not be null")
        return self


class PreferenceRuleDeleteResponse(BaseModel):
    """Response payload for ``DELETE /api/preference-rules/{rule_id}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    deleted: bool
    rule_id: str = Field(..., min_length=1)


class PreferenceDistillRequest(BaseModel):
    """Trigger payload for ``POST /api/preference-rules/distill``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scope_radar_id: str | None = None
    source_id: str | None = None
    min_occurrences: int = Field(default=2, ge=2, le=10)
    use_llm: bool = False


class PreferenceDistillResponse(BaseModel):
    """Result payload for ``POST /api/preference-rules/distill``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    created: list[PreferenceRuleDTO] = Field(default_factory=list)
    skipped_existing: int = Field(..., ge=0)
    analyzed_feedback_count: int = Field(..., ge=0)
    mode: Literal["deterministic", "llm"]


class TelegramStatusDTO(BaseModel):
    """Non-sensitive status returned by ``GET /api/telegram/status`` (m3)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    configured: bool
    enabled: bool
    masked_chat_id: str | None = None
    last_sent_at: UtcDatetime | None = None
    last_error: str | None = None


class TelegramSettingsUpdateRequest(BaseModel):
    """Opt-in toggle payload for ``PUT /api/telegram/settings``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool


class TelegramTestRequest(BaseModel):
    """Optional JSON body for ``POST /api/telegram/test``."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class TelegramTestResponse(BaseModel):
    """Response payload for ``POST /api/telegram/test``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    message_id: int | None = None
    sent_at: UtcDatetime


class TelegramPollCallbacksRequest(BaseModel):
    """Optional JSON body for ``POST /api/telegram/poll-callbacks``."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class TelegramPollCallbacksResponse(BaseModel):
    """Response payload for ``POST /api/telegram/poll-callbacks``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    processed: int = Field(..., ge=0)
    ignored: int = Field(..., ge=0)
    updated_feedback_ids: list[str] = Field(default_factory=list)


class TemplateCardDTO(BaseModel):
    """Curated bilingual horizontal starter template card (M7 P4, C4)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    template_id: str = Field(..., min_length=1)
    category: str = Field(..., min_length=1)
    title_tr: str = Field(..., min_length=1)
    title_en: str = Field(..., min_length=1)
    summary_tr: str = Field(..., min_length=1)
    summary_en: str = Field(..., min_length=1)
    goal_tr: str = Field(..., min_length=1)
    goal_en: str = Field(..., min_length=1)
    recommended_fetch_tier: TemplateFetchTierDTO
    recommended_interval_s: int = Field(..., ge=60)
    starter_skill_slug: str = Field(..., min_length=1, max_length=64)
    starter_skill_installed: bool


class TemplateListResponse(BaseModel):
    """Response payload for ``GET /api/templates``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[TemplateCardDTO] = Field(default_factory=list)


class TemplateInstallSkillRequest(BaseModel):
    """Payload for ``POST /api/templates/{template_id}/install-skill``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scope_radar_id: str | None = None


__all__ = [
    "ActionApproveRequest",
    "ActionRejectRequest",
    "AlertDTO",
    "AlertLinkDTO",
    "AlertReadAllRequest",
    "AlertReadRequest",
    "AlertsListResponse",
    "AlertsReadAllResponse",
    "BriefDTO",
    "BriefItemScoreDTO",
    "BriefsListResponse",
    "CanaryDiffRowDTO",
    "CanaryDiffStatus",
    "ChangeEventDTO",
    "ChangeEventsListResponse",
    "DailyTokenUsagePointDTO",
    "DryRunResultDTO",
    "EditableProviderKind",
    "ModelPolicyRequest",
    "ProviderCheckRequest",
    "ProviderCheckResponse",
    "ProviderDTO",
    "ProviderKeySource",
    "ProviderModelsResponse",
    "ProviderPresetDTO",
    "ProviderSaveRequest",
    "ProviderSaveResponse",
    "ProvidersListResponse",
    "ExploreApproveRequest",
    "ExploreApproveResponse",
    "ExploreCandidateSpecSummaryDTO",
    "ExploreRejectRequest",
    "ExploreRejectResponse",
    "ExploreSessionDTO",
    "ExploreStartRequest",
    "ExploreStartResponse",
    "ExtractorKind",
    "FeedbackCreateRequest",
    "FeedbackDTO",
    "FeedbackListResponse",
    "HealthResponse",
    "LatestRunSummaryDTO",
    "ManualSpecEditPayloadDTO",
    "ManualSpecEditResponse",
    "McpDiscoveredToolDTO",
    "McpServerCreateRequest",
    "McpServerDTO",
    "McpServerDeleteResponse",
    "McpServerDiscoverRequest",
    "McpServerUpdateRequest",
    "McpServersListResponse",
    "McpToolCallDTO",
    "McpToolCallsListResponse",
    "McpToolTestRequest",
    "ModelConfigRoleUpdateRequest",
    "ModelConfigRoleUpdateResponse",
    "ModelConfigSourceKind",
    "ModelConfigsListResponse",
    "ModelTargetDTO",
    "PendingActionDTO",
    "PendingActionsListResponse",
    "PreferenceDistillRequest",
    "PreferenceDistillResponse",
    "PreferenceRuleCreateRequest",
    "PreferenceRuleDTO",
    "PreferenceRuleDeleteResponse",
    "PreferenceRuleListResponse",
    "PreferenceRuleUpdateRequest",
    "PreferencesDTO",
    "PreferencesUpdateRequest",
    "ProbationStatusResponse",
    "ProbationVerificationDTO",
    "RadarBatchRunRequest",
    "RadarBatchStartResponse",
    "RadarCreateRequest",
    "RadarDetailDTO",
    "RadarSummaryDTO",
    "RadarUpdateRequest",
    "RadarsListResponse",
    "ReExploreRequest",
    "RecordDTO",
    "RecordsListResponse",
    "RepairAttemptSummaryDTO",
    "ReplayRequest",
    "ReplayVerificationResponse",
    "RoleModelConfigDTO",
    "RunEventDTO",
    "RunRowStatus",
    "RunTriggerRequest",
    "RunTriggerResponse",
    "SandboxImagePinSource",
    "SecretCreateRequest",
    "SecretDeleteResponse",
    "SecretMetadataDTO",
    "SecretUpdateRequest",
    "SecretsListResponse",
    "SkillCreateRequest",
    "SkillDTO",
    "SkillDeleteResponse",
    "SkillExportResponse",
    "SkillImportRequest",
    "SkillUpdateRequest",
    "SkillsListResponse",
    "SnapshotBundleSummaryDTO",
    "SnapshotDocMetaDTO",
    "SnapshotPreviewResponse",
    "SnapshotsListResponse",
    "SourceDetailDTO",
    "SourceRebaselineRequest",
    "SourceRebaselineResponse",
    "SourceRepairStartResponse",
    "SourceRepairTriggerRequest",
    "SourceScheduleUpdateRequest",
    "SourceSpecDetailDTO",
    "SourceSpecDiffResponse",
    "SourceSpecListResponse",
    "SourceSpecVersionSummaryDTO",
    "SourceSummaryDTO",
    "SourceUsageSummaryDTO",
    "SourceXRayResponse",
    "SpecRollbackRequest",
    "SpecRollbackResponse",
    "TelegramPollCallbacksRequest",
    "TelegramPollCallbacksResponse",
    "TelegramSettingsUpdateRequest",
    "TelegramStatusDTO",
    "TelegramTestRequest",
    "TelegramTestResponse",
    "TemplateCardDTO",
    "TemplateFetchTierDTO",
    "TemplateInstallSkillRequest",
    "TemplateListResponse",
    "WorkspaceUsageResponse",
]
