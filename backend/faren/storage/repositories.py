"""Transactional SQLite repositories, row models, and opaque pagination cursors.

All repository methods execute synchronously on the caller-owned ``sqlite3.Connection``
inside an outer transaction (e.g. ``await db.run(...)``) and NEVER call ``commit()`` or
``rollback()``.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import Enum
from typing import Any, Final, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from faren.ids import new_ulid
from faren.radar.models import (
    ChangeEvent,
    ChangeKind,
    GraduationState,
    HealthMetrics,
    HealthState,
    RunResult,
)
from faren.records.models import Record, RecordSchema, RecordStatus, is_valid_http_url
from faren.sources.models import SnapshotBundle, SourceSpec
from faren.time import UtcDatetime, format_sqlite_utc, parse_sqlite_utc, validate_utc_datetime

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
ExploreSessionState = Literal[
    "running",
    "awaiting_approval",
    "approved",
    "rejected",
    "failed",
]
ProbationOutcome = Literal[
    "verified",
    "unchanged_skipped",
    "inconclusive",
    "failed",
]
RecordStatusFilter = Literal["all", "active", "gone"]
RadarStatus = Literal["active", "paused"]
BriefStatus = Literal["pending", "ok", "fallback_host"]
AlertSeverity = Literal["high", "medium", "low"]
FeedbackVote = Literal["up", "down"]
AuditActor = Literal["user", "agent", "system"]
AppLocale = Literal["tr", "en"]
McpToolPolicy = Literal["disabled", "read_only", "require_approval"]
McpToolInvocationKind = Literal["test", "read", "approved_action"]
McpToolCallStatus = Literal["ok", "error", "timeout", "blocked"]
PendingActionStatus = Literal[
    "pending",
    "executing",
    "executed",
    "failed",
    "rejected",
    "expired",
]

UI_LOCALE_SETTING_KEY: str = "ui_locale"
SUMMARIZE_CHANGES_SETTING_KEY: str = "summarize_changes"
DEFAULT_UI_LOCALE: AppLocale = "tr"
RUN_EVENT_PAYLOAD_MAX_BYTES: int = 16_384
AUDIT_LOG_DETAIL_MAX_BYTES: int = 8_192
RUN_EVENTS_RETENTION_DAYS: int = 90
AUDIT_LOG_RETENTION_DAYS: int = 90
MCP_TOOL_CALLS_RETENTION_DAYS: int = 90
PENDING_ACTION_RETENTION_DAYS: int = 90
MCP_TOOL_CALL_ARGS_MAX_BYTES: int = 8_192
MCP_TOOL_CALL_RESULT_MAX_BYTES: int = 16_384
MCP_TOOL_CALL_ERROR_MAX_BYTES: int = 1_024
MCP_SERVER_LAST_ERROR_MAX_CHARS: int = 500
MCP_SERVER_DISCOVERED_TOOLS_MAX_BYTES: int = 262_144
PENDING_ACTION_TITLE_MAX_CHARS: int = 160
PENDING_ACTION_RATIONALE_MAX_CHARS: int = 500
PENDING_ACTION_DECISION_NOTE_MAX_CHARS: int = 500
SKILL_SLUG_MAX_CHARS: int = 64
SKILL_NAME_MAX_CHARS: int = 120
SKILL_DESCRIPTION_MAX_CHARS: int = 500
SKILL_INSTRUCTIONS_MAX_CHARS: int = 4_000

DEFAULT_STALE_RUN_ERROR_MESSAGE: str = (
    "Run interrupted by unexpected process termination before completion"
)
DEFAULT_STALE_EXPLORE_FAILURE_REASON: str = (
    "Explore session interrupted by unexpected process termination before completion"
)

_CHANGE_EVENT_CURSOR_VERSION: int = 1
_RECORD_CURSOR_VERSION: int = 3
RECORD_POSITION_UNKNOWN: int = 2147483647
"""Stored ``records.position`` for rows whose page order is not known yet (sorted last)."""
_RADAR_BRIEF_CURSOR_VERSION: int = 1
_ALERT_CURSOR_VERSION: int = 1
_RUN_EVENT_CURSOR_VERSION: int = 1
_MAX_CURSOR_LENGTH: int = 8192
_MAX_PAGE_LIMIT: int = 200
_MAX_RADAR_NAME_LENGTH: int = 120
_MAX_RADAR_DESCRIPTION_LENGTH: int = 500
_MAX_FEEDBACK_NOTE_LENGTH: int = 280
_BASE64URL_UNPADDED_RE: re.Pattern[str] = re.compile(r"[A-Za-z0-9_-]+")
_ISO_DAY_RE: re.Pattern[str] = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_DELETE_CHUNK_SIZE: int = 500
_VALID_EXPLORE_SESSION_STATES: frozenset[str] = frozenset(
    {"running", "awaiting_approval", "approved", "rejected", "failed"}
)
_SOURCE_SELECT_COLUMNS: str = (
    "source_id, name, seed_url, active_spec_version, graduation_state, health_state, "
    "baseline_established, consecutive_suspect_runs, schema_locked, "
    "probation_verified_runs, probation_required_runs, last_healthy_bundle_id, "
    "last_run_at, last_healthy_at, created_at, updated_at, "
    "radar_id, schedule_enabled, schedule_interval_s, next_run_at, "
    "consecutive_fetch_errors, notify_on_gone, repair_attempts_for_incident, empty_since"
)
_REPAIR_ATTEMPT_SELECT_COLUMNS: str = (
    "attempt_id, source_id, run_id, from_spec_version, to_spec_version, trigger_reason, "
    "attempt_number, status, patch_ops_json, shadow_overlap_score, shadow_fill_rate, "
    "shadow_record_count, model, detail, llm_calls, total_tokens, duration_ms, "
    "started_at, finished_at"
)
_HEALTH_CANARY_SELECT_COLUMNS: str = (
    "check_id, source_id, spec_version, dom_fingerprint, outcome, extracted_count, "
    "estimated_count, llm_calls, total_tokens, checked_at"
)
_RADAR_BRIEF_SELECT_COLUMNS: str = (
    "brief_id, radar_id, source_id, run_id, headline, summary, items_json, "
    "source_ids_json, change_event_ids_json, analyst_model, llm_calls, "
    "total_tokens, status, created_at"
)
_ALERT_SELECT_COLUMNS: str = (
    "alert_id, brief_id, radar_id, source_id, run_id, severity, title, body, "
    "links_json, probation_badge, read_at, created_at"
)
_FEEDBACK_SELECT_COLUMNS: str = (
    "feedback_id, source_id, record_key, event_id, brief_id, vote, note, created_at, updated_at"
)


class _UnsetType(Enum):
    """Sentinel type distinguishing omitted nullable parameters from explicit ``None``."""

    UNSET = "UNSET"


_UNSET: Final = _UnsetType.UNSET


class InvalidCursorError(ValueError):
    """Raised when a pagination cursor string is malformed, corrupted, or wrong-typed."""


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


def _validate_positive_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError(f"limit must be a positive integer, got {limit!r}")
    return limit


def _validate_bounded_limit(limit: int, *, max_limit: int = _MAX_PAGE_LIMIT) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= max_limit):
        raise ValueError(f"limit must be an integer between 1 and {max_limit}, got {limit!r}")
    return limit


def _validate_non_negative_int(value: Any, field_name: str) -> int:
    _reject_bool_and_non_finite(value)
    if not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer, got {value!r}")
    return value


def _validate_positive_int(value: Any, field_name: str) -> int:
    _reject_bool_and_non_finite(value)
    if not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be an integer >= 1, got {value!r}")
    return value


def _validate_single_line_optional_note(
    value: str | None,
    *,
    max_length: int = _MAX_FEEDBACK_NOTE_LENGTH,
) -> str | None:
    if value is None:
        return None
    if any(
        ch in ("\r", "\n")
        or ord(ch) < 0x20
        or 0x7F <= ord(ch) <= 0x9F
        or unicodedata.category(ch) in {"Cc", "Zl", "Zp"}
        for ch in value
    ):
        raise ValueError("note must be single-line and contain no control characters")
    trimmed = value.strip()
    if not trimmed:
        return None
    if len(trimmed) > max_length:
        raise ValueError(f"note must be at most {max_length} characters (got {len(trimmed)})")
    return trimmed


def _parse_utc_day_bounds(day_utc: str) -> tuple[str, str]:
    if not isinstance(day_utc, str) or _ISO_DAY_RE.fullmatch(day_utc) is None:
        raise ValueError(f"day_utc must be strictly YYYY-MM-DD, got {day_utc!r}")
    try:
        parsed = date.fromisoformat(day_utc)
    except ValueError as exc:
        raise ValueError(f"day_utc is not a valid calendar date: {day_utc!r}") from exc
    next_day = parsed + timedelta(days=1)
    return f"{day_utc}T00:00:00.000000Z", f"{next_day.isoformat()}T00:00:00.000000Z"


def _encode_cursor_payload(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor_payload(cursor: str, *, expected_version: int) -> dict[str, Any]:
    if not isinstance(cursor, str) or not cursor or len(cursor) > _MAX_CURSOR_LENGTH:
        raise InvalidCursorError("Cursor must be a non-empty bounded string")
    if _BASE64URL_UNPADDED_RE.fullmatch(cursor) is None:
        raise InvalidCursorError("Cursor contains invalid base64url characters")
    if len(cursor) % 4 == 1:
        raise InvalidCursorError("Cursor has invalid base64url length")

    padded = cursor + ("=" * ((-len(cursor)) % 4))
    try:
        raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        raw_text = raw_bytes.decode("utf-8")
        parsed = json.loads(raw_text)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise InvalidCursorError("Cursor payload could not be decoded") from exc

    if not isinstance(parsed, dict):
        raise InvalidCursorError("Cursor payload must decode to a JSON object")
    version = parsed.get("v")
    if type(version) is not int or version != expected_version:
        raise InvalidCursorError("Unsupported cursor version")
    return cast(dict[str, Any], parsed)


def encode_record_cursor(
    record_key: str,
    *,
    status: RecordStatus = "active",
    position: int | None = None,
) -> str:
    """Encode an opaque v3 base64url cursor for ``RecordRepository.list_paginated``."""
    _require_non_blank(record_key, "record_key")
    if status not in ("active", "gone"):
        raise ValueError(f"Invalid record status for cursor: {status!r}")
    resolved_position = RECORD_POSITION_UNKNOWN if position is None else position
    if isinstance(resolved_position, bool) or resolved_position < 0:
        raise ValueError(f"Invalid record position for cursor: {resolved_position!r}")
    return _encode_cursor_payload(
        {
            "v": _RECORD_CURSOR_VERSION,
            "t": "records",
            "s": status,
            "p": resolved_position,
            "k": record_key,
        }
    )


def decode_record_cursor(cursor: str) -> tuple[RecordStatus, int, str]:
    """Decode an opaque v3 ``records`` cursor into ``(status, position, record_key)``."""
    payload = _decode_cursor_payload(cursor, expected_version=_RECORD_CURSOR_VERSION)
    if set(payload.keys()) != {"v", "t", "s", "p", "k"} or payload.get("t") != "records":
        raise InvalidCursorError("Cursor is not a valid records pagination cursor")
    status = payload.get("s")
    if status not in ("active", "gone"):
        raise InvalidCursorError("Records cursor status must be 'active' or 'gone'")
    position = payload.get("p")
    if not isinstance(position, int) or isinstance(position, bool) or position < 0:
        raise InvalidCursorError("Records cursor position must be a non-negative integer")
    record_key = payload.get("k")
    if not isinstance(record_key, str) or not record_key.strip():
        raise InvalidCursorError("Records cursor key must be a non-blank string")
    return cast(RecordStatus, status), position, record_key


def encode_change_event_cursor(*, created_at: datetime, event_id: str) -> str:
    """Encode an opaque base64url cursor for ``ChangeEventRepository.list_paginated``."""
    _require_non_blank(event_id, "event_id")
    created_at_utc = format_sqlite_utc(created_at)
    return _encode_cursor_payload(
        {
            "v": _CHANGE_EVENT_CURSOR_VERSION,
            "t": "change_events",
            "c": created_at_utc,
            "e": event_id,
        }
    )


def decode_change_event_cursor(cursor: str) -> tuple[datetime, str]:
    """Decode and validate an opaque ``change_events`` cursor into ``(created_at, event_id)``."""
    payload = _decode_cursor_payload(cursor, expected_version=_CHANGE_EVENT_CURSOR_VERSION)
    if set(payload.keys()) != {"v", "t", "c", "e"} or payload.get("t") != "change_events":
        raise InvalidCursorError("Cursor is not a valid change_events pagination cursor")
    created_raw = payload.get("c")
    event_id = payload.get("e")
    if not isinstance(created_raw, str) or not isinstance(event_id, str) or not event_id.strip():
        raise InvalidCursorError("Change events cursor fields must be non-blank strings")
    try:
        parsed_dt = parse_sqlite_utc(created_raw)
    except (TypeError, ValueError) as exc:
        raise InvalidCursorError("Change events cursor timestamp is invalid") from exc
    if format_sqlite_utc(parsed_dt) != created_raw:
        raise InvalidCursorError("Change events cursor timestamp must be canonical UTC")
    return parsed_dt, event_id


def encode_radar_brief_cursor(*, created_at: datetime, brief_id: str) -> str:
    """Encode an opaque base64url cursor for ``RadarBriefRepository.list_page``."""
    _require_non_blank(brief_id, "brief_id")
    created_at_utc = format_sqlite_utc(created_at)
    return _encode_cursor_payload(
        {
            "v": _RADAR_BRIEF_CURSOR_VERSION,
            "t": "radar_briefs",
            "c": created_at_utc,
            "b": brief_id,
        }
    )


def decode_radar_brief_cursor(cursor: str) -> tuple[datetime, str]:
    """Decode and validate an opaque ``radar_briefs`` cursor into ``(created_at, brief_id)``."""
    payload = _decode_cursor_payload(cursor, expected_version=_RADAR_BRIEF_CURSOR_VERSION)
    if set(payload.keys()) != {"v", "t", "c", "b"} or payload.get("t") != "radar_briefs":
        raise InvalidCursorError("Cursor is not a valid radar_briefs pagination cursor")
    created_raw = payload.get("c")
    brief_id = payload.get("b")
    if not isinstance(created_raw, str) or not isinstance(brief_id, str) or not brief_id.strip():
        raise InvalidCursorError("Radar briefs cursor fields must be non-blank strings")
    try:
        parsed_dt = parse_sqlite_utc(created_raw)
    except (TypeError, ValueError) as exc:
        raise InvalidCursorError("Radar briefs cursor timestamp is invalid") from exc
    if format_sqlite_utc(parsed_dt) != created_raw:
        raise InvalidCursorError("Radar briefs cursor timestamp must be canonical UTC")
    return parsed_dt, brief_id


def encode_alert_cursor(*, created_at: datetime, alert_id: str) -> str:
    """Encode an opaque base64url cursor for ``AlertRepository.list_page``."""
    _require_non_blank(alert_id, "alert_id")
    created_at_utc = format_sqlite_utc(created_at)
    return _encode_cursor_payload(
        {
            "v": _ALERT_CURSOR_VERSION,
            "t": "alerts",
            "c": created_at_utc,
            "a": alert_id,
        }
    )


def decode_alert_cursor(cursor: str) -> tuple[datetime, str]:
    """Decode and validate an opaque ``alerts`` cursor into ``(created_at, alert_id)``."""
    payload = _decode_cursor_payload(cursor, expected_version=_ALERT_CURSOR_VERSION)
    if set(payload.keys()) != {"v", "t", "c", "a"} or payload.get("t") != "alerts":
        raise InvalidCursorError("Cursor is not a valid alerts pagination cursor")
    created_raw = payload.get("c")
    alert_id = payload.get("a")
    if not isinstance(created_raw, str) or not isinstance(alert_id, str) or not alert_id.strip():
        raise InvalidCursorError("Alerts cursor fields must be non-blank strings")
    try:
        parsed_dt = parse_sqlite_utc(created_raw)
    except (TypeError, ValueError) as exc:
        raise InvalidCursorError("Alerts cursor timestamp is invalid") from exc
    if format_sqlite_utc(parsed_dt) != created_raw:
        raise InvalidCursorError("Alerts cursor timestamp must be canonical UTC")
    return parsed_dt, alert_id


def encode_run_event_cursor(*, event_id: str) -> str:
    """Encode an opaque base64url cursor for ``RunEventRepository.list_for_source``."""
    _require_non_blank(event_id, "event_id")
    return _encode_cursor_payload(
        {
            "v": _RUN_EVENT_CURSOR_VERSION,
            "t": "run_events",
            "e": event_id,
        }
    )


def decode_run_event_cursor(cursor: str) -> str:
    """Decode and validate an opaque ``run_events`` cursor into ``event_id``."""
    payload = _decode_cursor_payload(cursor, expected_version=_RUN_EVENT_CURSOR_VERSION)
    if set(payload.keys()) != {"v", "t", "e"} or payload.get("t") != "run_events":
        raise InvalidCursorError("Cursor is not a valid run_events pagination cursor")
    event_id = payload.get("e")
    if not isinstance(event_id, str) or not event_id.strip():
        raise InvalidCursorError("Run events cursor event_id must be a non-blank string")
    return event_id


def _redact_json_value(value: Any, secrets: Sequence[str]) -> Any:
    from faren.llm.redaction import redact_secrets

    if isinstance(value, str):
        return redact_secrets(value, secrets)
    if isinstance(value, dict):
        return {
            redact_secrets(str(key), secrets): _redact_json_value(item, secrets)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_json_value(item, secrets) for item in value]
    if isinstance(value, tuple):
        return [_redact_json_value(item, secrets) for item in value]
    return value


def redact_and_cap_json_payload(
    payload: dict[str, Any],
    *,
    max_bytes: int,
    secrets: Sequence[str] = (),
) -> tuple[str, dict[str, Any]]:
    """Redact secrets BEFORE truncating a JSON object to ``<= max_bytes`` UTF-8 bytes (M5 C3)."""
    from faren.llm.redaction import redact_secrets

    redacted_obj = cast(dict[str, Any], _redact_json_value(payload, secrets))
    raw_json = json.dumps(
        redacted_obj,
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
    )
    # Second pass over serialized JSON catches header/value patterns spanning dict keys & values
    # (e.g., {"Cookie": "..."} or {"Authorization": "..."}).
    scrubbed_json = redact_secrets(raw_json, secrets)
    try:
        parsed_after = json.loads(scrubbed_json)
        if isinstance(parsed_after, dict):
            canonical_obj: dict[str, Any] = cast(dict[str, Any], parsed_after)
            canonical_json = json.dumps(
                canonical_obj,
                separators=(",", ":"),
                sort_keys=True,
                ensure_ascii=False,
                allow_nan=False,
            )
        else:
            canonical_obj = redacted_obj
            canonical_json = raw_json
    except json.JSONDecodeError:
        canonical_obj = redacted_obj
        canonical_json = raw_json

    encoded = canonical_json.encode("utf-8")
    if len(encoded) <= max_bytes:
        return canonical_json, canonical_obj

    original_bytes = len(encoded)
    low = 0
    high = min(len(canonical_json), max_bytes)
    best_json = ""
    best_obj: dict[str, Any] = {"_truncated": True, "_original_bytes": original_bytes}

    while low <= high:
        mid = (low + high) // 2
        candidate_obj: dict[str, Any] = {
            "_truncated": True,
            "_original_bytes": original_bytes,
            "preview": canonical_json[:mid],
        }
        candidate_json = json.dumps(
            candidate_obj,
            separators=(",", ":"),
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        if len(candidate_json.encode("utf-8")) <= max_bytes:
            best_json = candidate_json
            best_obj = candidate_obj
            low = mid + 1
        else:
            high = mid - 1

    if not best_json:
        minimal_obj: dict[str, Any] = {"_truncated": True, "_original_bytes": original_bytes}
        minimal_json = json.dumps(
            minimal_obj,
            separators=(",", ":"),
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        return minimal_json, minimal_obj

    return best_json, best_obj


def _dumps_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


class SourceRow(BaseModel):
    """Persisted representation of a row in the ``sources`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    seed_url: str = Field(..., min_length=1)
    active_spec_version: int | None = Field(default=None, ge=1)
    graduation_state: GraduationState = "exploring"
    health_state: HealthState = "healthy"
    baseline_established: bool = False
    consecutive_suspect_runs: int = Field(default=0, ge=0)
    schema_locked: bool = False
    probation_verified_runs: int = Field(default=0, ge=0)
    probation_required_runs: int = Field(default=2, ge=1)
    last_healthy_bundle_id: str | None = None
    last_run_at: UtcDatetime | None = None
    last_healthy_at: UtcDatetime | None = None
    radar_id: str | None = None
    schedule_enabled: bool = False
    schedule_interval_s: int = Field(default=1800, ge=60, le=86400)
    next_run_at: UtcDatetime | None = None
    consecutive_fetch_errors: int = Field(default=0, ge=0)
    notify_on_gone: bool = False
    repair_attempts_for_incident: int = Field(default=0, ge=0)
    empty_since: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @field_validator("source_id", "name")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("seed_url")
    @classmethod
    def _validate_seed_url(cls, value: str) -> str:
        if not is_valid_http_url(value):
            raise ValueError(f"seed_url {value!r} must be an absolute http:// or https:// URL")
        return value

    @field_validator("last_healthy_bundle_id", "radar_id")
    @classmethod
    def _validate_optional_non_blank_ids(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator(
        "active_spec_version",
        "consecutive_suspect_runs",
        "probation_verified_runs",
        "probation_required_runs",
        "schedule_interval_s",
        "consecutive_fetch_errors",
        "repair_attempts_for_incident",
        mode="before",
    )
    @classmethod
    def _validate_int_fields(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_timestamps(self) -> SourceRow:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be greater than or equal to created_at")
        return self

    @property
    def is_stale(self) -> bool:
        """Derived staleness flag: True whenever health_state is not 'healthy'."""
        return self.health_state != "healthy"


class SourceSpecRow(BaseModel):
    """Persisted representation of a versioned row in the ``source_specs`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    version: int = Field(..., ge=1)
    spec: SourceSpec
    created_at: UtcDatetime

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")

    @field_validator("version", mode="before")
    @classmethod
    def _validate_version(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_spec_version_matches(self) -> SourceSpecRow:
        if self.spec.version != self.version:
            raise ValueError(
                f"SourceSpecRow.version ({self.version}) must match spec.version "
                f"({self.spec.version})"
            )
        return self


class SnapshotRow(BaseModel):
    """Persisted representation of a row in the ``snapshots`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    fetched_at: UtcDatetime
    bundle: SnapshotBundle
    pinned: bool = False

    @field_validator("bundle_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @model_validator(mode="after")
    def _validate_bundle_consistency(self) -> SnapshotRow:
        if self.bundle.bundle_id != self.bundle_id:
            raise ValueError("SnapshotRow.bundle_id must match bundle.bundle_id")
        if self.bundle.source_id != self.source_id:
            raise ValueError("SnapshotRow.source_id must match bundle.source_id")
        if self.bundle.fetched_at != self.fetched_at:
            raise ValueError("SnapshotRow.fetched_at must match bundle.fetched_at")
        return self


class RunRow(BaseModel):
    """Persisted lifecycle row in the ``runs`` table (supports in-flight ``status='running'``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    spec_version: int = Field(..., ge=1)
    status: RunRowStatus
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    duration_ms: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    records_extracted: int = Field(default=0, ge=0)
    changes_detected: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    health_metrics: HealthMetrics | None = None
    error_message: str | None = None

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
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_lifecycle_consistency(self) -> RunRow:
        if self.status == "running" and (
            self.finished_at is not None or self.duration_ms is not None
        ):
            raise ValueError("RunRow with status='running' cannot set finished_at or duration_ms")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must be greater than or equal to started_at")
        return self

    @classmethod
    def from_run_result(cls, result: RunResult) -> RunRow:
        """Build a terminal ``RunRow`` from a completed ``RunResult``."""
        return cls(
            run_id=result.run_id,
            source_id=result.source_id,
            spec_version=result.spec_version,
            status=result.status,
            started_at=result.started_at,
            finished_at=result.finished_at,
            duration_ms=result.duration_ms,
            records_extracted=result.records_extracted,
            changes_detected=result.changes_detected,
            llm_calls=result.llm_calls,
            total_tokens=result.total_tokens,
            health_metrics=result.health_metrics,
            error_message=result.error_message,
        )

    def to_run_result(self) -> RunResult:
        """Convert a completed ``RunRow`` into a ``RunResult``."""
        if self.status == "running":
            raise ValueError("Cannot convert an in-flight 'running' RunRow to RunResult")
        if self.finished_at is None or self.duration_ms is None:
            raise ValueError("Completed RunRow requires finished_at and duration_ms for RunResult")
        return RunResult(
            run_id=self.run_id,
            source_id=self.source_id,
            spec_version=self.spec_version,
            status=self.status,
            started_at=self.started_at,
            finished_at=self.finished_at,
            duration_ms=self.duration_ms,
            records_extracted=self.records_extracted,
            changes_detected=self.changes_detected,
            llm_calls=self.llm_calls,
            total_tokens=self.total_tokens,
            health_metrics=self.health_metrics,
            error_message=self.error_message,
        )


class LatestRunEventSummary(BaseModel):
    """Server-computed counts of non-quarantined record changes from the latest run (m2 / C1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    new_count: int = Field(default=0, ge=0)
    changed_count: int = Field(default=0, ge=0)
    gone_count: int = Field(default=0, ge=0)
    created_at: UtcDatetime

    @field_validator("new_count", "changed_count", "gone_count", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class ExploreSessionRow(BaseModel):
    """Persisted representation of a row in the ``explore_sessions`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    state: ExploreSessionState = "running"
    goal: str | None = None
    feedback_note: str | None = None
    seed_url: str = Field(..., min_length=1)
    confirm_schema_reset: bool = False
    snapshot_bundle_id: str | None = None
    target_schema: RecordSchema | None = None
    target_record_key: list[str] | None = None
    candidate_spec: SourceSpec | None = None
    secret_header_refs: dict[str, str] = Field(default_factory=dict)
    preview_records: list[dict[str, Any]] | None = None
    preview_record_count: int = Field(default=0, ge=0)
    turns_used: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    duration_ms: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    explorer_model: str | None = None
    failure_reason: str | None = None
    trace: list[dict[str, Any]] = Field(default_factory=list)
    created_at: UtcDatetime
    updated_at: UtcDatetime
    finished_at: UtcDatetime | None = None

    @field_validator("session_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("seed_url")
    @classmethod
    def _validate_seed_url(cls, value: str) -> str:
        if not is_valid_http_url(value):
            raise ValueError(f"seed_url {value!r} must be an absolute http:// or https:// URL")
        return value

    @field_validator("snapshot_bundle_id", "explorer_model", "failure_reason")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator("target_record_key")
    @classmethod
    def _validate_target_record_key(cls, fields: list[str] | None) -> list[str] | None:
        if fields is None:
            return None
        if not fields:
            raise ValueError("target_record_key must not be empty when provided")
        seen: set[str] = set()
        for field_name in fields:
            _require_non_blank(field_name, "target_record_key item")
            if field_name in seen:
                raise ValueError(f"Duplicate field name {field_name!r} in target_record_key")
            seen.add(field_name)
        return fields

    @field_validator(
        "preview_record_count",
        "turns_used",
        "total_tokens",
        "duration_ms",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_lifecycle_consistency(self) -> ExploreSessionRow:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be greater than or equal to created_at")
        if self.finished_at is not None and self.finished_at < self.created_at:
            raise ValueError("finished_at must be greater than or equal to created_at")
        if self.state == "running" and self.finished_at is not None:
            raise ValueError("ExploreSessionRow with state='running' cannot set finished_at")
        return self


class ProbationVerificationRow(BaseModel):
    """Persisted representation of a row in the ``probation_verifications`` table."""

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
    diff_table: list[dict[str, Any]] | None = None
    detail: str | None = None
    created_at: UtcDatetime

    @field_validator("verification_id", "source_id", "record_set_fingerprint")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("run_id", "bundle_id", "canary_model", "detail")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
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


class RadarRow(BaseModel):
    """Persisted representation of a row in the ``radars`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    radar_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1, max_length=_MAX_RADAR_NAME_LENGTH)
    description: str = Field(default="", max_length=_MAX_RADAR_DESCRIPTION_LENGTH)
    status: RadarStatus = "active"
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @field_validator("radar_id", "name")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @model_validator(mode="after")
    def _validate_timestamps(self) -> RadarRow:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be greater than or equal to created_at")
        return self


class RadarStats(BaseModel):
    """Server-computed per-Radar member count, unread alerts, and latest finalized brief."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    member_count: int = Field(default=0, ge=0)
    unread_alert_count: int = Field(default=0, ge=0)
    latest_brief_at: UtcDatetime | None = None
    latest_brief_headline: str | None = None

    @field_validator("member_count", "unread_alert_count", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class RadarBriefRow(BaseModel):
    """Persisted representation of a row in the ``radar_briefs`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    brief_id: str = Field(..., min_length=1)
    radar_id: str | None = None
    source_id: str | None = None
    run_id: str | None = None
    headline: str = ""
    summary: str = ""
    items: list[dict[str, Any]] = Field(default_factory=list)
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

    @model_validator(mode="after")
    def _validate_scope(self) -> RadarBriefRow:
        if self.radar_id is None and self.source_id is None:
            raise ValueError("RadarBriefRow requires at least one of radar_id or source_id")
        return self


class AlertRow(BaseModel):
    """Persisted representation of a row in the ``alerts`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    alert_id: str = Field(..., min_length=1)
    brief_id: str | None = None
    radar_id: str | None = None
    source_id: str | None = None
    run_id: str | None = None
    severity: AlertSeverity
    title: str = Field(..., min_length=1)
    body: str = Field(..., min_length=1)
    links: list[dict[str, Any]] = Field(default_factory=list)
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

    @model_validator(mode="after")
    def _validate_scope(self) -> AlertRow:
        if self.radar_id is None and self.source_id is None:
            raise ValueError("AlertRow requires at least one of radar_id or source_id")
        return self


class FeedbackRow(BaseModel):
    """Persisted representation of a row in the ``feedback`` table."""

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
        return _validate_single_line_optional_note(value, max_length=_MAX_FEEDBACK_NOTE_LENGTH)

    @model_validator(mode="after")
    def _validate_timestamps(self) -> FeedbackRow:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be greater than or equal to created_at")
        return self


@dataclass(frozen=True, slots=True)
class RecordPage:
    """Cursor-paginated slice of ``Record`` rows for a source."""

    items: list[Record]
    total_count: int
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ChangeEventPage:
    """Cursor-paginated slice of ``ChangeEvent`` rows for a source."""

    items: list[ChangeEvent]
    total_count: int
    next_cursor: str | None


def _row_to_source(row: sqlite3.Row) -> SourceRow:
    active_ver_raw = row["active_spec_version"]
    last_run_raw = row["last_run_at"]
    last_healthy_raw = row["last_healthy_at"]
    last_bundle_raw = row["last_healthy_bundle_id"]
    radar_id_raw = row["radar_id"]
    next_run_raw = row["next_run_at"]
    empty_since_raw = row["empty_since"]
    return SourceRow(
        source_id=str(row["source_id"]),
        name=str(row["name"]),
        seed_url=str(row["seed_url"]),
        active_spec_version=int(active_ver_raw) if active_ver_raw is not None else None,
        graduation_state=cast(GraduationState, str(row["graduation_state"])),
        health_state=cast(HealthState, str(row["health_state"])),
        baseline_established=bool(row["baseline_established"]),
        consecutive_suspect_runs=int(row["consecutive_suspect_runs"]),
        schema_locked=bool(row["schema_locked"]),
        probation_verified_runs=int(row["probation_verified_runs"]),
        probation_required_runs=int(row["probation_required_runs"]),
        last_healthy_bundle_id=str(last_bundle_raw) if last_bundle_raw is not None else None,
        last_run_at=parse_sqlite_utc(str(last_run_raw)) if last_run_raw is not None else None,
        last_healthy_at=(
            parse_sqlite_utc(str(last_healthy_raw)) if last_healthy_raw is not None else None
        ),
        radar_id=str(radar_id_raw) if radar_id_raw is not None else None,
        schedule_enabled=bool(row["schedule_enabled"]),
        schedule_interval_s=int(row["schedule_interval_s"]),
        next_run_at=parse_sqlite_utc(str(next_run_raw)) if next_run_raw is not None else None,
        consecutive_fetch_errors=int(row["consecutive_fetch_errors"]),
        notify_on_gone=bool(row["notify_on_gone"]),
        repair_attempts_for_incident=int(row["repair_attempts_for_incident"]),
        empty_since=parse_sqlite_utc(str(empty_since_raw)) if empty_since_raw is not None else None,
        created_at=parse_sqlite_utc(str(row["created_at"])),
        updated_at=parse_sqlite_utc(str(row["updated_at"])),
    )


def _row_to_source_spec_row(row: sqlite3.Row) -> SourceSpecRow:
    return SourceSpecRow(
        source_id=str(row["source_id"]),
        version=int(row["version"]),
        spec=SourceSpec.model_validate_json(str(row["spec_json"])),
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


def _row_to_snapshot(row: sqlite3.Row) -> SnapshotRow:
    return SnapshotRow(
        bundle_id=str(row["bundle_id"]),
        source_id=str(row["source_id"]),
        fetched_at=parse_sqlite_utc(str(row["fetched_at"])),
        bundle=SnapshotBundle.model_validate_json(str(row["bundle_json"])),
        pinned=bool(row["pinned"]),
    )


def _row_to_record(row: sqlite3.Row) -> Record:
    parsed_data = json.loads(str(row["data_json"]))
    if not isinstance(parsed_data, dict):
        raise ValueError("Persisted record data_json must decode to a JSON object")
    return Record(
        record_key=str(row["record_key"]),
        data=cast(dict[str, Any], parsed_data),
        status=cast(RecordStatus, str(row["status"])),
        first_seen=parse_sqlite_utc(str(row["first_seen"])),
        last_seen=parse_sqlite_utc(str(row["last_seen"])),
        position=_row_record_position(row),
    )


def _row_record_position(row: sqlite3.Row) -> int | None:
    if "position" not in row.keys():
        return None
    raw = row["position"]
    if raw is None or int(raw) == RECORD_POSITION_UNKNOWN:
        return None
    return int(raw)


def _row_to_change_event(row: sqlite3.Row) -> ChangeEvent:
    changed_fields_parsed = json.loads(str(row["changed_fields_json"]))
    before_raw = row["before_json"]
    after_raw = row["after_json"]
    record_key_raw = row["record_key"]
    return ChangeEvent(
        event_id=str(row["event_id"]),
        source_id=str(row["source_id"]),
        run_id=str(row["run_id"]),
        record_key=str(record_key_raw) if record_key_raw is not None else None,
        kind=cast(ChangeKind, str(row["kind"])),
        changed_fields=cast(list[str], changed_fields_parsed),
        before=cast(dict[str, Any], json.loads(str(before_raw)))
        if before_raw is not None
        else None,
        after=cast(dict[str, Any], json.loads(str(after_raw))) if after_raw is not None else None,
        quarantined=bool(row["quarantined"]),
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


def _row_to_run(row: sqlite3.Row) -> RunRow:
    finished_raw = row["finished_at"]
    duration_raw = row["duration_ms"]
    metrics_raw = row["health_metrics_json"]
    error_raw = row["error_message"]
    return RunRow(
        run_id=str(row["run_id"]),
        source_id=str(row["source_id"]),
        spec_version=int(row["spec_version"]),
        status=cast(RunRowStatus, str(row["status"])),
        started_at=parse_sqlite_utc(str(row["started_at"])),
        finished_at=parse_sqlite_utc(str(finished_raw)) if finished_raw is not None else None,
        duration_ms=float(duration_raw) if duration_raw is not None else None,
        records_extracted=int(row["records_extracted"]),
        changes_detected=int(row["changes_detected"]),
        llm_calls=int(row["llm_calls"]),
        total_tokens=int(row["total_tokens"]),
        health_metrics=(
            HealthMetrics.model_validate_json(str(metrics_raw)) if metrics_raw is not None else None
        ),
        error_message=str(error_raw) if error_raw is not None else None,
    )


def _row_to_explore_session(row: sqlite3.Row) -> ExploreSessionRow:
    goal_raw = row["goal"]
    feedback_raw = row["feedback_note"]
    bundle_raw = row["snapshot_bundle_id"]
    target_schema_raw = row["target_schema_json"]
    target_key_raw = row["target_record_key_json"]
    candidate_spec_raw = row["candidate_spec_json"]
    preview_raw = row["preview_records_json"]
    duration_raw = row["duration_ms"]
    model_raw = row["explorer_model"]
    failure_raw = row["failure_reason"]
    finished_raw = row["finished_at"]
    trace_parsed = json.loads(str(row["trace_json"]))
    return ExploreSessionRow(
        session_id=str(row["session_id"]),
        source_id=str(row["source_id"]),
        state=cast(ExploreSessionState, str(row["state"])),
        goal=str(goal_raw) if goal_raw is not None else None,
        feedback_note=str(feedback_raw) if feedback_raw is not None else None,
        seed_url=str(row["seed_url"]),
        confirm_schema_reset=bool(row["confirm_schema_reset"]),
        snapshot_bundle_id=str(bundle_raw) if bundle_raw is not None else None,
        target_schema=(
            RecordSchema.model_validate_json(str(target_schema_raw))
            if target_schema_raw is not None
            else None
        ),
        target_record_key=(
            cast(list[str], json.loads(str(target_key_raw))) if target_key_raw is not None else None
        ),
        candidate_spec=(
            SourceSpec.model_validate_json(str(candidate_spec_raw))
            if candidate_spec_raw is not None
            else None
        ),
        preview_records=(
            cast(list[dict[str, Any]], json.loads(str(preview_raw)))
            if preview_raw is not None
            else None
        ),
        secret_header_refs=(
            cast(dict[str, str], json.loads(str(row["secret_header_refs_json"])))
            if row["secret_header_refs_json"] is not None
            else {}
        ),
        preview_record_count=int(row["preview_record_count"]),
        turns_used=int(row["turns_used"]),
        total_tokens=int(row["total_tokens"]),
        duration_ms=float(duration_raw) if duration_raw is not None else None,
        explorer_model=str(model_raw) if model_raw is not None else None,
        failure_reason=str(failure_raw) if failure_raw is not None else None,
        trace=cast(list[dict[str, Any]], trace_parsed),
        created_at=parse_sqlite_utc(str(row["created_at"])),
        updated_at=parse_sqlite_utc(str(row["updated_at"])),
        finished_at=parse_sqlite_utc(str(finished_raw)) if finished_raw is not None else None,
    )


def _row_to_probation_verification(row: sqlite3.Row) -> ProbationVerificationRow:
    run_id_raw = row["run_id"]
    bundle_id_raw = row["bundle_id"]
    overlap_raw = row["overlap_score"]
    canary_model_raw = row["canary_model"]
    used_distinct_raw = row["used_distinct_model"]
    diff_table_raw = row["diff_table_json"]
    detail_raw = row["detail"]
    return ProbationVerificationRow(
        verification_id=str(row["verification_id"]),
        source_id=str(row["source_id"]),
        spec_version=int(row["spec_version"]),
        run_id=str(run_id_raw) if run_id_raw is not None else None,
        bundle_id=str(bundle_id_raw) if bundle_id_raw is not None else None,
        record_set_fingerprint=str(row["record_set_fingerprint"]),
        outcome=cast(ProbationOutcome, str(row["outcome"])),
        overlap_score=float(overlap_raw) if overlap_raw is not None else None,
        grounded_canary_count=int(row["grounded_canary_count"]),
        canary_model=str(canary_model_raw) if canary_model_raw is not None else None,
        used_distinct_model=bool(used_distinct_raw) if used_distinct_raw is not None else None,
        llm_calls=int(row["llm_calls"]),
        total_tokens=int(row["total_tokens"]),
        diff_table=(
            cast(list[dict[str, Any]], json.loads(str(diff_table_raw)))
            if diff_table_raw is not None
            else None
        ),
        detail=str(detail_raw) if detail_raw is not None else None,
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


def _row_to_radar(row: sqlite3.Row) -> RadarRow:
    return RadarRow(
        radar_id=str(row["radar_id"]),
        name=str(row["name"]),
        description=str(row["description"]),
        status=cast(RadarStatus, str(row["status"])),
        created_at=parse_sqlite_utc(str(row["created_at"])),
        updated_at=parse_sqlite_utc(str(row["updated_at"])),
    )


def _row_to_radar_brief(row: sqlite3.Row) -> RadarBriefRow:
    radar_id_raw = row["radar_id"]
    source_id_raw = row["source_id"]
    run_id_raw = row["run_id"]
    analyst_model_raw = row["analyst_model"]
    items_parsed = json.loads(str(row["items_json"]))
    source_ids_parsed = json.loads(str(row["source_ids_json"]))
    event_ids_parsed = json.loads(str(row["change_event_ids_json"]))
    return RadarBriefRow(
        brief_id=str(row["brief_id"]),
        radar_id=str(radar_id_raw) if radar_id_raw is not None else None,
        source_id=str(source_id_raw) if source_id_raw is not None else None,
        run_id=str(run_id_raw) if run_id_raw is not None else None,
        headline=str(row["headline"]),
        summary=str(row["summary"]),
        items=cast(list[dict[str, Any]], items_parsed),
        source_ids=cast(list[str], source_ids_parsed),
        change_event_ids=cast(list[str], event_ids_parsed),
        analyst_model=str(analyst_model_raw) if analyst_model_raw is not None else None,
        llm_calls=int(row["llm_calls"]),
        total_tokens=int(row["total_tokens"]),
        status=cast(BriefStatus, str(row["status"])),
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


def _row_to_alert(row: sqlite3.Row) -> AlertRow:
    brief_id_raw = row["brief_id"]
    radar_id_raw = row["radar_id"]
    source_id_raw = row["source_id"]
    run_id_raw = row["run_id"]
    probation_badge_raw = row["probation_badge"]
    read_at_raw = row["read_at"]
    links_parsed = json.loads(str(row["links_json"]))
    return AlertRow(
        alert_id=str(row["alert_id"]),
        brief_id=str(brief_id_raw) if brief_id_raw is not None else None,
        radar_id=str(radar_id_raw) if radar_id_raw is not None else None,
        source_id=str(source_id_raw) if source_id_raw is not None else None,
        run_id=str(run_id_raw) if run_id_raw is not None else None,
        severity=cast(AlertSeverity, str(row["severity"])),
        title=str(row["title"]),
        body=str(row["body"]),
        links=cast(list[dict[str, Any]], links_parsed),
        probation_badge=str(probation_badge_raw) if probation_badge_raw is not None else None,
        read_at=parse_sqlite_utc(str(read_at_raw)) if read_at_raw is not None else None,
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


def _row_to_feedback(row: sqlite3.Row) -> FeedbackRow:
    event_id_raw = row["event_id"]
    brief_id_raw = row["brief_id"]
    note_raw = row["note"]
    return FeedbackRow(
        feedback_id=str(row["feedback_id"]),
        source_id=str(row["source_id"]),
        record_key=str(row["record_key"]),
        event_id=str(event_id_raw) if event_id_raw is not None else None,
        brief_id=str(brief_id_raw) if brief_id_raw is not None else None,
        vote=cast(FeedbackVote, str(row["vote"])),
        note=str(note_raw) if note_raw is not None else None,
        created_at=parse_sqlite_utc(str(row["created_at"])),
        updated_at=parse_sqlite_utc(str(row["updated_at"])),
    )


class SourceRepository:
    """Transactional CRUD repository for the ``sources`` table."""

    @staticmethod
    def insert(conn: sqlite3.Connection, source: SourceRow) -> SourceRow:
        """Insert a new source row; raises ``IntegrityError`` on duplicate ``source_id``."""
        conn.execute(
            """
            INSERT INTO sources (
                source_id,
                name,
                seed_url,
                active_spec_version,
                graduation_state,
                health_state,
                baseline_established,
                consecutive_suspect_runs,
                schema_locked,
                probation_verified_runs,
                probation_required_runs,
                last_healthy_bundle_id,
                last_run_at,
                last_healthy_at,
                radar_id,
                schedule_enabled,
                schedule_interval_s,
                next_run_at,
                consecutive_fetch_errors,
                notify_on_gone,
                repair_attempts_for_incident,
                empty_since,
                created_at,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source.source_id,
                source.name,
                source.seed_url,
                source.active_spec_version,
                source.graduation_state,
                source.health_state,
                int(source.baseline_established),
                source.consecutive_suspect_runs,
                int(source.schema_locked),
                source.probation_verified_runs,
                source.probation_required_runs,
                source.last_healthy_bundle_id,
                format_sqlite_utc(source.last_run_at) if source.last_run_at is not None else None,
                (
                    format_sqlite_utc(source.last_healthy_at)
                    if source.last_healthy_at is not None
                    else None
                ),
                source.radar_id,
                int(source.schedule_enabled),
                source.schedule_interval_s,
                format_sqlite_utc(source.next_run_at) if source.next_run_at is not None else None,
                source.consecutive_fetch_errors,
                int(source.notify_on_gone),
                source.repair_attempts_for_incident,
                format_sqlite_utc(source.empty_since) if source.empty_since is not None else None,
                format_sqlite_utc(source.created_at),
                format_sqlite_utc(source.updated_at),
            ),
        )
        return source

    @staticmethod
    def get(conn: sqlite3.Connection, source_id: str) -> SourceRow | None:
        """Return a source row by ``source_id``, or ``None`` if not found."""
        row = conn.execute(
            f"""
            SELECT {_SOURCE_SELECT_COLUMNS}
            FROM sources
            WHERE source_id = ?
            """,
            (source_id,),
        ).fetchone()
        return _row_to_source(row) if row is not None else None

    @staticmethod
    def list_all(conn: sqlite3.Connection) -> list[SourceRow]:
        """Return all persisted sources ordered by ``created_at ASC, source_id ASC``."""
        rows = conn.execute(
            f"""
            SELECT {_SOURCE_SELECT_COLUMNS}
            FROM sources
            ORDER BY created_at ASC, source_id ASC
            """
        ).fetchall()
        return [_row_to_source(row) for row in rows]

    @staticmethod
    def list_by_radar(conn: sqlite3.Connection, radar_id: str) -> list[SourceRow]:
        """Return sources attached to ``radar_id`` ordered by ``created_at ASC, source_id ASC``."""
        rows = conn.execute(
            f"""
            SELECT {_SOURCE_SELECT_COLUMNS}
            FROM sources
            WHERE radar_id = ?
            ORDER BY created_at ASC, source_id ASC
            """,
            (radar_id,),
        ).fetchall()
        return [_row_to_source(row) for row in rows]

    @staticmethod
    def list_due_for_schedule(
        conn: sqlite3.Connection,
        *,
        now: datetime,
        limit: int = 20,
    ) -> list[SourceRow]:
        """Return scheduled sources due at or before ``now`` in deterministic order.

        Excludes ``schedule_enabled = 0``, ``exploring``, ``confirmed_drift``, and ``repairing``
        sources. ``needs_attention`` stays eligible: a site often fixes itself.
        future ``next_run_at``, and sources attached to a paused Radar.
        """
        _validate_positive_limit(limit)
        now_iso = format_sqlite_utc(now)
        rows = conn.execute(
            f"""
            SELECT {_SOURCE_SELECT_COLUMNS}
            FROM sources
            WHERE schedule_enabled = 1
              AND graduation_state IN ('probation', 'scripted')
              AND health_state NOT IN ('confirmed_drift', 'repairing')
              AND (next_run_at IS NULL OR next_run_at <= ?)
              AND (
                  radar_id IS NULL
                  OR EXISTS (
                      SELECT 1
                      FROM radars r
                      WHERE r.radar_id = sources.radar_id
                        AND r.status = 'active'
                  )
              )
            ORDER BY COALESCE(next_run_at, '') ASC, source_id ASC
            LIMIT ?
            """,
            (now_iso, limit),
        ).fetchall()
        return [_row_to_source(row) for row in rows]

    @staticmethod
    def claim_scheduled_run(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        next_run_at: datetime,
        updated_at: datetime,
    ) -> bool:
        """Advance ``next_run_at`` and ``updated_at`` atomically if source is still schedulable."""
        next_run_iso = format_sqlite_utc(next_run_at)
        updated_iso = format_sqlite_utc(updated_at)
        cursor = conn.execute(
            """
            UPDATE sources
            SET next_run_at = ?,
                updated_at = CASE WHEN created_at > ? THEN created_at ELSE ? END
            WHERE source_id = ?
              AND schedule_enabled = 1
              AND graduation_state IN ('probation', 'scripted')
              AND health_state NOT IN ('confirmed_drift', 'repairing')
              AND (
                  radar_id IS NULL
                  OR EXISTS (
                      SELECT 1
                      FROM radars r
                      WHERE r.radar_id = sources.radar_id
                        AND r.status = 'active'
                  )
              )
            """,
            (next_run_iso, updated_iso, updated_iso, source_id),
        )
        return cursor.rowcount > 0

    @staticmethod
    def update_schedule(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        schedule_enabled: bool | None = None,
        schedule_interval_s: int | None = None,
        notify_on_gone: bool | None = None,
        radar_id: str | None | _UnsetType = _UNSET,
        next_run_at: datetime | None | _UnsetType = _UNSET,
        now: datetime | None = None,
    ) -> SourceRow | None:
        """Update schedule, ``notify_on_gone``, and/or ``radar_id`` on ``source_id``.

        When ``next_run_at`` is omitted and ``schedule_enabled`` flips ``False -> True``
        (``n1``) OR ``schedule_interval_s`` changes while already enabled, computes
        ``next_run_at = now + timedelta(seconds=effective_interval_s)``.
        When ``schedule_enabled`` flips ``True -> False`` (or is explicitly set ``False``)
        and ``next_run_at`` is omitted, clears ``next_run_at = None``.
        """
        if schedule_enabled is not None and not isinstance(schedule_enabled, bool):
            raise ValueError(f"schedule_enabled must be a bool, got {schedule_enabled!r}")
        if notify_on_gone is not None and not isinstance(notify_on_gone, bool):
            raise ValueError(f"notify_on_gone must be a bool, got {notify_on_gone!r}")
        if schedule_interval_s is not None:
            _reject_bool_and_non_finite(schedule_interval_s)
            if not isinstance(schedule_interval_s, int) or not (60 <= schedule_interval_s <= 86400):
                raise ValueError(
                    "schedule_interval_s must be an integer between 60 and 86400, "
                    f"got {schedule_interval_s!r}"
                )
        if radar_id is not _UNSET and radar_id is not None:
            _require_non_blank(radar_id, "radar_id")
        if next_run_at is not _UNSET and next_run_at is not None:
            validate_utc_datetime(next_run_at)
        effective_now = validate_utc_datetime(now) if now is not None else datetime.now(UTC)

        existing = SourceRepository.get(conn, source_id)
        if existing is None:
            return None

        effective_schedule_enabled = (
            existing.schedule_enabled if schedule_enabled is None else schedule_enabled
        )
        effective_interval_s = (
            existing.schedule_interval_s if schedule_interval_s is None else schedule_interval_s
        )
        effective_notify_on_gone = (
            existing.notify_on_gone if notify_on_gone is None else notify_on_gone
        )
        effective_radar_id = existing.radar_id if radar_id is _UNSET else radar_id

        if next_run_at is not _UNSET:
            effective_next_run_at = (
                validate_utc_datetime(next_run_at) if next_run_at is not None else None
            )
        elif effective_schedule_enabled and (
            not existing.schedule_enabled or effective_interval_s != existing.schedule_interval_s
        ):
            effective_next_run_at = effective_now + timedelta(seconds=effective_interval_s)
        elif not effective_schedule_enabled and (
            existing.schedule_enabled or schedule_enabled is False
        ):
            effective_next_run_at = None
        else:
            effective_next_run_at = existing.next_run_at

        updated = existing.model_copy(
            update={
                "radar_id": effective_radar_id,
                "schedule_enabled": effective_schedule_enabled,
                "schedule_interval_s": effective_interval_s,
                "next_run_at": effective_next_run_at,
                "notify_on_gone": effective_notify_on_gone,
                "updated_at": max(effective_now, existing.created_at),
            }
        )
        return SourceRepository.update(conn, updated)

    @staticmethod
    def set_radar_members(
        conn: sqlite3.Connection,
        radar_id: str,
        source_ids: Sequence[str],
        *,
        now: datetime | None = None,
    ) -> None:
        """Replace ``radar_id`` membership with ``source_ids`` atomically.

        Validates that ``radar_id`` and every requested ``source_id`` exist before mutating
        any row, raising ``LookupError`` if ``radar_id`` is missing and ``KeyError`` if any
        ``source_id`` does not exist.
        """
        _require_non_blank(radar_id, "radar_id")
        effective_now = validate_utc_datetime(now) if now is not None else datetime.now(UTC)
        updated_iso = format_sqlite_utc(effective_now)

        radar_exists = conn.execute(
            "SELECT 1 FROM radars WHERE radar_id = ?",
            (radar_id,),
        ).fetchone()
        if radar_exists is None:
            raise LookupError(f"Radar not found: {radar_id}")

        normalized_ids: list[str] = []
        seen: set[str] = set()
        for sid in source_ids:
            _require_non_blank(sid, "source_id")
            if sid not in seen:
                seen.add(sid)
                normalized_ids.append(sid)

        if normalized_ids:
            existing_ids: set[str] = set()
            for start in range(0, len(normalized_ids), _DELETE_CHUNK_SIZE):
                chunk = normalized_ids[start : start + _DELETE_CHUNK_SIZE]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT source_id FROM sources WHERE source_id IN ({placeholders})",
                    chunk,
                ).fetchall()
                existing_ids.update(str(row["source_id"]) for row in rows)
            missing = [sid for sid in normalized_ids if sid not in existing_ids]
            if missing:
                raise KeyError(f"Unknown source_id(s): {', '.join(missing)}")

        current_members = {
            str(row["source_id"])
            for row in conn.execute(
                "SELECT source_id FROM sources WHERE radar_id = ?",
                (radar_id,),
            ).fetchall()
        }
        desired_set = set(normalized_ids)
        to_detach = sorted(current_members - desired_set)
        to_attach = [sid for sid in normalized_ids if sid not in current_members]

        for start in range(0, len(to_detach), _DELETE_CHUNK_SIZE):
            chunk = to_detach[start : start + _DELETE_CHUNK_SIZE]
            placeholders = ",".join("?" for _ in chunk)
            conn.execute(
                f"""
                UPDATE sources
                SET radar_id = NULL,
                    updated_at = CASE WHEN created_at > ? THEN created_at ELSE ? END
                WHERE source_id IN ({placeholders})
                """,
                [updated_iso, updated_iso, *chunk],
            )

        for start in range(0, len(to_attach), _DELETE_CHUNK_SIZE):
            chunk = to_attach[start : start + _DELETE_CHUNK_SIZE]
            placeholders = ",".join("?" for _ in chunk)
            conn.execute(
                f"""
                UPDATE sources
                SET radar_id = ?,
                    updated_at = CASE WHEN created_at > ? THEN created_at ELSE ? END
                WHERE source_id IN ({placeholders})
                """,
                [radar_id, updated_iso, updated_iso, *chunk],
            )

    @staticmethod
    def update_run_schedule_outcome(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        consecutive_fetch_errors: int,
        next_run_at: datetime | None,
        updated_at: datetime,
    ) -> None:
        """Persist post-run ``consecutive_fetch_errors`` and recomputed ``next_run_at``."""
        _reject_bool_and_non_finite(consecutive_fetch_errors)
        if not isinstance(consecutive_fetch_errors, int) or consecutive_fetch_errors < 0:
            raise ValueError(
                "consecutive_fetch_errors must be a non-negative integer, "
                f"got {consecutive_fetch_errors!r}"
            )
        next_run_iso = format_sqlite_utc(next_run_at) if next_run_at is not None else None
        updated_iso = format_sqlite_utc(updated_at)
        cursor = conn.execute(
            """
            UPDATE sources
            SET consecutive_fetch_errors = ?,
                next_run_at = ?,
                updated_at = CASE WHEN created_at > ? THEN created_at ELSE ? END
            WHERE source_id = ?
            """,
            (consecutive_fetch_errors, next_run_iso, updated_iso, updated_iso, source_id),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"Source not found: {source_id}")

    @staticmethod
    def update(conn: sqlite3.Connection, source: SourceRow) -> SourceRow:
        """Update an existing source row; raises ``LookupError`` if ``source_id`` is missing."""
        validated = SourceRow.model_validate(source.model_dump())
        cursor = conn.execute(
            """
            UPDATE sources
            SET name = ?,
                seed_url = ?,
                active_spec_version = ?,
                graduation_state = ?,
                health_state = ?,
                baseline_established = ?,
                consecutive_suspect_runs = ?,
                schema_locked = ?,
                probation_verified_runs = ?,
                probation_required_runs = ?,
                last_healthy_bundle_id = ?,
                last_run_at = ?,
                last_healthy_at = ?,
                radar_id = ?,
                schedule_enabled = ?,
                schedule_interval_s = ?,
                next_run_at = ?,
                consecutive_fetch_errors = ?,
                notify_on_gone = ?,
                repair_attempts_for_incident = ?,
                empty_since = ?,
                updated_at = ?
            WHERE source_id = ?
            """,
            (
                validated.name,
                validated.seed_url,
                validated.active_spec_version,
                validated.graduation_state,
                validated.health_state,
                int(validated.baseline_established),
                validated.consecutive_suspect_runs,
                int(validated.schema_locked),
                validated.probation_verified_runs,
                validated.probation_required_runs,
                validated.last_healthy_bundle_id,
                (
                    format_sqlite_utc(validated.last_run_at)
                    if validated.last_run_at is not None
                    else None
                ),
                (
                    format_sqlite_utc(validated.last_healthy_at)
                    if validated.last_healthy_at is not None
                    else None
                ),
                validated.radar_id,
                int(validated.schedule_enabled),
                validated.schedule_interval_s,
                (
                    format_sqlite_utc(validated.next_run_at)
                    if validated.next_run_at is not None
                    else None
                ),
                validated.consecutive_fetch_errors,
                int(validated.notify_on_gone),
                validated.repair_attempts_for_incident,
                (
                    format_sqlite_utc(validated.empty_since)
                    if validated.empty_since is not None
                    else None
                ),
                format_sqlite_utc(validated.updated_at),
                validated.source_id,
            ),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"Source not found: {validated.source_id}")
        return validated

    @staticmethod
    def reset_stuck_repair_states(
        conn: sqlite3.Connection,
        *,
        updated_at: datetime,
    ) -> list[str]:
        """Reset stuck ``confirmed_drift``/``repairing`` sources to ``needs_attention`` (m1)."""
        updated_iso = format_sqlite_utc(updated_at)
        rows = conn.execute(
            """
            SELECT source_id
            FROM sources
            WHERE health_state IN ('confirmed_drift', 'repairing')
            ORDER BY source_id ASC
            """
        ).fetchall()
        source_ids = [str(row["source_id"]) for row in rows]
        if not source_ids:
            return []
        conn.execute(
            """
            UPDATE sources
            SET health_state = 'needs_attention',
                updated_at = CASE WHEN created_at > ? THEN created_at ELSE ? END
            WHERE health_state IN ('confirmed_drift', 'repairing')
            """,
            (updated_iso, updated_iso),
        )
        return source_ids

    @staticmethod
    def delete(conn: sqlite3.Connection, source_id: str) -> bool:
        """Delete a source by ``source_id`` (cascades to child tables); return True if deleted."""
        cursor = conn.execute("DELETE FROM sources WHERE source_id = ?", (source_id,))
        return cursor.rowcount > 0

    @staticmethod
    def get_active_record_count(conn: sqlite3.Connection, source_id: str) -> int:
        """Return the number of ``status='active'`` records for ``source_id``."""
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM records WHERE source_id = ? AND status = 'active'",
            (source_id,),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def get_active_record_counts(conn: sqlite3.Connection) -> dict[str, int]:
        """Return a mapping of ``source_id -> active record count`` for all sources with rows."""
        rows = conn.execute(
            """
            SELECT source_id, COUNT(*) AS cnt
            FROM records
            WHERE status = 'active'
            GROUP BY source_id
            """
        ).fetchall()
        return {str(row["source_id"]): int(row["cnt"]) for row in rows}


class SourceSpecRepository:
    """Transactional CRUD repository for the ``source_specs`` table."""

    @staticmethod
    def insert(
        conn: sqlite3.Connection,
        source_id: str,
        spec: SourceSpec,
        *,
        created_at: datetime,
    ) -> SourceSpecRow:
        """Insert a versioned ``SourceSpec``; raises ``IntegrityError`` on duplicate version."""
        spec_row = SourceSpecRow(
            source_id=source_id,
            version=spec.version,
            spec=spec,
            created_at=created_at,
        )
        conn.execute(
            """
            INSERT INTO source_specs (source_id, version, spec_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                spec_row.source_id,
                spec_row.version,
                spec_row.spec.model_dump_json(),
                format_sqlite_utc(spec_row.created_at),
            ),
        )
        return spec_row

    @staticmethod
    def get(conn: sqlite3.Connection, source_id: str, version: int) -> SourceSpec | None:
        """Return the ``SourceSpec`` for ``(source_id, version)``, or ``None`` if absent."""
        row = conn.execute(
            "SELECT spec_json FROM source_specs WHERE source_id = ? AND version = ?",
            (source_id, version),
        ).fetchone()
        if row is None:
            return None
        return SourceSpec.model_validate_json(str(row["spec_json"]))

    @staticmethod
    def get_row(conn: sqlite3.Connection, source_id: str, version: int) -> SourceSpecRow | None:
        """Return the ``SourceSpecRow`` for ``(source_id, version)``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT source_id, version, spec_json, created_at
            FROM source_specs
            WHERE source_id = ? AND version = ?
            """,
            (source_id, version),
        ).fetchone()
        return _row_to_source_spec_row(row) if row is not None else None

    @staticmethod
    def get_active(conn: sqlite3.Connection, source_id: str) -> SourceSpec | None:
        """Return the active ``SourceSpec`` for ``sources.active_spec_version``, or ``None``."""
        row = conn.execute(
            """
            SELECT ss.spec_json
            FROM source_specs ss
            JOIN sources s
              ON s.source_id = ss.source_id
             AND s.active_spec_version IS NOT NULL
             AND s.active_spec_version = ss.version
            WHERE s.source_id = ?
            """,
            (source_id,),
        ).fetchone()
        if row is None:
            return None
        return SourceSpec.model_validate_json(str(row["spec_json"]))

    @staticmethod
    def latest_version(conn: sqlite3.Connection, source_id: str) -> int | None:
        """Return the highest persisted spec version for ``source_id``, or ``None`` if absent."""
        row = conn.execute(
            "SELECT MAX(version) AS max_ver FROM source_specs WHERE source_id = ?",
            (source_id,),
        ).fetchone()
        if row is None or row["max_ver"] is None:
            return None
        return int(row["max_ver"])

    @staticmethod
    def list_for_source(conn: sqlite3.Connection, source_id: str) -> list[SourceSpecRow]:
        """Return all spec versions for ``source_id`` ordered by ``version ASC``."""
        rows = conn.execute(
            """
            SELECT source_id, version, spec_json, created_at
            FROM source_specs
            WHERE source_id = ?
            ORDER BY version ASC
            """,
            (source_id,),
        ).fetchall()
        return [_row_to_source_spec_row(row) for row in rows]


class SnapshotRepository:
    """Transactional CRUD repository for the ``snapshots`` table."""

    @staticmethod
    def insert(
        conn: sqlite3.Connection,
        bundle: SnapshotBundle,
        *,
        pinned: bool = False,
    ) -> SnapshotRow:
        """Insert a snapshot metadata row for ``bundle``."""
        snapshot_row = SnapshotRow(
            bundle_id=bundle.bundle_id,
            source_id=bundle.source_id,
            fetched_at=bundle.fetched_at,
            bundle=bundle,
            pinned=pinned,
        )
        conn.execute(
            """
            INSERT INTO snapshots (bundle_id, source_id, fetched_at, bundle_json, pinned)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                snapshot_row.bundle_id,
                snapshot_row.source_id,
                format_sqlite_utc(snapshot_row.fetched_at),
                snapshot_row.bundle.model_dump_json(),
                int(snapshot_row.pinned),
            ),
        )
        return snapshot_row

    @staticmethod
    def get(conn: sqlite3.Connection, bundle_id: str) -> SnapshotRow | None:
        """Return a ``SnapshotRow`` by ``bundle_id``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT bundle_id, source_id, fetched_at, bundle_json, pinned
            FROM snapshots
            WHERE bundle_id = ?
            """,
            (bundle_id,),
        ).fetchone()
        return _row_to_snapshot(row) if row is not None else None

    @staticmethod
    def list_for_source(conn: sqlite3.Connection, source_id: str) -> list[SnapshotRow]:
        """Return snapshots for ``source_id`` ordered newest-first."""
        rows = conn.execute(
            """
            SELECT bundle_id, source_id, fetched_at, bundle_json, pinned
            FROM snapshots
            WHERE source_id = ?
            ORDER BY fetched_at DESC, bundle_id DESC
            """,
            (source_id,),
        ).fetchall()
        return [_row_to_snapshot(row) for row in rows]

    @staticmethod
    def set_pinned(conn: sqlite3.Connection, bundle_id: str, *, pinned: bool) -> bool:
        """Set or clear the ``pinned`` flag on a snapshot; return True if a row was updated."""
        cursor = conn.execute(
            "UPDATE snapshots SET pinned = ? WHERE bundle_id = ?",
            (int(pinned), bundle_id),
        )
        return cursor.rowcount > 0

    @staticmethod
    def pin(conn: sqlite3.Connection, bundle_id: str) -> bool:
        """Mark a snapshot as ``pinned=1``; return True if a row was updated."""
        return SnapshotRepository.set_pinned(conn, bundle_id, pinned=True)

    @staticmethod
    def list_bundle_ids_for_source(conn: sqlite3.Connection, source_id: str) -> list[str]:
        """Return all ``bundle_id`` values belonging to ``source_id`` ordered newest-first."""
        rows = conn.execute(
            """
            SELECT bundle_id
            FROM snapshots
            WHERE source_id = ?
            ORDER BY fetched_at DESC, bundle_id DESC
            """,
            (source_id,),
        ).fetchall()
        return [str(row["bundle_id"]) for row in rows]

    @staticmethod
    def delete(conn: sqlite3.Connection, bundle_id: str) -> bool:
        """Delete a single snapshot row by ``bundle_id``; return True if deleted."""
        cursor = conn.execute("DELETE FROM snapshots WHERE bundle_id = ?", (bundle_id,))
        return cursor.rowcount > 0

    @staticmethod
    def delete_many(conn: sqlite3.Connection, bundle_ids: Sequence[str]) -> int:
        """Delete multiple snapshot rows by ``bundle_id`` and return the total deleted count."""
        unique_ids = list(dict.fromkeys(bundle_ids))
        if not unique_ids:
            return 0
        deleted = 0
        for start in range(0, len(unique_ids), _DELETE_CHUNK_SIZE):
            chunk = unique_ids[start : start + _DELETE_CHUNK_SIZE]
            placeholders = ", ".join("?" for _ in chunk)
            cursor = conn.execute(
                f"DELETE FROM snapshots WHERE bundle_id IN ({placeholders})",
                chunk,
            )
            deleted += cursor.rowcount
        return deleted


def _record_position_param(record: Record) -> int:
    return RECORD_POSITION_UNKNOWN if record.position is None else record.position


class RecordRepository:
    """Transactional CRUD and cursor-paginated query repository for the ``records`` table."""

    @staticmethod
    def insert(conn: sqlite3.Connection, source_id: str, record: Record) -> Record:
        """Insert a single record strictly; raises ``IntegrityError`` on duplicate key."""
        conn.execute(
            """
            INSERT INTO records (
                source_id, record_key, data_json, status, first_seen, last_seen, position
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source_id,
                record.record_key,
                _dumps_json(record.data),
                record.status,
                format_sqlite_utc(record.first_seen),
                format_sqlite_utc(record.last_seen),
                _record_position_param(record),
            ),
        )
        return record

    @staticmethod
    def upsert_many(
        conn: sqlite3.Connection,
        source_id: str,
        records: Sequence[Record],
    ) -> int:
        """Upsert records on ``(source_id, record_key)``, preserving original ``first_seen``."""
        if not records:
            return 0
        params = [
            (
                source_id,
                record.record_key,
                _dumps_json(record.data),
                record.status,
                format_sqlite_utc(record.first_seen),
                format_sqlite_utc(record.last_seen),
                _record_position_param(record),
            )
            for record in records
        ]
        conn.executemany(
            """
            INSERT INTO records (
                source_id, record_key, data_json, status, first_seen, last_seen, position
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source_id, record_key) DO UPDATE SET
                data_json = excluded.data_json,
                status = excluded.status,
                position = CASE
                    WHEN excluded.position = 2147483647 THEN records.position
                    ELSE excluded.position
                END,
                first_seen = CASE
                    WHEN records.first_seen <= excluded.first_seen THEN records.first_seen
                    ELSE excluded.first_seen
                END,
                last_seen = excluded.last_seen
            """,
            params,
        )
        return len(params)

    @staticmethod
    def get(conn: sqlite3.Connection, source_id: str, record_key: str) -> Record | None:
        """Return a single record for ``(source_id, record_key)``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT record_key, data_json, status, first_seen, last_seen, position
            FROM records
            WHERE source_id = ? AND record_key = ?
            """,
            (source_id, record_key),
        ).fetchone()
        return _row_to_record(row) if row is not None else None

    @staticmethod
    def list_all(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        status: RecordStatusFilter = "all",
    ) -> list[Record]:
        """Return all records for ``source_id`` ordered by ``record_key ASC``."""
        if status not in ("all", "active", "gone"):
            raise ValueError(f"Invalid record status filter: {status!r}")
        if status == "all":
            rows = conn.execute(
                """
                SELECT record_key, data_json, status, first_seen, last_seen, position
                FROM records
                WHERE source_id = ?
                ORDER BY position ASC, record_key ASC
                """,
                (source_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT record_key, data_json, status, first_seen, last_seen, position
                FROM records
                WHERE source_id = ? AND status = ?
                ORDER BY position ASC, record_key ASC
                """,
                (source_id, status),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    @staticmethod
    def count_by_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        status: RecordStatusFilter = "all",
    ) -> int:
        """Return total record count for ``source_id`` matching ``status``."""
        if status not in ("all", "active", "gone"):
            raise ValueError(f"Invalid record status filter: {status!r}")
        if status == "all":
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM records WHERE source_id = ?",
                (source_id,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM records WHERE source_id = ? AND status = ?",
                (source_id, status),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def list_paginated(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        status: RecordStatusFilter = "all",
        limit: int = 50,
        cursor: str | None = None,
    ) -> RecordPage:
        """Return a cursor-paginated slice ordered active-first (``status ASC, record_key ASC``)."""
        if status not in ("all", "active", "gone"):
            raise ValueError(f"Invalid record status filter: {status!r}")
        validated_limit = _validate_positive_limit(limit)
        cursor_pair = decode_record_cursor(cursor) if cursor is not None else None

        total_count = RecordRepository.count_by_source(conn, source_id, status=status)
        fetch_limit = validated_limit + 1

        if status == "all":
            if cursor_pair is None:
                rows = conn.execute(
                    """
                    SELECT record_key, data_json, status, first_seen, last_seen, position
                    FROM records
                    WHERE source_id = ?
                    ORDER BY status ASC, position ASC, record_key ASC
                    LIMIT ?
                    """,
                    (source_id, fetch_limit),
                ).fetchall()
            else:
                after_status, after_position, after_key = cursor_pair
                rows = conn.execute(
                    """
                    SELECT record_key, data_json, status, first_seen, last_seen, position
                    FROM records
                    WHERE source_id = ?
                      AND (status, position, record_key) > (?, ?, ?)
                    ORDER BY status ASC, position ASC, record_key ASC
                    LIMIT ?
                    """,
                    (source_id, after_status, after_position, after_key, fetch_limit),
                ).fetchall()
        else:
            if cursor_pair is None:
                rows = conn.execute(
                    """
                    SELECT record_key, data_json, status, first_seen, last_seen, position
                    FROM records
                    WHERE source_id = ? AND status = ?
                    ORDER BY status ASC, position ASC, record_key ASC
                    LIMIT ?
                    """,
                    (source_id, status, fetch_limit),
                ).fetchall()
            else:
                after_status, after_position, after_key = cursor_pair
                if after_status != status:
                    raise InvalidCursorError(
                        f"Records cursor status {after_status!r} does not match filter {status!r}"
                    )
                rows = conn.execute(
                    """
                    SELECT record_key, data_json, status, first_seen, last_seen, position
                    FROM records
                    WHERE source_id = ? AND status = ?
                      AND (position, record_key) > (?, ?)
                    ORDER BY status ASC, position ASC, record_key ASC
                    LIMIT ?
                    """,
                    (source_id, status, after_position, after_key, fetch_limit),
                ).fetchall()

        has_more = len(rows) > validated_limit
        page_rows = rows[:validated_limit]
        items = [_row_to_record(row) for row in page_rows]
        next_cursor = (
            encode_record_cursor(
                items[-1].record_key,
                status=items[-1].status,
                position=items[-1].position,
            )
            if has_more and items
            else None
        )
        return RecordPage(items=items, total_count=total_count, next_cursor=next_cursor)

    @staticmethod
    def delete_all_for_source(conn: sqlite3.Connection, source_id: str) -> int:
        """Delete all persisted records for ``source_id`` and return the deleted row count."""
        cursor = conn.execute("DELETE FROM records WHERE source_id = ?", (source_id,))
        return cursor.rowcount


class ChangeEventRepository:
    """Transactional CRUD and cursor-paginated query repository for ``change_events``."""

    @staticmethod
    def insert(conn: sqlite3.Connection, event: ChangeEvent) -> ChangeEvent:
        """Insert a single ``ChangeEvent`` row."""
        conn.execute(
            """
            INSERT INTO change_events (
                event_id,
                source_id,
                run_id,
                record_key,
                kind,
                changed_fields_json,
                before_json,
                after_json,
                quarantined,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.source_id,
                event.run_id,
                event.record_key,
                event.kind,
                json.dumps(event.changed_fields, ensure_ascii=False),
                _dumps_json(event.before) if event.before is not None else None,
                _dumps_json(event.after) if event.after is not None else None,
                int(event.quarantined),
                format_sqlite_utc(event.created_at),
            ),
        )
        return event

    @staticmethod
    def insert_many(conn: sqlite3.Connection, events: Sequence[ChangeEvent]) -> int:
        """Insert multiple ``ChangeEvent`` rows and return the inserted count."""
        if not events:
            return 0
        params = [
            (
                event.event_id,
                event.source_id,
                event.run_id,
                event.record_key,
                event.kind,
                json.dumps(event.changed_fields, ensure_ascii=False),
                _dumps_json(event.before) if event.before is not None else None,
                _dumps_json(event.after) if event.after is not None else None,
                int(event.quarantined),
                format_sqlite_utc(event.created_at),
            )
            for event in events
        ]
        conn.executemany(
            """
            INSERT INTO change_events (
                event_id,
                source_id,
                run_id,
                record_key,
                kind,
                changed_fields_json,
                before_json,
                after_json,
                quarantined,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            params,
        )
        return len(params)

    @staticmethod
    def get(conn: sqlite3.Connection, event_id: str) -> ChangeEvent | None:
        """Return a ``ChangeEvent`` by ``event_id``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT event_id, source_id, run_id, record_key, kind, changed_fields_json,
                   before_json, after_json, quarantined, created_at
            FROM change_events
            WHERE event_id = ?
            """,
            (event_id,),
        ).fetchone()
        return _row_to_change_event(row) if row is not None else None

    @staticmethod
    def list_for_run(conn: sqlite3.Connection, run_id: str) -> list[ChangeEvent]:
        """Return all events emitted by ``run_id`` ordered newest-first."""
        rows = conn.execute(
            """
            SELECT event_id, source_id, run_id, record_key, kind, changed_fields_json,
                   before_json, after_json, quarantined, created_at
            FROM change_events
            WHERE run_id = ?
            ORDER BY created_at DESC, event_id DESC
            """,
            (run_id,),
        ).fetchall()
        return [_row_to_change_event(row) for row in rows]

    @staticmethod
    def count_by_source(conn: sqlite3.Connection, source_id: str) -> int:
        """Return total change event count for ``source_id``."""
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM change_events WHERE source_id = ?",
            (source_id,),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def list_paginated(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> ChangeEventPage:
        """Return a newest-first cursor-paginated page (``created_at DESC, event_id DESC``)."""
        validated_limit = _validate_positive_limit(limit)
        cursor_pair = decode_change_event_cursor(cursor) if cursor is not None else None

        total_count = ChangeEventRepository.count_by_source(conn, source_id)
        fetch_limit = validated_limit + 1

        if cursor_pair is None:
            rows = conn.execute(
                """
                SELECT event_id, source_id, run_id, record_key, kind, changed_fields_json,
                       before_json, after_json, quarantined, created_at
                FROM change_events
                WHERE source_id = ?
                ORDER BY created_at DESC, event_id DESC
                LIMIT ?
                """,
                (source_id, fetch_limit),
            ).fetchall()
        else:
            cursor_dt, cursor_event_id = cursor_pair
            cursor_ts_str = format_sqlite_utc(cursor_dt)
            rows = conn.execute(
                """
                SELECT event_id, source_id, run_id, record_key, kind, changed_fields_json,
                       before_json, after_json, quarantined, created_at
                FROM change_events
                WHERE source_id = ?
                  AND (created_at, event_id) < (?, ?)
                ORDER BY created_at DESC, event_id DESC
                LIMIT ?
                """,
                (source_id, cursor_ts_str, cursor_event_id, fetch_limit),
            ).fetchall()

        has_more = len(rows) > validated_limit
        page_rows = rows[:validated_limit]
        items = [_row_to_change_event(row) for row in page_rows]
        next_cursor = (
            encode_change_event_cursor(
                created_at=items[-1].created_at,
                event_id=items[-1].event_id,
            )
            if has_more and items
            else None
        )
        return ChangeEventPage(items=items, total_count=total_count, next_cursor=next_cursor)

    @staticmethod
    def latest_run_summary(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        last_run_at: datetime | None,
    ) -> LatestRunEventSummary | None:
        """Count non-quarantined ``new``/``changed``/``gone`` events strictly at ``last_run_at``.

        Returns ``None`` when ``last_run_at is None`` or when zero qualifying events exist (C1).
        """
        if last_run_at is None:
            return None
        last_run_utc = validate_utc_datetime(last_run_at)
        last_run_str = format_sqlite_utc(last_run_utc)
        row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN kind = 'new' THEN 1 ELSE 0 END), 0) AS new_count,
                COALESCE(SUM(CASE WHEN kind = 'changed' THEN 1 ELSE 0 END), 0) AS changed_count,
                COALESCE(SUM(CASE WHEN kind = 'gone' THEN 1 ELSE 0 END), 0) AS gone_count
            FROM change_events
            WHERE source_id = ?
              AND created_at = ?
              AND quarantined = 0
              AND kind IN ('new', 'changed', 'gone')
            """,
            (source_id, last_run_str),
        ).fetchone()
        if row is None:
            return None
        new_count = int(row["new_count"])
        changed_count = int(row["changed_count"])
        gone_count = int(row["gone_count"])
        if new_count + changed_count + gone_count == 0:
            return None
        return LatestRunEventSummary(
            new_count=new_count,
            changed_count=changed_count,
            gone_count=gone_count,
            created_at=last_run_utc,
        )


class RunRepository:
    """Transactional CRUD and lifecycle repository for the ``runs`` table."""

    @staticmethod
    def insert(conn: sqlite3.Connection, run: RunRow) -> RunRow:
        """Insert a ``RunRow`` (either in-flight ``'running'`` or terminal)."""
        conn.execute(
            """
            INSERT INTO runs (
                run_id,
                source_id,
                spec_version,
                status,
                started_at,
                finished_at,
                duration_ms,
                records_extracted,
                changes_detected,
                llm_calls,
                total_tokens,
                health_metrics_json,
                error_message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run.run_id,
                run.source_id,
                run.spec_version,
                run.status,
                format_sqlite_utc(run.started_at),
                format_sqlite_utc(run.finished_at) if run.finished_at is not None else None,
                run.duration_ms,
                run.records_extracted,
                run.changes_detected,
                run.llm_calls,
                run.total_tokens,
                run.health_metrics.model_dump_json() if run.health_metrics is not None else None,
                run.error_message,
            ),
        )
        return run

    @staticmethod
    def update(conn: sqlite3.Connection, run: RunRow) -> RunRow:
        """Update an existing ``runs`` row; raises ``LookupError`` if missing."""
        validated = RunRow.model_validate(run.model_dump())
        cursor = conn.execute(
            """
            UPDATE runs
            SET status = ?,
                finished_at = ?,
                duration_ms = ?,
                records_extracted = ?,
                changes_detected = ?,
                llm_calls = ?,
                total_tokens = ?,
                health_metrics_json = ?,
                error_message = ?
            WHERE run_id = ? AND source_id = ?
            """,
            (
                validated.status,
                (
                    format_sqlite_utc(validated.finished_at)
                    if validated.finished_at is not None
                    else None
                ),
                validated.duration_ms,
                validated.records_extracted,
                validated.changes_detected,
                validated.llm_calls,
                validated.total_tokens,
                (
                    validated.health_metrics.model_dump_json()
                    if validated.health_metrics is not None
                    else None
                ),
                validated.error_message,
                validated.run_id,
                validated.source_id,
            ),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"Run not found: {validated.run_id}")
        return validated

    @staticmethod
    def get(conn: sqlite3.Connection, run_id: str) -> RunRow | None:
        """Return a ``RunRow`` by ``run_id``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT run_id, source_id, spec_version, status, started_at, finished_at,
                   duration_ms, records_extracted, changes_detected, llm_calls,
                   total_tokens, health_metrics_json, error_message
            FROM runs
            WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
        return _row_to_run(row) if row is not None else None

    @staticmethod
    def list_for_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        limit: int = 50,
    ) -> list[RunRow]:
        """Return runs for ``source_id`` ordered newest-first (``started_at DESC, run_id DESC``)."""
        validated_limit = _validate_positive_limit(limit)
        rows = conn.execute(
            """
            SELECT run_id, source_id, spec_version, status, started_at, finished_at,
                   duration_ms, records_extracted, changes_detected, llm_calls,
                   total_tokens, health_metrics_json, error_message
            FROM runs
            WHERE source_id = ?
            ORDER BY started_at DESC, run_id DESC
            LIMIT ?
            """,
            (source_id, validated_limit),
        ).fetchall()
        return [_row_to_run(row) for row in rows]

    @staticmethod
    def has_running_for_source(conn: sqlite3.Connection, source_id: str) -> bool:
        """Return True iff ``source_id`` has an active ``status='running'`` row in ``runs``."""
        _require_non_blank(source_id, "source_id")
        row = conn.execute(
            "SELECT 1 FROM runs WHERE source_id = ? AND status = 'running' LIMIT 1",
            (source_id,),
        ).fetchone()
        return row is not None

    @staticmethod
    def latest_for_source(conn: sqlite3.Connection, source_id: str) -> RunRow | None:
        """Return the most recent ``RunRow`` for ``source_id``, or ``None`` if no runs exist."""
        row = conn.execute(
            """
            SELECT run_id, source_id, spec_version, status, started_at, finished_at,
                   duration_ms, records_extracted, changes_detected, llm_calls,
                   total_tokens, health_metrics_json, error_message
            FROM runs
            WHERE source_id = ?
            ORDER BY started_at DESC, run_id DESC
            LIMIT 1
            """,
            (source_id,),
        ).fetchone()
        return _row_to_run(row) if row is not None else None

    @staticmethod
    def recent_healthy_record_counts(
        conn: sqlite3.Connection,
        source_id: str,
        limit: int = 10,
    ) -> list[int]:
        """Return ``records_extracted`` for recent ``status='ok'`` runs of ``source_id``."""
        validated_limit = _validate_positive_limit(limit)
        rows = conn.execute(
            """
            SELECT records_extracted
            FROM runs
            WHERE source_id = ? AND status = 'ok'
            ORDER BY started_at DESC, run_id DESC
            LIMIT ?
            """,
            (source_id, validated_limit),
        ).fetchall()
        return [int(row["records_extracted"]) for row in rows]

    @staticmethod
    def sweep_stale_running(
        conn: sqlite3.Connection,
        finished_at: datetime,
        *,
        error_message: str = DEFAULT_STALE_RUN_ERROR_MESSAGE,
    ) -> int:
        """Transition leftover ``status='running'`` rows to ``'interrupted'`` and align sources."""
        finished_utc = validate_utc_datetime(finished_at)
        resolved_error = _require_non_blank(error_message, "error_message")

        stale_rows = conn.execute(
            "SELECT run_id, source_id, started_at FROM runs WHERE status = 'running'"
        ).fetchall()
        if not stale_rows:
            return 0

        updated = 0
        affected_sources: dict[str, datetime] = {}
        for row in stale_rows:
            run_id = str(row["run_id"])
            source_id = str(row["source_id"])
            started_utc = parse_sqlite_utc(str(row["started_at"]))
            effective_finished = finished_utc if finished_utc >= started_utc else started_utc
            duration_ms = (effective_finished - started_utc).total_seconds() * 1000.0
            cursor = conn.execute(
                """
                UPDATE runs
                SET status = 'interrupted',
                    finished_at = ?,
                    duration_ms = ?,
                    error_message = COALESCE(error_message, ?)
                WHERE run_id = ? AND status = 'running'
                """,
                (
                    format_sqlite_utc(effective_finished),
                    duration_ms,
                    resolved_error,
                    run_id,
                ),
            )
            if cursor.rowcount > 0:
                updated += cursor.rowcount
                prev_ts = affected_sources.get(source_id)
                if prev_ts is None or effective_finished > prev_ts:
                    affected_sources[source_id] = effective_finished

        # m11: align affected sources.last_run_at so C1 clears stale summary bars after a crash.
        for source_id, source_finished in affected_sources.items():
            ts_str = format_sqlite_utc(source_finished)
            conn.execute(
                """
                UPDATE sources
                SET last_run_at = CASE
                        WHEN last_run_at IS NULL OR last_run_at < ? THEN ?
                        ELSE last_run_at
                    END,
                    updated_at = CASE WHEN updated_at < ? THEN ? ELSE updated_at END
                WHERE source_id = ?
                """,
                (ts_str, ts_str, ts_str, ts_str, source_id),
            )
        return updated


class ExploreSessionRepository:
    """Transactional CRUD and lifecycle repository for the ``explore_sessions`` table."""

    @staticmethod
    def insert(conn: sqlite3.Connection, session: ExploreSessionRow) -> ExploreSessionRow:
        """Insert a new ``ExploreSessionRow``; raises ``IntegrityError`` on duplicate ID."""
        conn.execute(
            """
            INSERT INTO explore_sessions (
                session_id,
                source_id,
                state,
                goal,
                feedback_note,
                seed_url,
                confirm_schema_reset,
                snapshot_bundle_id,
                target_schema_json,
                target_record_key_json,
                candidate_spec_json,
                preview_records_json,
                preview_record_count,
                turns_used,
                total_tokens,
                duration_ms,
                explorer_model,
                failure_reason,
                trace_json,
                created_at,
                updated_at,
                finished_at,
                secret_header_refs_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session.session_id,
                session.source_id,
                session.state,
                session.goal,
                session.feedback_note,
                session.seed_url,
                int(session.confirm_schema_reset),
                session.snapshot_bundle_id,
                (
                    session.target_schema.model_dump_json()
                    if session.target_schema is not None
                    else None
                ),
                (
                    json.dumps(session.target_record_key, ensure_ascii=False)
                    if session.target_record_key is not None
                    else None
                ),
                (
                    session.candidate_spec.model_dump_json()
                    if session.candidate_spec is not None
                    else None
                ),
                (
                    _dumps_json(session.preview_records)
                    if session.preview_records is not None
                    else None
                ),
                session.preview_record_count,
                session.turns_used,
                session.total_tokens,
                session.duration_ms,
                session.explorer_model,
                session.failure_reason,
                _dumps_json(session.trace),
                format_sqlite_utc(session.created_at),
                format_sqlite_utc(session.updated_at),
                (
                    format_sqlite_utc(session.finished_at)
                    if session.finished_at is not None
                    else None
                ),
                _dumps_json(session.secret_header_refs) if session.secret_header_refs else None,
            ),
        )
        return session

    @staticmethod
    def get(conn: sqlite3.Connection, session_id: str) -> ExploreSessionRow | None:
        """Return an ``ExploreSessionRow`` by ``session_id``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT session_id, source_id, state, goal, feedback_note, seed_url,
                   confirm_schema_reset, snapshot_bundle_id, target_schema_json,
                   target_record_key_json, candidate_spec_json, preview_records_json,
                   preview_record_count, turns_used, total_tokens, duration_ms,
                   explorer_model, failure_reason, trace_json, created_at, updated_at,
                   finished_at, secret_header_refs_json
            FROM explore_sessions
            WHERE session_id = ?
            """,
            (session_id,),
        ).fetchone()
        return _row_to_explore_session(row) if row is not None else None

    @staticmethod
    def latest_secret_header_refs(conn: sqlite3.Connection, source_id: str) -> dict[str, str]:
        """Return the saved sign-in used by the newest session of ``source_id``."""
        latest = ExploreSessionRepository.latest_for_source(conn, source_id)
        return dict(latest.secret_header_refs) if latest is not None else {}

    @staticmethod
    def latest_goal(conn: sqlite3.Connection, source_id: str) -> str | None:
        """Return the goal of the newest session of ``source_id`` that has one."""
        row = conn.execute(
            """
            SELECT goal
            FROM explore_sessions
            WHERE source_id = ? AND goal IS NOT NULL
            ORDER BY created_at DESC, session_id DESC
            LIMIT 1
            """,
            (source_id,),
        ).fetchone()
        return str(row["goal"]) if row is not None else None

    @staticmethod
    def latest_for_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        state: ExploreSessionState | None = None,
    ) -> ExploreSessionRow | None:
        """Return the most recent ``ExploreSessionRow`` for ``source_id``, or ``None``."""
        if state is not None and state not in _VALID_EXPLORE_SESSION_STATES:
            raise ValueError(f"Invalid explore session state: {state!r}")
        if state is None:
            row = conn.execute(
                """
                SELECT session_id, source_id, state, goal, feedback_note, seed_url,
                       confirm_schema_reset, snapshot_bundle_id, target_schema_json,
                       target_record_key_json, candidate_spec_json, preview_records_json,
                       preview_record_count, turns_used, total_tokens, duration_ms,
                       explorer_model, failure_reason, trace_json, created_at, updated_at,
                       finished_at, secret_header_refs_json
                FROM explore_sessions
                WHERE source_id = ?
                ORDER BY created_at DESC, session_id DESC
                LIMIT 1
                """,
                (source_id,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT session_id, source_id, state, goal, feedback_note, seed_url,
                       confirm_schema_reset, snapshot_bundle_id, target_schema_json,
                       target_record_key_json, candidate_spec_json, preview_records_json,
                       preview_record_count, turns_used, total_tokens, duration_ms,
                       explorer_model, failure_reason, trace_json, created_at, updated_at,
                       finished_at, secret_header_refs_json
                FROM explore_sessions
                WHERE source_id = ? AND state = ?
                ORDER BY created_at DESC, session_id DESC
                LIMIT 1
                """,
                (source_id, state),
            ).fetchone()
        return _row_to_explore_session(row) if row is not None else None

    @staticmethod
    def has_any_running(conn: sqlite3.Connection) -> bool:
        """Return True iff at least one explore session is globally in ``state='running'``."""
        row = conn.execute(
            "SELECT 1 FROM explore_sessions WHERE state = 'running' LIMIT 1"
        ).fetchone()
        return row is not None

    @staticmethod
    def update(conn: sqlite3.Connection, session: ExploreSessionRow) -> ExploreSessionRow:
        """Update an existing ``explore_sessions`` row; raises ``LookupError`` if missing."""
        validated = ExploreSessionRow.model_validate(session.model_dump())
        cursor = conn.execute(
            """
            UPDATE explore_sessions
            SET state = ?,
                goal = ?,
                feedback_note = ?,
                seed_url = ?,
                confirm_schema_reset = ?,
                snapshot_bundle_id = ?,
                target_schema_json = ?,
                target_record_key_json = ?,
                candidate_spec_json = ?,
                preview_records_json = ?,
                preview_record_count = ?,
                turns_used = ?,
                total_tokens = ?,
                duration_ms = ?,
                explorer_model = ?,
                failure_reason = ?,
                trace_json = ?,
                updated_at = ?,
                finished_at = ?
            WHERE session_id = ? AND source_id = ?
            """,
            (
                validated.state,
                validated.goal,
                validated.feedback_note,
                validated.seed_url,
                int(validated.confirm_schema_reset),
                validated.snapshot_bundle_id,
                (
                    validated.target_schema.model_dump_json()
                    if validated.target_schema is not None
                    else None
                ),
                (
                    json.dumps(validated.target_record_key, ensure_ascii=False)
                    if validated.target_record_key is not None
                    else None
                ),
                (
                    validated.candidate_spec.model_dump_json()
                    if validated.candidate_spec is not None
                    else None
                ),
                (
                    _dumps_json(validated.preview_records)
                    if validated.preview_records is not None
                    else None
                ),
                validated.preview_record_count,
                validated.turns_used,
                validated.total_tokens,
                validated.duration_ms,
                validated.explorer_model,
                validated.failure_reason,
                _dumps_json(validated.trace),
                format_sqlite_utc(validated.updated_at),
                (
                    format_sqlite_utc(validated.finished_at)
                    if validated.finished_at is not None
                    else None
                ),
                validated.session_id,
                validated.source_id,
            ),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"Explore session not found: {validated.session_id}")
        return validated

    @staticmethod
    def sweep_stale_running(
        conn: sqlite3.Connection,
        finished_at: datetime,
        *,
        failure_reason: str = DEFAULT_STALE_EXPLORE_FAILURE_REASON,
    ) -> int:
        """Transition leftover ``state='running'`` sessions to ``'failed'``; return count."""
        finished_utc = validate_utc_datetime(finished_at)
        resolved_reason = _require_non_blank(failure_reason, "failure_reason")

        stale_rows = conn.execute(
            """
            SELECT session_id, created_at, updated_at
            FROM explore_sessions
            WHERE state = 'running'
            """
        ).fetchall()
        if not stale_rows:
            return 0

        updated = 0
        for row in stale_rows:
            session_id = str(row["session_id"])
            created_utc = parse_sqlite_utc(str(row["created_at"]))
            updated_utc = parse_sqlite_utc(str(row["updated_at"]))
            effective_finished = finished_utc if finished_utc >= created_utc else created_utc
            effective_updated = max(updated_utc, effective_finished)
            duration_ms = (effective_finished - created_utc).total_seconds() * 1000.0
            cursor = conn.execute(
                """
                UPDATE explore_sessions
                SET state = 'failed',
                    failure_reason = COALESCE(failure_reason, ?),
                    duration_ms = COALESCE(duration_ms, ?),
                    updated_at = ?,
                    finished_at = ?
                WHERE session_id = ? AND state = 'running'
                """,
                (
                    resolved_reason,
                    duration_ms,
                    format_sqlite_utc(effective_updated),
                    format_sqlite_utc(effective_finished),
                    session_id,
                ),
            )
            updated += cursor.rowcount
        return updated


class ProbationVerificationRepository:
    """Transactional repository for spec-version-scoped ``probation_verifications`` rows (C3)."""

    @staticmethod
    def insert(
        conn: sqlite3.Connection,
        verification: ProbationVerificationRow,
    ) -> ProbationVerificationRow:
        """Insert a ``ProbationVerificationRow``."""
        conn.execute(
            """
            INSERT INTO probation_verifications (
                verification_id,
                source_id,
                spec_version,
                run_id,
                bundle_id,
                record_set_fingerprint,
                outcome,
                overlap_score,
                grounded_canary_count,
                canary_model,
                used_distinct_model,
                llm_calls,
                total_tokens,
                diff_table_json,
                detail,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                verification.verification_id,
                verification.source_id,
                verification.spec_version,
                verification.run_id,
                verification.bundle_id,
                verification.record_set_fingerprint,
                verification.outcome,
                verification.overlap_score,
                verification.grounded_canary_count,
                verification.canary_model,
                (
                    int(verification.used_distinct_model)
                    if verification.used_distinct_model is not None
                    else None
                ),
                verification.llm_calls,
                verification.total_tokens,
                (
                    _dumps_json(verification.diff_table)
                    if verification.diff_table is not None
                    else None
                ),
                verification.detail,
                format_sqlite_utc(verification.created_at),
            ),
        )
        return verification

    @staticmethod
    def list_for_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        limit: int = 50,
    ) -> list[ProbationVerificationRow]:
        """Return probation verifications for ``source_id`` ordered newest-first."""
        validated_limit = _validate_positive_limit(limit)
        rows = conn.execute(
            """
            SELECT verification_id, source_id, spec_version, run_id, bundle_id,
                   record_set_fingerprint, outcome, overlap_score, grounded_canary_count,
                   canary_model, used_distinct_model, llm_calls, total_tokens,
                   diff_table_json, detail, created_at
            FROM probation_verifications
            WHERE source_id = ?
            ORDER BY created_at DESC, verification_id DESC
            LIMIT ?
            """,
            (source_id, validated_limit),
        ).fetchall()
        return [_row_to_probation_verification(row) for row in rows]

    @staticmethod
    def latest_failure_for_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        spec_version: int | None = None,
    ) -> ProbationVerificationRow | None:
        """Return the latest ``outcome='failed'`` probation row for ``source_id``, or ``None``."""
        if spec_version is None:
            row = conn.execute(
                """
                SELECT verification_id, source_id, spec_version, run_id, bundle_id,
                       record_set_fingerprint, outcome, overlap_score, grounded_canary_count,
                       canary_model, used_distinct_model, llm_calls, total_tokens,
                       diff_table_json, detail, created_at
                FROM probation_verifications
                WHERE source_id = ? AND outcome = 'failed'
                ORDER BY created_at DESC, verification_id DESC
                LIMIT 1
                """,
                (source_id,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT verification_id, source_id, spec_version, run_id, bundle_id,
                       record_set_fingerprint, outcome, overlap_score, grounded_canary_count,
                       canary_model, used_distinct_model, llm_calls, total_tokens,
                       diff_table_json, detail, created_at
                FROM probation_verifications
                WHERE source_id = ? AND spec_version = ? AND outcome = 'failed'
                ORDER BY created_at DESC, verification_id DESC
                LIMIT 1
                """,
                (source_id, spec_version),
            ).fetchone()
        return _row_to_probation_verification(row) if row is not None else None

    @staticmethod
    def has_verified_fingerprint(
        conn: sqlite3.Connection,
        source_id: str,
        spec_version: int,
        fingerprint: str,
    ) -> bool:
        """Return True iff ``fingerprint`` is already ``verified`` for ``(source_id, spec_version)``."""  # noqa: E501
        row = conn.execute(
            """
            SELECT 1
            FROM probation_verifications
            WHERE source_id = ?
              AND spec_version = ?
              AND record_set_fingerprint = ?
              AND outcome = 'verified'
            LIMIT 1
            """,
            (source_id, spec_version, fingerprint),
        ).fetchone()
        return row is not None

    @staticmethod
    def count_distinct_verified(
        conn: sqlite3.Connection,
        source_id: str,
        spec_version: int,
    ) -> int:
        """Count distinct ``record_set_fingerprint`` values verified for ``(source_id, spec_version)``."""  # noqa: E501
        row = conn.execute(
            """
            SELECT COUNT(DISTINCT record_set_fingerprint) AS cnt
            FROM probation_verifications
            WHERE source_id = ?
              AND spec_version = ?
              AND outcome = 'verified'
            """,
            (source_id, spec_version),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def count_inconclusive_for_day(
        conn: sqlite3.Connection,
        *,
        source_id: str,
        spec_version: int,
        record_set_fingerprint: str,
        day_utc: str,
    ) -> int:
        """Count ``inconclusive`` Canary rows for ``(source_id, spec_version, fingerprint)`` on ``day_utc`` (C8)."""  # noqa: E501
        _require_non_blank(source_id, "source_id")
        validated_version = _validate_positive_int(spec_version, "spec_version")
        _require_non_blank(record_set_fingerprint, "record_set_fingerprint")
        day_start_iso, next_day_start_iso = _parse_utc_day_bounds(day_utc)
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM probation_verifications
            WHERE source_id = ?
              AND spec_version = ?
              AND record_set_fingerprint = ?
              AND outcome = 'inconclusive'
              AND created_at >= ?
              AND created_at < ?
            """,
            (
                source_id,
                validated_version,
                record_set_fingerprint,
                day_start_iso,
                next_day_start_iso,
            ),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def is_latest_unchanged_skipped(
        conn: sqlite3.Connection,
        *,
        source_id: str,
        spec_version: int,
        record_set_fingerprint: str,
    ) -> bool:
        """Return True iff the latest row for ``(source_id, spec_version)`` is ``unchanged_skipped`` for ``record_set_fingerprint`` (m9)."""  # noqa: E501
        _require_non_blank(source_id, "source_id")
        validated_version = _validate_positive_int(spec_version, "spec_version")
        _require_non_blank(record_set_fingerprint, "record_set_fingerprint")
        row = conn.execute(
            """
            SELECT outcome, record_set_fingerprint
            FROM probation_verifications
            WHERE source_id = ?
              AND spec_version = ?
            ORDER BY created_at DESC, verification_id DESC
            LIMIT 1
            """,
            (source_id, validated_version),
        ).fetchone()
        if row is None:
            return False
        return (
            str(row["outcome"]) == "unchanged_skipped"
            and str(row["record_set_fingerprint"]) == record_set_fingerprint
        )


class RadarRepository:
    """Transactional CRUD and stats repository for the ``radars`` table."""

    @staticmethod
    def insert(conn: sqlite3.Connection, row: RadarRow) -> RadarRow:
        """Insert a new Radar row; raises ``IntegrityError`` on duplicate ``radar_id``."""
        conn.execute(
            """
            INSERT INTO radars (radar_id, name, description, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                row.radar_id,
                row.name,
                row.description,
                row.status,
                format_sqlite_utc(row.created_at),
                format_sqlite_utc(row.updated_at),
            ),
        )
        return row

    @staticmethod
    def get(conn: sqlite3.Connection, radar_id: str) -> RadarRow | None:
        """Return a ``RadarRow`` by ``radar_id``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT radar_id, name, description, status, created_at, updated_at
            FROM radars
            WHERE radar_id = ?
            """,
            (radar_id,),
        ).fetchone()
        return _row_to_radar(row) if row is not None else None

    @staticmethod
    def list_all(conn: sqlite3.Connection) -> list[RadarRow]:
        """Return all Radars ordered by ``created_at ASC, radar_id ASC``."""
        rows = conn.execute(
            """
            SELECT radar_id, name, description, status, created_at, updated_at
            FROM radars
            ORDER BY created_at ASC, radar_id ASC
            """
        ).fetchall()
        return [_row_to_radar(row) for row in rows]

    @staticmethod
    def update(conn: sqlite3.Connection, row: RadarRow) -> RadarRow:
        """Update an existing Radar row; raises ``LookupError`` if ``radar_id`` is missing."""
        validated = RadarRow.model_validate(row.model_dump())
        cursor = conn.execute(
            """
            UPDATE radars
            SET name = ?,
                description = ?,
                status = ?,
                updated_at = ?
            WHERE radar_id = ?
            """,
            (
                validated.name,
                validated.description,
                validated.status,
                format_sqlite_utc(validated.updated_at),
                validated.radar_id,
            ),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"Radar not found: {validated.radar_id}")
        return validated

    @staticmethod
    def delete(conn: sqlite3.Connection, radar_id: str) -> bool:
        """Delete a Radar by ``radar_id`` (cascades briefs/alerts, detaches sources)."""
        cursor = conn.execute("DELETE FROM radars WHERE radar_id = ?", (radar_id,))
        return cursor.rowcount > 0

    @staticmethod
    def get_stats_map(conn: sqlite3.Connection) -> dict[str, RadarStats]:
        """Return member count, unread alert count, and latest non-pending brief per Radar."""
        radar_rows = conn.execute("SELECT radar_id FROM radars").fetchall()
        if not radar_rows:
            return {}
        radar_ids = [str(row["radar_id"]) for row in radar_rows]

        member_counts = {
            str(row["radar_id"]): int(row["cnt"])
            for row in conn.execute(
                """
                SELECT radar_id, COUNT(*) AS cnt
                FROM sources
                WHERE radar_id IS NOT NULL
                GROUP BY radar_id
                """
            ).fetchall()
        }
        unread_counts = {
            str(row["radar_id"]): int(row["cnt"])
            for row in conn.execute(
                """
                SELECT radar_id, COUNT(*) AS cnt
                FROM alerts
                WHERE radar_id IS NOT NULL AND read_at IS NULL
                GROUP BY radar_id
                """
            ).fetchall()
        }
        latest_briefs: dict[str, tuple[datetime, str]] = {
            str(row["radar_id"]): (
                parse_sqlite_utc(str(row["created_at"])),
                str(row["headline"]),
            )
            for row in conn.execute(
                """
                SELECT radar_id, created_at, headline
                FROM (
                    SELECT
                        radar_id,
                        created_at,
                        headline,
                        ROW_NUMBER() OVER (
                            PARTITION BY radar_id
                            ORDER BY created_at DESC, brief_id DESC
                        ) AS rn
                    FROM radar_briefs
                    WHERE radar_id IS NOT NULL
                      AND status != 'pending'
                )
                WHERE rn = 1
                """
            ).fetchall()
        }

        stats: dict[str, RadarStats] = {}
        for radar_id in radar_ids:
            latest = latest_briefs.get(radar_id)
            stats[radar_id] = RadarStats(
                member_count=member_counts.get(radar_id, 0),
                unread_alert_count=unread_counts.get(radar_id, 0),
                latest_brief_at=latest[0] if latest is not None else None,
                latest_brief_headline=latest[1] if latest is not None else None,
            )
        return stats


class RadarBriefRepository:
    """Transactional CRUD, crash-safe finalization, cursor pagination, and pruning for ``radar_briefs``."""  # noqa: E501

    @staticmethod
    def insert(conn: sqlite3.Connection, row: RadarBriefRow) -> RadarBriefRow:
        """Insert a ``RadarBriefRow``."""
        conn.execute(
            """
            INSERT INTO radar_briefs (
                brief_id,
                radar_id,
                source_id,
                run_id,
                headline,
                summary,
                items_json,
                source_ids_json,
                change_event_ids_json,
                analyst_model,
                llm_calls,
                total_tokens,
                status,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row.brief_id,
                row.radar_id,
                row.source_id,
                row.run_id,
                row.headline,
                row.summary,
                _dumps_json(row.items),
                json.dumps(row.source_ids, ensure_ascii=False),
                json.dumps(row.change_event_ids, ensure_ascii=False),
                row.analyst_model,
                row.llm_calls,
                row.total_tokens,
                row.status,
                format_sqlite_utc(row.created_at),
            ),
        )
        return row

    @staticmethod
    def get(conn: sqlite3.Connection, brief_id: str) -> RadarBriefRow | None:
        """Return a ``RadarBriefRow`` by ``brief_id``, or ``None`` if absent."""
        row = conn.execute(
            f"""
            SELECT {_RADAR_BRIEF_SELECT_COLUMNS}
            FROM radar_briefs
            WHERE brief_id = ?
            """,
            (brief_id,),
        ).fetchone()
        return _row_to_radar_brief(row) if row is not None else None

    @staticmethod
    def get_by_run_id(conn: sqlite3.Connection, run_id: str) -> RadarBriefRow | None:
        """Return the ``RadarBriefRow`` associated with ``run_id``, or ``None``."""
        row = conn.execute(
            f"""
            SELECT {_RADAR_BRIEF_SELECT_COLUMNS}
            FROM radar_briefs
            WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
        return _row_to_radar_brief(row) if row is not None else None

    @staticmethod
    def finalize_pending(
        conn: sqlite3.Connection,
        brief_id: str,
        *,
        status: Literal["ok", "fallback_host"],
        headline: str,
        summary: str,
        items: Sequence[dict[str, Any]],
        source_ids: Sequence[str],
        analyst_model: str | None,
        llm_calls: int,
        total_tokens: int,
    ) -> RadarBriefRow | None:
        """Transition ``brief_id`` from ``pending`` to ``ok`` or ``fallback_host`` once.

        Returns the updated ``RadarBriefRow``, or ``None`` if ``brief_id`` is missing or was
        already finalized (prevents double-finalize races).
        """
        if status not in ("ok", "fallback_host"):
            raise ValueError(
                f"finalize_pending status must be 'ok' or 'fallback_host', got {status!r}"
            )
        validated_calls = _validate_non_negative_int(llm_calls, "llm_calls")
        validated_tokens = _validate_non_negative_int(total_tokens, "total_tokens")
        if analyst_model is not None:
            _require_non_blank(analyst_model, "analyst_model")
        normalized_source_ids = [_require_non_blank(sid, "source_ids item") for sid in source_ids]
        items_list = list(items)
        for item in items_list:
            if not isinstance(item, dict):
                raise ValueError(f"items elements must be dicts, got {type(item).__name__}")
        items_json = _dumps_json(items_list)
        source_ids_json = json.dumps(normalized_source_ids, ensure_ascii=False)

        cursor = conn.execute(
            """
            UPDATE radar_briefs
            SET status = ?,
                headline = ?,
                summary = ?,
                items_json = ?,
                source_ids_json = ?,
                analyst_model = ?,
                llm_calls = ?,
                total_tokens = ?
            WHERE brief_id = ?
              AND status = 'pending'
            """,
            (
                status,
                headline,
                summary,
                items_json,
                source_ids_json,
                analyst_model,
                validated_calls,
                validated_tokens,
                brief_id,
            ),
        )
        if cursor.rowcount == 0:
            return None
        return RadarBriefRepository.get(conn, brief_id)

    @staticmethod
    def delete_pending(conn: sqlite3.Connection, brief_id: str) -> bool:
        """CAS-delete a single ``radar_briefs`` row iff ``status = 'pending'`` (M7 I2)."""
        _require_non_blank(brief_id, "brief_id")
        cursor = conn.execute(
            "DELETE FROM radar_briefs WHERE brief_id = ? AND status = 'pending'",
            (brief_id,),
        )
        return int(cursor.rowcount) > 0

    @staticmethod
    def delete_by_ids(conn: sqlite3.Connection, brief_ids: Sequence[str]) -> int:
        """Delete multiple ``radar_briefs`` rows by ``brief_id`` (used by Radar batch consolidation ``n2``)."""  # noqa: E501
        unique_ids = list(dict.fromkeys(brief_ids))
        if not unique_ids:
            return 0
        deleted = 0
        for start in range(0, len(unique_ids), _DELETE_CHUNK_SIZE):
            chunk = unique_ids[start : start + _DELETE_CHUNK_SIZE]
            placeholders = ", ".join("?" for _ in chunk)
            cursor = conn.execute(
                f"DELETE FROM radar_briefs WHERE brief_id IN ({placeholders})",
                chunk,
            )
            deleted += cursor.rowcount
        return deleted

    @staticmethod
    def list_pending(conn: sqlite3.Connection, *, limit: int = 100) -> list[RadarBriefRow]:
        """Return unfinalized ``status='pending'`` briefs oldest-first for startup recovery (C3)."""
        validated_limit = _validate_positive_limit(limit)
        rows = conn.execute(
            f"""
            SELECT {_RADAR_BRIEF_SELECT_COLUMNS}
            FROM radar_briefs
            WHERE status = 'pending'
            ORDER BY created_at ASC, brief_id ASC
            LIMIT ?
            """,
            (validated_limit,),
        ).fetchall()
        return [_row_to_radar_brief(row) for row in rows]

    @staticmethod
    def list_page(
        conn: sqlite3.Connection,
        *,
        radar_id: str | None = None,
        source_id: str | None = None,
        include_pending: bool = True,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[RadarBriefRow], str | None]:
        """Return a newest-first keyset-paginated slice (``created_at DESC, brief_id DESC``)."""
        if not isinstance(include_pending, bool):
            raise ValueError(f"include_pending must be a bool, got {include_pending!r}")
        validated_limit = _validate_bounded_limit(limit, max_limit=_MAX_PAGE_LIMIT)
        cursor_pair = decode_radar_brief_cursor(cursor) if cursor is not None else None

        conditions: list[str] = []
        params: list[Any] = []
        if radar_id is not None:
            conditions.append("radar_id = ?")
            params.append(radar_id)
        if source_id is not None:
            conditions.append("source_id = ?")
            params.append(source_id)
        if not include_pending:
            conditions.append("status != 'pending'")
        if cursor_pair is not None:
            cursor_dt, cursor_brief_id = cursor_pair
            conditions.append("(created_at, brief_id) < (?, ?)")
            params.extend([format_sqlite_utc(cursor_dt), cursor_brief_id])

        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(validated_limit + 1)

        rows = conn.execute(
            f"""
            SELECT {_RADAR_BRIEF_SELECT_COLUMNS}
            FROM radar_briefs
            {where_sql}
            ORDER BY created_at DESC, brief_id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()

        has_more = len(rows) > validated_limit
        items = [_row_to_radar_brief(row) for row in rows[:validated_limit]]
        next_cursor = (
            encode_radar_brief_cursor(
                created_at=items[-1].created_at,
                brief_id=items[-1].brief_id,
            )
            if has_more and items
            else None
        )
        return items, next_cursor

    @staticmethod
    def get_latest_for_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        radar_id: str | None = None,
    ) -> RadarBriefRow | None:
        """Return the latest brief for ``source_id`` (or its ``radar_id``), preferring finalized rows."""  # noqa: E501
        if radar_id is None:
            row = conn.execute(
                f"""
                SELECT {_RADAR_BRIEF_SELECT_COLUMNS}
                FROM radar_briefs
                WHERE source_id = ?
                ORDER BY CASE WHEN status = 'pending' THEN 1 ELSE 0 END ASC,
                         created_at DESC,
                         brief_id DESC
                LIMIT 1
                """,
                (source_id,),
            ).fetchone()
        else:
            row = conn.execute(
                f"""
                SELECT {_RADAR_BRIEF_SELECT_COLUMNS}
                FROM radar_briefs
                WHERE source_id = ? OR radar_id = ?
                ORDER BY CASE WHEN status = 'pending' THEN 1 ELSE 0 END ASC,
                         created_at DESC,
                         brief_id DESC
                LIMIT 1
                """,
                (source_id, radar_id),
            ).fetchone()
        return _row_to_radar_brief(row) if row is not None else None

    @staticmethod
    def prune_older_than(conn: sqlite3.Connection, *, cutoff: datetime) -> int:
        """Delete finalized briefs strictly older than ``cutoff``; never prunes ``pending`` rows (D4/n6)."""  # noqa: E501
        cutoff_iso = format_sqlite_utc(cutoff)
        cursor = conn.execute(
            """
            DELETE FROM radar_briefs
            WHERE status != 'pending'
              AND created_at < ?
            """,
            (cutoff_iso,),
        )
        return cursor.rowcount


class AlertRepository:
    """Transactional CRUD, read-state, cursor pagination, and retention pruning for ``alerts``."""

    @staticmethod
    def insert(conn: sqlite3.Connection, row: AlertRow) -> AlertRow:
        """Insert an ``AlertRow``."""
        conn.execute(
            """
            INSERT INTO alerts (
                alert_id,
                brief_id,
                radar_id,
                source_id,
                run_id,
                severity,
                title,
                body,
                links_json,
                probation_badge,
                read_at,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row.alert_id,
                row.brief_id,
                row.radar_id,
                row.source_id,
                row.run_id,
                row.severity,
                row.title,
                row.body,
                _dumps_json(row.links),
                row.probation_badge,
                format_sqlite_utc(row.read_at) if row.read_at is not None else None,
                format_sqlite_utc(row.created_at),
            ),
        )
        return row

    @staticmethod
    def get(conn: sqlite3.Connection, alert_id: str) -> AlertRow | None:
        """Return an ``AlertRow`` by ``alert_id``, or ``None`` if absent."""
        row = conn.execute(
            f"""
            SELECT {_ALERT_SELECT_COLUMNS}
            FROM alerts
            WHERE alert_id = ?
            """,
            (alert_id,),
        ).fetchone()
        return _row_to_alert(row) if row is not None else None

    @staticmethod
    def latest_incident(
        conn: sqlite3.Connection, source_id: str, *, run_id: str | None
    ) -> AlertRow | None:
        """Return the newest "needs attention" alert (one without a brief) of this run."""
        row = conn.execute(
            """
            SELECT alert_id
            FROM alerts
            WHERE source_id = ? AND brief_id IS NULL AND run_id IS ?
            ORDER BY created_at DESC, alert_id DESC
            LIMIT 1
            """,
            (source_id, run_id),
        ).fetchone()
        return AlertRepository.get(conn, str(row["alert_id"])) if row is not None else None

    @staticmethod
    def list_page(
        conn: sqlite3.Connection,
        *,
        radar_id: str | None = None,
        source_id: str | None = None,
        unread_only: bool = False,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[AlertRow], str | None]:
        """Return a newest-first keyset-paginated slice (``created_at DESC, alert_id DESC``)."""
        if not isinstance(unread_only, bool):
            raise ValueError(f"unread_only must be a bool, got {unread_only!r}")
        validated_limit = _validate_bounded_limit(limit, max_limit=_MAX_PAGE_LIMIT)
        cursor_pair = decode_alert_cursor(cursor) if cursor is not None else None

        conditions: list[str] = []
        params: list[Any] = []
        if radar_id is not None:
            conditions.append("radar_id = ?")
            params.append(radar_id)
        if source_id is not None:
            conditions.append("source_id = ?")
            params.append(source_id)
        if unread_only:
            conditions.append("read_at IS NULL")
        if cursor_pair is not None:
            cursor_dt, cursor_alert_id = cursor_pair
            conditions.append("(created_at, alert_id) < (?, ?)")
            params.extend([format_sqlite_utc(cursor_dt), cursor_alert_id])

        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(validated_limit + 1)

        rows = conn.execute(
            f"""
            SELECT {_ALERT_SELECT_COLUMNS}
            FROM alerts
            {where_sql}
            ORDER BY created_at DESC, alert_id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()

        has_more = len(rows) > validated_limit
        items = [_row_to_alert(row) for row in rows[:validated_limit]]
        next_cursor = (
            encode_alert_cursor(
                created_at=items[-1].created_at,
                alert_id=items[-1].alert_id,
            )
            if has_more and items
            else None
        )
        return items, next_cursor

    @staticmethod
    def count_unread(conn: sqlite3.Connection, *, radar_id: str | None = None) -> int:
        """Count unread alerts globally or scoped to ``radar_id``."""
        if radar_id is None:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM alerts WHERE read_at IS NULL"
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM alerts WHERE radar_id = ? AND read_at IS NULL",
                (radar_id,),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def mark_read(
        conn: sqlite3.Connection,
        alert_id: str,
        *,
        read_at: datetime,
    ) -> AlertRow | None:
        """Idempotently mark ``alert_id`` read; preserves prior ``read_at`` and returns row or ``None``."""  # noqa: E501
        read_at_iso = format_sqlite_utc(read_at)
        conn.execute(
            """
            UPDATE alerts
            SET read_at = ?
            WHERE alert_id = ?
              AND read_at IS NULL
            """,
            (read_at_iso, alert_id),
        )
        return AlertRepository.get(conn, alert_id)

    @staticmethod
    def mark_all_read(
        conn: sqlite3.Connection,
        *,
        read_at: datetime,
        radar_id: str | None = None,
    ) -> int:
        """Mark all unread alerts (globally or within ``radar_id``) as read; return updated count."""  # noqa: E501
        read_at_iso = format_sqlite_utc(read_at)
        if radar_id is None:
            cursor = conn.execute(
                "UPDATE alerts SET read_at = ? WHERE read_at IS NULL",
                (read_at_iso,),
            )
        else:
            cursor = conn.execute(
                "UPDATE alerts SET read_at = ? WHERE radar_id = ? AND read_at IS NULL",
                (read_at_iso, radar_id),
            )
        return cursor.rowcount

    @staticmethod
    def get_probation_badges_by_brief_ids(
        conn: sqlite3.Connection,
        brief_ids: Sequence[str],
    ) -> dict[str, str]:
        """Return ``brief_id -> probation_badge`` for alerts with a non-null badge."""
        unique_ids = list(dict.fromkeys(bid for bid in brief_ids if bid))
        if not unique_ids:
            return {}
        badges: dict[str, str] = {}
        for start in range(0, len(unique_ids), _DELETE_CHUNK_SIZE):
            chunk = unique_ids[start : start + _DELETE_CHUNK_SIZE]
            placeholders = ", ".join("?" for _ in chunk)
            rows = conn.execute(
                f"""
                SELECT brief_id, probation_badge
                FROM alerts
                WHERE brief_id IN ({placeholders})
                  AND probation_badge IS NOT NULL
                ORDER BY created_at DESC, alert_id DESC
                """,
                chunk,
            ).fetchall()
            for row in rows:
                bid = str(row["brief_id"])
                if bid not in badges:
                    badges[bid] = str(row["probation_badge"])
        return badges

    @staticmethod
    def prune_older_than(conn: sqlite3.Connection, *, cutoff: datetime) -> int:
        """Delete alerts strictly older than ``cutoff`` and return the deleted row count (D4/n6)."""
        cutoff_iso = format_sqlite_utc(cutoff)
        cursor = conn.execute(
            "DELETE FROM alerts WHERE created_at < ?",
            (cutoff_iso,),
        )
        return cursor.rowcount


class FeedbackRepository:
    """Transactional upsert, lookup, and cleanup repository for the ``feedback`` table."""

    @staticmethod
    def upsert(
        conn: sqlite3.Connection,
        row: FeedbackRow,
        *,
        preserve_note_when_none: bool = False,
    ) -> FeedbackRow:
        """Upsert feedback on ``(source_id, record_key)``, keeping ``feedback_id`` & ``created_at``.

        When ``preserve_note_when_none=True`` (used by Telegram inline ``👍/👎`` callbacks, M7 C3),
        an incoming ``note=None`` preserves any existing Web feedback note instead of wiping it.
        """
        validated = FeedbackRow.model_validate(row.model_dump())
        note_update_expr = (
            "COALESCE(excluded.note, feedback.note)" if preserve_note_when_none else "excluded.note"
        )
        persisted = conn.execute(
            f"""
            INSERT INTO feedback (
                feedback_id,
                source_id,
                record_key,
                event_id,
                brief_id,
                vote,
                note,
                created_at,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source_id, record_key) DO UPDATE SET
                vote = excluded.vote,
                note = {note_update_expr},
                event_id = COALESCE(excluded.event_id, feedback.event_id),
                brief_id = COALESCE(excluded.brief_id, feedback.brief_id),
                updated_at = CASE
                    WHEN feedback.created_at > excluded.updated_at THEN feedback.created_at
                    ELSE excluded.updated_at
                END
            RETURNING {_FEEDBACK_SELECT_COLUMNS}
            """,
            (
                validated.feedback_id,
                validated.source_id,
                validated.record_key,
                validated.event_id,
                validated.brief_id,
                validated.vote,
                validated.note,
                format_sqlite_utc(validated.created_at),
                format_sqlite_utc(validated.updated_at),
            ),
        ).fetchone()
        if persisted is None:
            raise RuntimeError(
                f"Feedback upsert did not return a persisted row for "
                f"({validated.source_id!r}, {validated.record_key!r})"
            )
        return _row_to_feedback(persisted)

    @staticmethod
    def get(conn: sqlite3.Connection, feedback_id: str) -> FeedbackRow | None:
        """Return a ``FeedbackRow`` by ``feedback_id``, or ``None`` if absent."""
        row = conn.execute(
            f"""
            SELECT {_FEEDBACK_SELECT_COLUMNS}
            FROM feedback
            WHERE feedback_id = ?
            """,
            (feedback_id,),
        ).fetchone()
        return _row_to_feedback(row) if row is not None else None

    @staticmethod
    def get_by_source_and_key(
        conn: sqlite3.Connection,
        source_id: str,
        record_key: str,
    ) -> FeedbackRow | None:
        """Return the ``FeedbackRow`` for ``(source_id, record_key)``, or ``None`` if absent."""
        row = conn.execute(
            f"""
            SELECT {_FEEDBACK_SELECT_COLUMNS}
            FROM feedback
            WHERE source_id = ? AND record_key = ?
            """,
            (source_id, record_key),
        ).fetchone()
        return _row_to_feedback(row) if row is not None else None

    @staticmethod
    def list_for_source(conn: sqlite3.Connection, source_id: str) -> list[FeedbackRow]:
        """Return all feedback rows for ``source_id`` ordered ``updated_at DESC, feedback_id DESC``."""  # noqa: E501
        rows = conn.execute(
            f"""
            SELECT {_FEEDBACK_SELECT_COLUMNS}
            FROM feedback
            WHERE source_id = ?
            ORDER BY updated_at DESC, feedback_id DESC
            """,
            (source_id,),
        ).fetchall()
        return [_row_to_feedback(row) for row in rows]

    @staticmethod
    def list_all(conn: sqlite3.Connection, *, limit: int = 500) -> list[FeedbackRow]:
        """Return persisted feedback rows ordered ``updated_at DESC, feedback_id DESC``."""
        validated_limit = _validate_positive_limit(limit)
        rows = conn.execute(
            f"""
            SELECT {_FEEDBACK_SELECT_COLUMNS}
            FROM feedback
            ORDER BY updated_at DESC, feedback_id DESC
            LIMIT ?
            """,
            (validated_limit,),
        ).fetchall()
        return [_row_to_feedback(row) for row in rows]

    @staticmethod
    def list_filtered(
        conn: sqlite3.Connection,
        *,
        source_id: str | None = None,
        radar_id: str | None = None,
        record_key: str | None = None,
        limit: int = 200,
    ) -> list[FeedbackRow]:
        """Return feedback rows filtered by optional ``source_id``, ``radar_id``, and ``record_key``."""  # noqa: E501
        validated_limit = _validate_bounded_limit(limit, max_limit=500)
        conditions: list[str] = []
        params: list[Any] = []
        from_sql = "FROM feedback f"
        if radar_id is not None:
            from_sql = "FROM feedback f JOIN sources s ON s.source_id = f.source_id"
            conditions.append("s.radar_id = ?")
            params.append(radar_id)
        if source_id is not None:
            conditions.append("f.source_id = ?")
            params.append(source_id)
        if record_key is not None:
            conditions.append("f.record_key = ?")
            params.append(record_key)

        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(validated_limit)
        rows = conn.execute(
            f"""
            SELECT f.feedback_id, f.source_id, f.record_key, f.event_id, f.brief_id,
                   f.vote, f.note, f.created_at, f.updated_at
            {from_sql}
            {where_sql}
            ORDER BY f.updated_at DESC, f.feedback_id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [_row_to_feedback(row) for row in rows]

    @staticmethod
    def list_recent_for_analyst(
        conn: sqlite3.Connection,
        *,
        source_ids: Sequence[str],
        radar_id: str | None = None,
        limit: int = 10,
    ) -> list[tuple[FeedbackRow, dict[str, Any] | None]]:
        """Return up to ``limit`` recent feedback rows + record JSON in scope for Analyst (M7)."""
        validated_limit = _validate_bounded_limit(limit, max_limit=200)
        clean_sources = list(dict.fromkeys(sid for sid in source_ids if sid and sid.strip()))
        conditions: list[str] = []
        params: list[Any] = []
        if clean_sources:
            placeholders = ", ".join("?" for _ in clean_sources)
            conditions.append(f"f.source_id IN ({placeholders})")
            params.extend(clean_sources)
        if radar_id is not None and radar_id.strip():
            conditions.append("s.radar_id = ?")
            params.append(radar_id.strip())
        if not conditions:
            return []

        where_clause = " OR ".join(conditions)
        params.append(validated_limit)
        rows = conn.execute(
            f"""
            SELECT f.feedback_id, f.source_id, f.record_key, f.event_id, f.brief_id,
                   f.vote, f.note, f.created_at, f.updated_at,
                   r.data_json AS record_data_json
            FROM feedback f
            LEFT JOIN sources s ON s.source_id = f.source_id
            LEFT JOIN records r ON r.source_id = f.source_id AND r.record_key = f.record_key
            WHERE ({where_clause})
            ORDER BY f.updated_at DESC, f.feedback_id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        out: list[tuple[FeedbackRow, dict[str, Any] | None]] = []
        for row in rows:
            fb = _row_to_feedback(row)
            raw_json = row["record_data_json"]
            parsed_data: dict[str, Any] | None = None
            if isinstance(raw_json, str) and raw_json:
                try:
                    loaded = json.loads(raw_json)
                    if isinstance(loaded, dict):
                        parsed_data = loaded
                except json.JSONDecodeError:
                    parsed_data = None
            out.append((fb, parsed_data))
        return out

    @staticmethod
    def delete_by_id(conn: sqlite3.Connection, feedback_id: str) -> bool:
        """Delete a single feedback row by ``feedback_id``; return True if deleted."""
        cursor = conn.execute("DELETE FROM feedback WHERE feedback_id = ?", (feedback_id,))
        return cursor.rowcount > 0

    @staticmethod
    def delete_for_source(conn: sqlite3.Connection, source_id: str) -> int:
        """Delete all feedback rows for ``source_id`` and return the deleted count (D5)."""
        cursor = conn.execute("DELETE FROM feedback WHERE source_id = ?", (source_id,))
        return cursor.rowcount

    @staticmethod
    def delete_for_source_keys(
        conn: sqlite3.Connection,
        source_id: str,
        record_keys: Sequence[str],
    ) -> int:
        """Delete feedback rows matching ``(source_id, record_key)`` in bounded chunks (n1)."""
        if isinstance(record_keys, (str, bytes, bytearray)):
            raise TypeError("record_keys must be a sequence of strings, not str or bytes")
        unique_keys = list(dict.fromkeys(record_keys))
        if not unique_keys:
            return 0
        deleted = 0
        for start in range(0, len(unique_keys), _DELETE_CHUNK_SIZE):
            chunk = unique_keys[start : start + _DELETE_CHUNK_SIZE]
            placeholders = ", ".join("?" for _ in chunk)
            cursor = conn.execute(
                f"DELETE FROM feedback WHERE source_id = ? AND record_key IN ({placeholders})",
                [source_id, *chunk],
            )
            deleted += cursor.rowcount
        return deleted


RepairTriggerReason = Literal["extract_error", "empty_drift", "key_drift", "manual"]
RepairAttemptStatus = Literal["running", "succeeded", "failed", "rejected_shadow", "exhausted"]
HealthCanaryOutcome = Literal["confirmed_drift", "empty_ok", "count_ok", "inconclusive"]


class RepairAttemptRow(BaseModel):
    """Persisted representation of a row in the ``repair_attempts`` table (0006)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    run_id: str | None = None
    from_spec_version: int = Field(..., ge=1)
    to_spec_version: int | None = Field(default=None, ge=2)
    trigger_reason: RepairTriggerReason
    attempt_number: int = Field(..., ge=1, le=2)
    status: RepairAttemptStatus
    patch_ops_json: str | None = None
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

    @field_validator("attempt_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("run_id")
    @classmethod
    def _validate_optional_run_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "run_id")
        return value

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
    def _validate_numeric_fields(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> RepairAttemptRow:
        if self.to_spec_version is not None and self.to_spec_version <= self.from_spec_version:
            raise ValueError("to_spec_version must be strictly greater than from_spec_version")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must be greater than or equal to started_at")
        return self


class HealthCanaryCheckRow(BaseModel):
    """Persisted representation of a row in the ``health_canary_checks`` table (0006)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    check_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    spec_version: int = Field(..., ge=1)
    dom_fingerprint: str = Field(..., min_length=1)
    outcome: HealthCanaryOutcome
    extracted_count: int = Field(..., ge=0)
    estimated_count: int | None = Field(default=None, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    checked_at: UtcDatetime

    @field_validator("check_id", "source_id", "dom_fingerprint")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator(
        "spec_version",
        "extracted_count",
        "estimated_count",
        "llm_calls",
        "total_tokens",
        mode="before",
    )
    @classmethod
    def _validate_numeric_fields(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


def _row_to_repair_attempt(row: sqlite3.Row) -> RepairAttemptRow:
    run_id_raw = row["run_id"]
    to_ver_raw = row["to_spec_version"]
    patch_raw = row["patch_ops_json"]
    overlap_raw = row["shadow_overlap_score"]
    fill_raw = row["shadow_fill_rate"]
    rec_cnt_raw = row["shadow_record_count"]
    model_raw = row["model"]
    detail_raw = row["detail"]
    dur_raw = row["duration_ms"]
    fin_raw = row["finished_at"]
    return RepairAttemptRow(
        attempt_id=str(row["attempt_id"]),
        source_id=str(row["source_id"]),
        run_id=str(run_id_raw) if run_id_raw is not None else None,
        from_spec_version=int(row["from_spec_version"]),
        to_spec_version=int(to_ver_raw) if to_ver_raw is not None else None,
        trigger_reason=cast(RepairTriggerReason, str(row["trigger_reason"])),
        attempt_number=int(row["attempt_number"]),
        status=cast(RepairAttemptStatus, str(row["status"])),
        patch_ops_json=str(patch_raw) if patch_raw is not None else None,
        shadow_overlap_score=float(overlap_raw) if overlap_raw is not None else None,
        shadow_fill_rate=float(fill_raw) if fill_raw is not None else None,
        shadow_record_count=int(rec_cnt_raw) if rec_cnt_raw is not None else None,
        model=str(model_raw) if model_raw is not None else None,
        detail=str(detail_raw) if detail_raw is not None else None,
        llm_calls=int(row["llm_calls"]),
        total_tokens=int(row["total_tokens"]),
        duration_ms=float(dur_raw) if dur_raw is not None else None,
        started_at=parse_sqlite_utc(str(row["started_at"])),
        finished_at=parse_sqlite_utc(str(fin_raw)) if fin_raw is not None else None,
    )


def _row_to_health_canary_check(row: sqlite3.Row) -> HealthCanaryCheckRow:
    est_raw = row["estimated_count"]
    return HealthCanaryCheckRow(
        check_id=str(row["check_id"]),
        source_id=str(row["source_id"]),
        spec_version=int(row["spec_version"]),
        dom_fingerprint=str(row["dom_fingerprint"]),
        outcome=cast(HealthCanaryOutcome, str(row["outcome"])),
        extracted_count=int(row["extracted_count"]),
        estimated_count=int(est_raw) if est_raw is not None else None,
        llm_calls=int(row["llm_calls"]),
        total_tokens=int(row["total_tokens"]),
        checked_at=parse_sqlite_utc(str(row["checked_at"])),
    )


class RepairAttemptRepository:
    """Transactional CRUD repository for ``repair_attempts`` (C3, C5, D6, m1)."""

    @staticmethod
    def insert(conn: sqlite3.Connection, attempt: RepairAttemptRow) -> RepairAttemptRow:
        """Insert a new repair attempt row (enforces ``ux_repair_attempts_single_running``)."""
        validated = RepairAttemptRow.model_validate(attempt.model_dump())
        conn.execute(
            """
            INSERT INTO repair_attempts (
                attempt_id,
                source_id,
                run_id,
                from_spec_version,
                to_spec_version,
                trigger_reason,
                attempt_number,
                status,
                patch_ops_json,
                shadow_overlap_score,
                shadow_fill_rate,
                shadow_record_count,
                model,
                detail,
                llm_calls,
                total_tokens,
                duration_ms,
                started_at,
                finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                validated.attempt_id,
                validated.source_id,
                validated.run_id,
                validated.from_spec_version,
                validated.to_spec_version,
                validated.trigger_reason,
                validated.attempt_number,
                validated.status,
                validated.patch_ops_json,
                validated.shadow_overlap_score,
                validated.shadow_fill_rate,
                validated.shadow_record_count,
                validated.model,
                validated.detail,
                validated.llm_calls,
                validated.total_tokens,
                validated.duration_ms,
                format_sqlite_utc(validated.started_at),
                (
                    format_sqlite_utc(validated.finished_at)
                    if validated.finished_at is not None
                    else None
                ),
            ),
        )
        return validated

    @staticmethod
    def get(conn: sqlite3.Connection, attempt_id: str) -> RepairAttemptRow | None:
        """Return a repair attempt by ``attempt_id``, or ``None`` if not found."""
        row = conn.execute(
            f"""
            SELECT {_REPAIR_ATTEMPT_SELECT_COLUMNS}
            FROM repair_attempts
            WHERE attempt_id = ?
            """,
            (attempt_id,),
        ).fetchone()
        return _row_to_repair_attempt(row) if row is not None else None

    @staticmethod
    def update(conn: sqlite3.Connection, attempt: RepairAttemptRow) -> RepairAttemptRow:
        """Update an existing repair attempt row; raises ``LookupError`` if missing."""
        validated = RepairAttemptRow.model_validate(attempt.model_dump())
        cursor = conn.execute(
            """
            UPDATE repair_attempts
            SET to_spec_version = ?,
                status = ?,
                patch_ops_json = ?,
                shadow_overlap_score = ?,
                shadow_fill_rate = ?,
                shadow_record_count = ?,
                model = ?,
                detail = ?,
                llm_calls = ?,
                total_tokens = ?,
                duration_ms = ?,
                finished_at = ?
            WHERE attempt_id = ?
            """,
            (
                validated.to_spec_version,
                validated.status,
                validated.patch_ops_json,
                validated.shadow_overlap_score,
                validated.shadow_fill_rate,
                validated.shadow_record_count,
                validated.model,
                validated.detail,
                validated.llm_calls,
                validated.total_tokens,
                validated.duration_ms,
                (
                    format_sqlite_utc(validated.finished_at)
                    if validated.finished_at is not None
                    else None
                ),
                validated.attempt_id,
            ),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"RepairAttempt not found: {validated.attempt_id}")
        return validated

    @staticmethod
    def get_running_for_source(
        conn: sqlite3.Connection,
        source_id: str,
    ) -> RepairAttemptRow | None:
        """Return the active ``status='running'`` repair attempt for ``source_id``, if any."""
        row = conn.execute(
            f"""
            SELECT {_REPAIR_ATTEMPT_SELECT_COLUMNS}
            FROM repair_attempts
            WHERE source_id = ?
              AND status = 'running'
            LIMIT 1
            """,
            (source_id,),
        ).fetchone()
        return _row_to_repair_attempt(row) if row is not None else None

    @staticmethod
    def has_running(conn: sqlite3.Connection, source_id: str) -> bool:
        """Return True iff ``source_id`` has an active ``status='running'`` repair attempt."""
        return RepairAttemptRepository.get_running_for_source(conn, source_id) is not None

    @staticmethod
    def latest_for_source(
        conn: sqlite3.Connection,
        source_id: str,
    ) -> RepairAttemptRow | None:
        """Return the most recent repair attempt for ``source_id``, or ``None``."""
        row = conn.execute(
            f"""
            SELECT {_REPAIR_ATTEMPT_SELECT_COLUMNS}
            FROM repair_attempts
            WHERE source_id = ?
            ORDER BY started_at DESC, attempt_id DESC
            LIMIT 1
            """,
            (source_id,),
        ).fetchone()
        return _row_to_repair_attempt(row) if row is not None else None

    @staticmethod
    def list_for_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        limit: int = 20,
    ) -> list[RepairAttemptRow]:
        """List recent repair attempts for ``source_id`` newest-first."""
        validated_limit = _validate_bounded_limit(limit)
        rows = conn.execute(
            f"""
            SELECT {_REPAIR_ATTEMPT_SELECT_COLUMNS}
            FROM repair_attempts
            WHERE source_id = ?
            ORDER BY started_at DESC, attempt_id DESC
            LIMIT ?
            """,
            (source_id, validated_limit),
        ).fetchall()
        return [_row_to_repair_attempt(row) for row in rows]

    @staticmethod
    def count_for_day(
        conn: sqlite3.Connection,
        *,
        source_id: str,
        day_utc: str,
    ) -> int:
        """Count total repair attempts started for ``source_id`` on ``day_utc`` (C3/C4)."""
        _require_non_blank(source_id, "source_id")
        day_start_iso, next_day_start_iso = _parse_utc_day_bounds(day_utc)
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM repair_attempts
            WHERE source_id = ?
              AND started_at >= ?
              AND started_at < ?
            """,
            (source_id, day_start_iso, next_day_start_iso),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def fail_orphaned_running(
        conn: sqlite3.Connection,
        *,
        finished_at: datetime,
        detail: str = "interrupted_by_shutdown",
    ) -> list[RepairAttemptRow]:
        """Mark all orphaned ``status='running'`` repair attempts as ``failed`` (m1)."""
        finished_utc = validate_utc_datetime(finished_at)
        _require_non_blank(detail, "detail")
        rows = conn.execute(
            f"""
            SELECT {_REPAIR_ATTEMPT_SELECT_COLUMNS}
            FROM repair_attempts
            WHERE status = 'running'
            ORDER BY started_at ASC, attempt_id ASC
            """
        ).fetchall()
        if not rows:
            return []
        updated_rows: list[RepairAttemptRow] = []
        for raw in rows:
            existing = _row_to_repair_attempt(raw)
            effective_finished = max(finished_utc, existing.started_at)
            updated = existing.model_copy(
                update={
                    "status": "failed",
                    "detail": detail,
                    "finished_at": effective_finished,
                }
            )
            RepairAttemptRepository.update(conn, updated)
            updated_rows.append(updated)
        return updated_rows


class HealthCanaryCheckRepository:
    """Transactional CRUD repository for ``health_canary_checks`` (C2, n5)."""

    @staticmethod
    def insert(conn: sqlite3.Connection, check: HealthCanaryCheckRow) -> HealthCanaryCheckRow:
        """Insert a persisted Health Canary evaluation row."""
        validated = HealthCanaryCheckRow.model_validate(check.model_dump())
        conn.execute(
            """
            INSERT INTO health_canary_checks (
                check_id,
                source_id,
                spec_version,
                dom_fingerprint,
                outcome,
                extracted_count,
                estimated_count,
                llm_calls,
                total_tokens,
                checked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                validated.check_id,
                validated.source_id,
                validated.spec_version,
                validated.dom_fingerprint,
                validated.outcome,
                validated.extracted_count,
                validated.estimated_count,
                validated.llm_calls,
                validated.total_tokens,
                format_sqlite_utc(validated.checked_at),
            ),
        )
        return validated

    @staticmethod
    def latest_cached_positive(
        conn: sqlite3.Connection,
        *,
        source_id: str,
        spec_version: int,
        dom_fingerprint: str,
        since: datetime,
    ) -> HealthCanaryCheckRow | None:
        """Return newest ``empty_ok``/``count_ok`` row matching fingerprint at/after ``since``."""
        _require_non_blank(source_id, "source_id")
        validated_version = _validate_positive_int(spec_version, "spec_version")
        _require_non_blank(dom_fingerprint, "dom_fingerprint")
        since_iso = format_sqlite_utc(since)
        row = conn.execute(
            f"""
            SELECT {_HEALTH_CANARY_SELECT_COLUMNS}
            FROM health_canary_checks
            WHERE source_id = ?
              AND spec_version = ?
              AND dom_fingerprint = ?
              AND outcome IN ('empty_ok', 'count_ok')
              AND checked_at >= ?
            ORDER BY checked_at DESC, check_id DESC
            LIMIT 1
            """,
            (source_id, validated_version, dom_fingerprint, since_iso),
        ).fetchone()
        return _row_to_health_canary_check(row) if row is not None else None

    @staticmethod
    def count_llm_calls_for_day(
        conn: sqlite3.Connection,
        *,
        source_id: str,
        day_utc: str,
    ) -> int:
        """Count Health Canary rows that invoked an LLM (``llm_calls > 0``) on ``day_utc``."""
        _require_non_blank(source_id, "source_id")
        day_start_iso, next_day_start_iso = _parse_utc_day_bounds(day_utc)
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM health_canary_checks
            WHERE source_id = ?
              AND llm_calls > 0
              AND checked_at >= ?
              AND checked_at < ?
            """,
            (source_id, day_start_iso, next_day_start_iso),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def latest_for_day(
        conn: sqlite3.Connection,
        *,
        source_id: str,
        spec_version: int,
        day_utc: str,
    ) -> HealthCanaryCheckRow | None:
        """Return the newest same-UTC-day Health Canary check for ``(source_id, spec_version)``."""
        _require_non_blank(source_id, "source_id")
        validated_version = _validate_positive_int(spec_version, "spec_version")
        day_start_iso, next_day_start_iso = _parse_utc_day_bounds(day_utc)
        row = conn.execute(
            f"""
            SELECT {_HEALTH_CANARY_SELECT_COLUMNS}
            FROM health_canary_checks
            WHERE source_id = ?
              AND spec_version = ?
              AND checked_at >= ?
              AND checked_at < ?
            ORDER BY checked_at DESC, check_id DESC
            LIMIT 1
            """,
            (source_id, validated_version, day_start_iso, next_day_start_iso),
        ).fetchone()
        return _row_to_health_canary_check(row) if row is not None else None


class RunEventRow(BaseModel):
    """Persisted, redacted X-Ray event row written atomically inside committing txns (M5 S5)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str
    source_id: str | None = None
    radar_id: str | None = None
    run_id: str | None = None
    event_type: str
    payload: dict[str, Any]
    created_at: UtcDatetime

    @model_validator(mode="after")
    def _validate_target_scope(self) -> RunEventRow:
        _require_non_blank(self.event_id, "event_id")
        _require_non_blank(self.event_type, "event_type")
        if self.source_id is None and self.radar_id is None:
            raise ValueError("RunEventRow requires at least one of source_id or radar_id")
        if self.source_id is not None:
            _require_non_blank(self.source_id, "source_id")
        if self.radar_id is not None:
            _require_non_blank(self.radar_id, "radar_id")
        if self.run_id is not None:
            _require_non_blank(self.run_id, "run_id")
        return self


class RunEventPage(BaseModel):
    """Cursor-paginated slice of ``run_events``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[RunEventRow]
    next_cursor: str | None = None


def _row_to_run_event(row: sqlite3.Row) -> RunEventRow:
    parsed_payload = json.loads(str(row["payload_json"]))
    payload_dict: dict[str, Any] = (
        cast(dict[str, Any], parsed_payload) if isinstance(parsed_payload, dict) else {}
    )
    return RunEventRow(
        event_id=str(row["event_id"]),
        source_id=str(row["source_id"]) if row["source_id"] is not None else None,
        radar_id=str(row["radar_id"]) if row["radar_id"] is not None else None,
        run_id=str(row["run_id"]) if row["run_id"] is not None else None,
        event_type=str(row["event_type"]),
        payload=payload_dict,
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


class RunEventRepository:
    """Transactional CRUD and retention repository for ``run_events`` (M5 S5/C6)."""

    @staticmethod
    def insert(
        conn: sqlite3.Connection,
        *,
        event_id: str,
        event_type: str,
        payload: dict[str, Any],
        created_at: datetime,
        source_id: str | None = None,
        radar_id: str | None = None,
        run_id: str | None = None,
        secrets: Sequence[str] = (),
    ) -> RunEventRow:
        """Persist a redacted, UTF-8 byte-capped X-Ray event inside the active transaction."""
        created_utc = validate_utc_datetime(created_at)
        capped_json, capped_dict = redact_and_cap_json_payload(
            payload,
            max_bytes=RUN_EVENT_PAYLOAD_MAX_BYTES,
            secrets=secrets,
        )
        row_model = RunEventRow(
            event_id=event_id,
            source_id=source_id,
            radar_id=radar_id,
            run_id=run_id,
            event_type=event_type,
            payload=capped_dict,
            created_at=created_utc,
        )
        conn.execute(
            """
            INSERT INTO run_events (
                event_id,
                source_id,
                radar_id,
                run_id,
                event_type,
                payload_json,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row_model.event_id,
                row_model.source_id,
                row_model.radar_id,
                row_model.run_id,
                row_model.event_type,
                capped_json,
                format_sqlite_utc(row_model.created_at),
            ),
        )
        return row_model

    @staticmethod
    def list_for_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
        after_event_id: str | None = None,
        event_type: str | None = None,
    ) -> RunEventPage:
        """List ``run_events`` for ``source_id`` newest-first with cursor or ``after_event_id``."""
        _require_non_blank(source_id, "source_id")
        validated_limit = _validate_positive_limit(limit)
        if cursor is not None and after_event_id is not None:
            raise InvalidCursorError("Cannot combine 'cursor' and 'after_event_id' parameters")

        clauses: list[str] = ["source_id = ?"]
        params: list[Any] = [source_id]
        if event_type is not None:
            _require_non_blank(event_type, "event_type")
            clauses.append("event_type = ?")
            params.append(event_type)

        if after_event_id is not None:
            _require_non_blank(after_event_id, "after_event_id")
            clauses.append("event_id > ?")
            params.append(after_event_id)
            where_sql = " AND ".join(clauses)
            rows = conn.execute(
                f"""
                SELECT event_id, source_id, radar_id, run_id, event_type, payload_json, created_at
                FROM run_events
                WHERE {where_sql}
                ORDER BY event_id DESC
                LIMIT ?
                """,
                (*params, validated_limit),
            ).fetchall()
            return RunEventPage(items=[_row_to_run_event(row) for row in rows], next_cursor=None)

        if cursor is not None:
            cursor_event_id = decode_run_event_cursor(cursor)
            clauses.append("event_id < ?")
            params.append(cursor_event_id)

        where_sql = " AND ".join(clauses)
        rows = conn.execute(
            f"""
            SELECT event_id, source_id, radar_id, run_id, event_type, payload_json, created_at
            FROM run_events
            WHERE {where_sql}
            ORDER BY event_id DESC
            LIMIT ?
            """,
            (*params, validated_limit + 1),
        ).fetchall()
        has_more = len(rows) > validated_limit
        page_rows = rows[:validated_limit]
        items = [_row_to_run_event(row) for row in page_rows]
        next_cursor = (
            encode_run_event_cursor(event_id=items[-1].event_id) if has_more and items else None
        )
        return RunEventPage(items=items, next_cursor=next_cursor)

    @staticmethod
    def list_for_run(
        conn: sqlite3.Connection,
        run_id: str,
        *,
        limit: int = 200,
    ) -> list[RunEventRow]:
        """Return persisted events for ``run_id`` ordered chronologically (``event_id ASC``)."""
        _require_non_blank(run_id, "run_id")
        validated_limit = _validate_positive_limit(limit)
        rows = conn.execute(
            """
            SELECT event_id, source_id, radar_id, run_id, event_type, payload_json, created_at
            FROM run_events
            WHERE run_id = ?
            ORDER BY event_id ASC
            LIMIT ?
            """,
            (run_id, validated_limit),
        ).fetchall()
        return [_row_to_run_event(row) for row in rows]

    @staticmethod
    def list_for_radar(
        conn: sqlite3.Connection,
        radar_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> RunEventPage:
        """Return persisted events for ``radar_id`` ordered newest-first."""
        _require_non_blank(radar_id, "radar_id")
        validated_limit = _validate_positive_limit(limit)
        clauses: list[str] = ["radar_id = ?"]
        params: list[Any] = [radar_id]
        if cursor is not None:
            clauses.append("event_id < ?")
            params.append(decode_run_event_cursor(cursor))
        where_sql = " AND ".join(clauses)
        rows = conn.execute(
            f"""
            SELECT event_id, source_id, radar_id, run_id, event_type, payload_json, created_at
            FROM run_events
            WHERE {where_sql}
            ORDER BY event_id DESC
            LIMIT ?
            """,
            (*params, validated_limit + 1),
        ).fetchall()
        has_more = len(rows) > validated_limit
        items = [_row_to_run_event(row) for row in rows[:validated_limit]]
        next_cursor = (
            encode_run_event_cursor(event_id=items[-1].event_id) if has_more and items else None
        )
        return RunEventPage(items=items, next_cursor=next_cursor)

    @staticmethod
    def prune_older_than(conn: sqlite3.Connection, *, cutoff: datetime) -> int:
        """Delete ``run_events`` older than ``cutoff`` UTC (90-day startup retention)."""
        cutoff_iso = format_sqlite_utc(validate_utc_datetime(cutoff))
        cursor = conn.execute("DELETE FROM run_events WHERE created_at < ?", (cutoff_iso,))
        return int(cursor.rowcount)


class AuditLogRow(BaseModel):
    """Redacted mutation audit entry preserved across resource deletion (M5 S5/m3)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audit_id: str
    actor: AuditActor
    action: str
    resource_type: str
    resource_id: str
    detail: dict[str, Any]
    created_at: UtcDatetime

    @model_validator(mode="after")
    def _validate_required_fields(self) -> AuditLogRow:
        _require_non_blank(self.audit_id, "audit_id")
        _require_non_blank(self.action, "action")
        _require_non_blank(self.resource_type, "resource_type")
        _require_non_blank(self.resource_id, "resource_id")
        return self


def _row_to_audit_log(row: sqlite3.Row) -> AuditLogRow:
    parsed_detail = json.loads(str(row["detail_json"]))
    detail_dict: dict[str, Any] = (
        cast(dict[str, Any], parsed_detail) if isinstance(parsed_detail, dict) else {}
    )
    raw_actor = str(row["actor"])
    actor: AuditActor = (
        "user" if raw_actor == "user" else ("agent" if raw_actor == "agent" else "system")
    )
    return AuditLogRow(
        audit_id=str(row["audit_id"]),
        actor=actor,
        action=str(row["action"]),
        resource_type=str(row["resource_type"]),
        resource_id=str(row["resource_id"]),
        detail=detail_dict,
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


class AuditLogRepository:
    """Transactional repository for redacted ``audit_log`` entries (M5 S5/m3)."""

    @staticmethod
    def insert(
        conn: sqlite3.Connection,
        *,
        actor: AuditActor,
        action: str,
        resource_type: str,
        resource_id: str,
        detail: dict[str, Any],
        audit_id: str | None = None,
        created_at: datetime | None = None,
        secrets: Sequence[str] = (),
    ) -> AuditLogRow:
        """Persist a redacted, UTF-8 byte-capped audit entry inside the active transaction."""
        ts = validate_utc_datetime(created_at if created_at is not None else datetime.now(UTC))
        resolved_audit_id = (
            audit_id if audit_id is not None else f"aud_{new_ulid(int(ts.timestamp() * 1000))}"
        )
        capped_json, capped_dict = redact_and_cap_json_payload(
            detail,
            max_bytes=AUDIT_LOG_DETAIL_MAX_BYTES,
            secrets=secrets,
        )
        row_model = AuditLogRow(
            audit_id=resolved_audit_id,
            actor=actor,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            detail=capped_dict,
            created_at=ts,
        )
        conn.execute(
            """
            INSERT INTO audit_log (
                audit_id,
                actor,
                action,
                resource_type,
                resource_id,
                detail_json,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row_model.audit_id,
                row_model.actor,
                row_model.action,
                row_model.resource_type,
                row_model.resource_id,
                capped_json,
                format_sqlite_utc(row_model.created_at),
            ),
        )
        return row_model

    @staticmethod
    def list_recent(
        conn: sqlite3.Connection,
        *,
        limit: int = 50,
        resource_type: str | None = None,
        resource_id: str | None = None,
    ) -> list[AuditLogRow]:
        """List recent audit entries ordered newest-first."""
        validated_limit = _validate_positive_limit(limit)
        clauses: list[str] = []
        params: list[Any] = []
        if resource_type is not None:
            _require_non_blank(resource_type, "resource_type")
            clauses.append("resource_type = ?")
            params.append(resource_type)
        if resource_id is not None:
            _require_non_blank(resource_id, "resource_id")
            clauses.append("resource_id = ?")
            params.append(resource_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT audit_id, actor, action, resource_type, resource_id, detail_json, created_at
            FROM audit_log
            {where_sql}
            ORDER BY created_at DESC, audit_id DESC
            LIMIT ?
            """,
            (*params, validated_limit),
        ).fetchall()
        return [_row_to_audit_log(row) for row in rows]

    @staticmethod
    def prune_older_than(conn: sqlite3.Connection, *, cutoff: datetime) -> int:
        """Delete ``audit_log`` rows older than ``cutoff`` UTC (90-day startup retention)."""
        cutoff_iso = format_sqlite_utc(validate_utc_datetime(cutoff))
        cursor = conn.execute("DELETE FROM audit_log WHERE created_at < ?", (cutoff_iso,))
        return int(cursor.rowcount)


class AppSettingsRepository:
    """Transactional key/value repository for ``app_settings`` (M5 S8 ``ui_locale``)."""

    @staticmethod
    def get(conn: sqlite3.Connection, key: str) -> str | None:
        """Return stored string value for ``key``, or ``None`` if absent."""
        _require_non_blank(key, "key")
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else None

    @staticmethod
    def set(
        conn: sqlite3.Connection,
        key: str,
        value: str,
        *,
        updated_at: datetime | None = None,
    ) -> None:
        """Insert or update ``key`` in ``app_settings``."""
        _require_non_blank(key, "key")
        ts = validate_utc_datetime(updated_at if updated_at is not None else datetime.now(UTC))
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, format_sqlite_utc(ts)),
        )

    @staticmethod
    def get_ui_locale(conn: sqlite3.Connection) -> AppLocale:
        """Return persisted UI/Analyst locale (``'tr'`` or ``'en'``; defaults to ``'tr'``)."""
        raw = AppSettingsRepository.get(conn, UI_LOCALE_SETTING_KEY)
        if raw == "en":
            return "en"
        return DEFAULT_UI_LOCALE

    @staticmethod
    def set_ui_locale(
        conn: sqlite3.Connection,
        locale: AppLocale,
        *,
        updated_at: datetime | None = None,
    ) -> AppLocale:
        """Persist strictly validated ``'tr'`` or ``'en'`` UI/Analyst locale."""
        if locale not in ("tr", "en"):
            raise ValueError(f"Unsupported ui_locale {locale!r}; expected 'tr' or 'en'")
        AppSettingsRepository.set(conn, UI_LOCALE_SETTING_KEY, locale, updated_at=updated_at)
        return locale

    @staticmethod
    def get_summarize_changes(conn: sqlite3.Connection) -> bool:
        """Return whether the Analyst may call a model for change summaries (default: yes)."""
        return AppSettingsRepository.get(conn, SUMMARIZE_CHANGES_SETTING_KEY) != "off"

    @staticmethod
    def set_summarize_changes(
        conn: sqlite3.Connection,
        enabled: bool,
        *,
        updated_at: datetime | None = None,
    ) -> bool:
        """Persist whether change summaries may use a model."""
        AppSettingsRepository.set(
            conn, SUMMARIZE_CHANGES_SETTING_KEY, "on" if enabled else "off", updated_at=updated_at
        )
        return enabled


class McpServerNameConflictError(Exception):
    """Raised when an ``mcp_servers`` insert/update violates ``UNIQUE (name)``."""


class McpServerRow(BaseModel):
    """Persisted row in ``mcp_servers`` (M6a)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    server_id: str
    name: str
    transport: str = "streamable_http"
    endpoint_url: str
    auth_secret_name: str | None = None
    auth_header_name: str = "Authorization"
    auth_prefix: str = ""
    enabled: bool = True
    timeout_s: float = 15.0
    discovered_tools_json: str = "[]"
    tool_policies_json: str = "{}"
    last_discovered_at: UtcDatetime | None = None
    last_error: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @model_validator(mode="after")
    def _validate_row(self) -> McpServerRow:
        _require_non_blank(self.server_id, "server_id")
        _require_non_blank(self.name, "name")
        _require_non_blank(self.transport, "transport")
        _require_non_blank(self.endpoint_url, "endpoint_url")
        _require_non_blank(self.auth_header_name, "auth_header_name")
        if self.auth_secret_name is not None:
            _require_non_blank(self.auth_secret_name, "auth_secret_name")
        if (
            isinstance(self.timeout_s, bool)
            or not math.isfinite(self.timeout_s)
            or self.timeout_s < 1.0
            or self.timeout_s > 60.0
        ):
            raise ValueError("timeout_s must be finite and within [1.0, 60.0]")
        if len(self.discovered_tools_json.encode("utf-8")) > MCP_SERVER_DISCOVERED_TOOLS_MAX_BYTES:
            raise ValueError(
                f"discovered_tools_json exceeds {MCP_SERVER_DISCOVERED_TOOLS_MAX_BYTES} bytes"
            )
        if self.last_error is not None and len(self.last_error) > MCP_SERVER_LAST_ERROR_MAX_CHARS:
            raise ValueError(f"last_error exceeds {MCP_SERVER_LAST_ERROR_MAX_CHARS} characters")
        return self


_MCP_SERVER_SELECT_COLUMNS: str = (
    "server_id, name, transport, endpoint_url, auth_secret_name, auth_header_name, "
    "auth_prefix, enabled, timeout_s, discovered_tools_json, tool_policies_json, "
    "last_discovered_at, last_error, created_at, updated_at"
)


def _row_to_mcp_server(row: sqlite3.Row) -> McpServerRow:
    return McpServerRow(
        server_id=str(row["server_id"]),
        name=str(row["name"]),
        transport=str(row["transport"]),
        endpoint_url=str(row["endpoint_url"]),
        auth_secret_name=(
            str(row["auth_secret_name"]) if row["auth_secret_name"] is not None else None
        ),
        auth_header_name=str(row["auth_header_name"]),
        auth_prefix=str(row["auth_prefix"]),
        enabled=bool(int(row["enabled"])),
        timeout_s=float(row["timeout_s"]),
        discovered_tools_json=str(row["discovered_tools_json"]),
        tool_policies_json=str(row["tool_policies_json"]),
        last_discovered_at=(
            parse_sqlite_utc(str(row["last_discovered_at"]))
            if row["last_discovered_at"] is not None
            else None
        ),
        last_error=str(row["last_error"]) if row["last_error"] is not None else None,
        created_at=parse_sqlite_utc(str(row["created_at"])),
        updated_at=parse_sqlite_utc(str(row["updated_at"])),
    )


class McpServerRepository:
    """Transactional CRUD repository for ``mcp_servers`` (M6a)."""

    @staticmethod
    def create(conn: sqlite3.Connection, server: McpServerRow) -> McpServerRow:
        """Insert a new MCP server row; raises ``McpServerNameConflictError`` on name conflict."""
        validated = McpServerRow.model_validate(server.model_dump())
        try:
            conn.execute(
                """
                INSERT INTO mcp_servers (
                    server_id,
                    name,
                    transport,
                    endpoint_url,
                    auth_secret_name,
                    auth_header_name,
                    auth_prefix,
                    enabled,
                    timeout_s,
                    discovered_tools_json,
                    tool_policies_json,
                    last_discovered_at,
                    last_error,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    validated.server_id,
                    validated.name,
                    validated.transport,
                    validated.endpoint_url,
                    validated.auth_secret_name,
                    validated.auth_header_name,
                    validated.auth_prefix,
                    1 if validated.enabled else 0,
                    validated.timeout_s,
                    validated.discovered_tools_json,
                    validated.tool_policies_json,
                    (
                        format_sqlite_utc(validated.last_discovered_at)
                        if validated.last_discovered_at is not None
                        else None
                    ),
                    validated.last_error,
                    format_sqlite_utc(validated.created_at),
                    format_sqlite_utc(validated.updated_at),
                ),
            )
        except sqlite3.IntegrityError as exc:
            if "mcp_servers.name" in str(
                exc
            ) or "UNIQUE constraint failed: mcp_servers.name" in str(exc):
                raise McpServerNameConflictError(
                    f"MCP server name {validated.name!r} already exists"
                ) from exc
            raise
        return validated

    @staticmethod
    def get(conn: sqlite3.Connection, server_id: str) -> McpServerRow | None:
        """Return ``McpServerRow`` for ``server_id``, or ``None`` if absent."""
        _require_non_blank(server_id, "server_id")
        row = conn.execute(
            f"SELECT {_MCP_SERVER_SELECT_COLUMNS} FROM mcp_servers WHERE server_id = ?",
            (server_id,),
        ).fetchone()
        return _row_to_mcp_server(row) if row is not None else None

    @staticmethod
    def get_by_name(conn: sqlite3.Connection, name: str) -> McpServerRow | None:
        """Return ``McpServerRow`` matching exact ``name``, or ``None``."""
        _require_non_blank(name, "name")
        row = conn.execute(
            f"SELECT {_MCP_SERVER_SELECT_COLUMNS} FROM mcp_servers WHERE name = ?",
            (name,),
        ).fetchone()
        return _row_to_mcp_server(row) if row is not None else None

    @staticmethod
    def list_all(conn: sqlite3.Connection) -> list[McpServerRow]:
        """List all registered MCP servers ordered by ``name ASC, server_id ASC``."""
        rows = conn.execute(
            f"SELECT {_MCP_SERVER_SELECT_COLUMNS} FROM mcp_servers ORDER BY name ASC, server_id ASC"
        ).fetchall()
        return [_row_to_mcp_server(row) for row in rows]

    @staticmethod
    def update(conn: sqlite3.Connection, server: McpServerRow) -> McpServerRow:
        """Update an existing MCP server row; raises ``LookupError`` if missing."""
        validated = McpServerRow.model_validate(server.model_dump())
        try:
            cursor = conn.execute(
                """
                UPDATE mcp_servers
                SET name = ?,
                    transport = ?,
                    endpoint_url = ?,
                    auth_secret_name = ?,
                    auth_header_name = ?,
                    auth_prefix = ?,
                    enabled = ?,
                    timeout_s = ?,
                    discovered_tools_json = ?,
                    tool_policies_json = ?,
                    last_discovered_at = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE server_id = ?
                """,
                (
                    validated.name,
                    validated.transport,
                    validated.endpoint_url,
                    validated.auth_secret_name,
                    validated.auth_header_name,
                    validated.auth_prefix,
                    1 if validated.enabled else 0,
                    validated.timeout_s,
                    validated.discovered_tools_json,
                    validated.tool_policies_json,
                    (
                        format_sqlite_utc(validated.last_discovered_at)
                        if validated.last_discovered_at is not None
                        else None
                    ),
                    validated.last_error,
                    format_sqlite_utc(validated.updated_at),
                    validated.server_id,
                ),
            )
        except sqlite3.IntegrityError as exc:
            if "mcp_servers.name" in str(
                exc
            ) or "UNIQUE constraint failed: mcp_servers.name" in str(exc):
                raise McpServerNameConflictError(
                    f"MCP server name {validated.name!r} already exists"
                ) from exc
            raise
        if cursor.rowcount == 0:
            raise LookupError(f"McpServer not found: {validated.server_id}")
        return validated

    @staticmethod
    def delete(conn: sqlite3.Connection, server_id: str) -> bool:
        """Delete an MCP server row (cascades ``mcp_tool_calls``); returns True if deleted."""
        _require_non_blank(server_id, "server_id")
        cursor = conn.execute("DELETE FROM mcp_servers WHERE server_id = ?", (server_id,))
        return int(cursor.rowcount) > 0


class McpToolCallRow(BaseModel):
    """Persisted bounded, redacted MCP tool call record in ``mcp_tool_calls`` (M6a)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    call_id: str
    server_id: str
    tool_name: str
    invocation_kind: McpToolInvocationKind
    args_json: str = "{}"
    status: McpToolCallStatus
    result_preview: str | None = None
    error_message: str | None = None
    duration_ms: int = 0
    created_at: UtcDatetime

    @model_validator(mode="after")
    def _validate_row(self) -> McpToolCallRow:
        _require_non_blank(self.call_id, "call_id")
        _require_non_blank(self.server_id, "server_id")
        _require_non_blank(self.tool_name, "tool_name")
        if isinstance(self.duration_ms, bool) or self.duration_ms < 0:
            raise ValueError("duration_ms must be a non-negative integer")
        if len(self.args_json.encode("utf-8")) > MCP_TOOL_CALL_ARGS_MAX_BYTES:
            raise ValueError(f"args_json exceeds {MCP_TOOL_CALL_ARGS_MAX_BYTES} UTF-8 bytes")
        if (
            self.result_preview is not None
            and len(self.result_preview.encode("utf-8")) > MCP_TOOL_CALL_RESULT_MAX_BYTES
        ):
            raise ValueError(f"result_preview exceeds {MCP_TOOL_CALL_RESULT_MAX_BYTES} UTF-8 bytes")
        if (
            self.error_message is not None
            and len(self.error_message.encode("utf-8")) > MCP_TOOL_CALL_ERROR_MAX_BYTES
        ):
            raise ValueError(f"error_message exceeds {MCP_TOOL_CALL_ERROR_MAX_BYTES} UTF-8 bytes")
        return self


def _row_to_mcp_tool_call(row: sqlite3.Row) -> McpToolCallRow:
    raw_kind = str(row["invocation_kind"])
    kind: McpToolInvocationKind = (
        "test" if raw_kind == "test" else ("read" if raw_kind == "read" else "approved_action")
    )
    raw_status = str(row["status"])
    status: McpToolCallStatus = (
        "ok"
        if raw_status == "ok"
        else (
            "error"
            if raw_status == "error"
            else ("timeout" if raw_status == "timeout" else "blocked")
        )
    )
    return McpToolCallRow(
        call_id=str(row["call_id"]),
        server_id=str(row["server_id"]),
        tool_name=str(row["tool_name"]),
        invocation_kind=kind,
        args_json=str(row["args_json"]),
        status=status,
        result_preview=str(row["result_preview"]) if row["result_preview"] is not None else None,
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
        duration_ms=int(row["duration_ms"]),
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


class McpToolCallRepository:
    """Transactional CRUD and retention repository for ``mcp_tool_calls`` (M6a)."""

    @staticmethod
    def insert(conn: sqlite3.Connection, call: McpToolCallRow) -> McpToolCallRow:
        """Persist a bounded, redacted MCP tool call row."""
        validated = McpToolCallRow.model_validate(call.model_dump())
        conn.execute(
            """
            INSERT INTO mcp_tool_calls (
                call_id,
                server_id,
                tool_name,
                invocation_kind,
                args_json,
                status,
                result_preview,
                error_message,
                duration_ms,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                validated.call_id,
                validated.server_id,
                validated.tool_name,
                validated.invocation_kind,
                validated.args_json,
                validated.status,
                validated.result_preview,
                validated.error_message,
                validated.duration_ms,
                format_sqlite_utc(validated.created_at),
            ),
        )
        return validated

    @staticmethod
    def list_for_server(
        conn: sqlite3.Connection,
        server_id: str,
        *,
        limit: int = 25,
    ) -> list[McpToolCallRow]:
        """List recent MCP tool calls for ``server_id`` newest-first (bounded ``1..100``)."""
        _require_non_blank(server_id, "server_id")
        if isinstance(limit, bool) or limit < 1 or limit > 100:
            raise ValueError("limit must be an integer between 1 and 100")
        rows = conn.execute(
            """
            SELECT
                call_id,
                server_id,
                tool_name,
                invocation_kind,
                args_json,
                status,
                result_preview,
                error_message,
                duration_ms,
                created_at
            FROM mcp_tool_calls
            WHERE server_id = ?
            ORDER BY created_at DESC, call_id DESC
            LIMIT ?
            """,
            (server_id, limit),
        ).fetchall()
        return [_row_to_mcp_tool_call(row) for row in rows]

    @staticmethod
    def prune_older_than(conn: sqlite3.Connection, *, cutoff: datetime) -> int:
        """Delete ``mcp_tool_calls`` older than ``cutoff`` UTC (90-day startup retention)."""
        cutoff_iso = format_sqlite_utc(validate_utc_datetime(cutoff))
        cursor = conn.execute("DELETE FROM mcp_tool_calls WHERE created_at < ?", (cutoff_iso,))
        return int(cursor.rowcount)


_PENDING_ACTION_SELECT_COLUMNS: str = (
    "action_id, radar_id, source_id, brief_id, server_id, server_name_snapshot, tool_name, "
    "title, rationale, proposed_args_json, executed_args_json, status, tool_call_id, "
    "result_preview, error_message, decision_note, expires_at, created_at, decided_at, executed_at"
)
_VALID_PENDING_ACTION_STATUSES: frozenset[str] = frozenset(
    {"pending", "executing", "executed", "failed", "rejected", "expired"}
)


class PendingActionRow(BaseModel):
    """Persisted HITL pending/executed/rejected/expired action row (M6b H2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_id: str
    radar_id: str | None = None
    source_id: str | None = None
    brief_id: str | None = None
    server_id: str | None = None
    server_name_snapshot: str
    tool_name: str
    title: str
    rationale: str = ""
    proposed_args_json: str = "{}"
    executed_args_json: str | None = None
    status: PendingActionStatus = "pending"
    tool_call_id: str | None = None
    result_preview: str | None = None
    error_message: str | None = None
    decision_note: str | None = None
    expires_at: UtcDatetime
    created_at: UtcDatetime
    decided_at: UtcDatetime | None = None
    executed_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _validate_row(self) -> PendingActionRow:
        _require_non_blank(self.action_id, "action_id")
        _require_non_blank(self.server_name_snapshot, "server_name_snapshot")
        _require_non_blank(self.tool_name, "tool_name")
        _require_non_blank(self.title, "title")
        if len(self.title) > PENDING_ACTION_TITLE_MAX_CHARS:
            raise ValueError(f"title exceeds {PENDING_ACTION_TITLE_MAX_CHARS} characters")
        if len(self.rationale) > PENDING_ACTION_RATIONALE_MAX_CHARS:
            raise ValueError(f"rationale exceeds {PENDING_ACTION_RATIONALE_MAX_CHARS} characters")
        if (
            self.decision_note is not None
            and len(self.decision_note) > PENDING_ACTION_DECISION_NOTE_MAX_CHARS
        ):
            raise ValueError(
                f"decision_note exceeds {PENDING_ACTION_DECISION_NOTE_MAX_CHARS} characters"
            )
        if len(self.proposed_args_json.encode("utf-8")) > MCP_TOOL_CALL_ARGS_MAX_BYTES:
            raise ValueError(
                f"proposed_args_json exceeds {MCP_TOOL_CALL_ARGS_MAX_BYTES} UTF-8 bytes"
            )
        if (
            self.executed_args_json is not None
            and len(self.executed_args_json.encode("utf-8")) > MCP_TOOL_CALL_ARGS_MAX_BYTES
        ):
            raise ValueError(
                f"executed_args_json exceeds {MCP_TOOL_CALL_ARGS_MAX_BYTES} UTF-8 bytes"
            )
        if (
            self.result_preview is not None
            and len(self.result_preview.encode("utf-8")) > MCP_TOOL_CALL_RESULT_MAX_BYTES
        ):
            raise ValueError(f"result_preview exceeds {MCP_TOOL_CALL_RESULT_MAX_BYTES} UTF-8 bytes")
        if (
            self.error_message is not None
            and len(self.error_message.encode("utf-8")) > MCP_TOOL_CALL_ERROR_MAX_BYTES
        ):
            raise ValueError(f"error_message exceeds {MCP_TOOL_CALL_ERROR_MAX_BYTES} UTF-8 bytes")
        return self


def _row_to_pending_action(row: sqlite3.Row) -> PendingActionRow:
    raw_status = str(row["status"])
    if raw_status not in _VALID_PENDING_ACTION_STATUSES:
        raise ValueError(f"Invalid pending_action status in database: {raw_status!r}")
    status = cast(PendingActionStatus, raw_status)
    return PendingActionRow(
        action_id=str(row["action_id"]),
        radar_id=str(row["radar_id"]) if row["radar_id"] is not None else None,
        source_id=str(row["source_id"]) if row["source_id"] is not None else None,
        brief_id=str(row["brief_id"]) if row["brief_id"] is not None else None,
        server_id=str(row["server_id"]) if row["server_id"] is not None else None,
        server_name_snapshot=str(row["server_name_snapshot"]),
        tool_name=str(row["tool_name"]),
        title=str(row["title"]),
        rationale=str(row["rationale"]),
        proposed_args_json=str(row["proposed_args_json"]),
        executed_args_json=(
            str(row["executed_args_json"]) if row["executed_args_json"] is not None else None
        ),
        status=status,
        tool_call_id=str(row["tool_call_id"]) if row["tool_call_id"] is not None else None,
        result_preview=str(row["result_preview"]) if row["result_preview"] is not None else None,
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
        decision_note=str(row["decision_note"]) if row["decision_note"] is not None else None,
        expires_at=parse_sqlite_utc(str(row["expires_at"])),
        created_at=parse_sqlite_utc(str(row["created_at"])),
        decided_at=parse_sqlite_utc(str(row["decided_at"]))
        if row["decided_at"] is not None
        else None,
        executed_at=parse_sqlite_utc(str(row["executed_at"]))
        if row["executed_at"] is not None
        else None,
    )


class PendingActionRepository:
    """Transactional CRUD, CAS claim, expiry, orphan sweep, and retention for pending_actions."""

    @staticmethod
    def insert(conn: sqlite3.Connection, action: PendingActionRow) -> PendingActionRow:
        """Persist a new HITL pending action row inside the caller's transaction."""
        validated = PendingActionRow.model_validate(action.model_dump())
        conn.execute(
            """
            INSERT INTO pending_actions (
                action_id,
                radar_id,
                source_id,
                brief_id,
                server_id,
                server_name_snapshot,
                tool_name,
                title,
                rationale,
                proposed_args_json,
                executed_args_json,
                status,
                tool_call_id,
                result_preview,
                error_message,
                decision_note,
                expires_at,
                created_at,
                decided_at,
                executed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                validated.action_id,
                validated.radar_id,
                validated.source_id,
                validated.brief_id,
                validated.server_id,
                validated.server_name_snapshot,
                validated.tool_name,
                validated.title,
                validated.rationale,
                validated.proposed_args_json,
                validated.executed_args_json,
                validated.status,
                validated.tool_call_id,
                validated.result_preview,
                validated.error_message,
                validated.decision_note,
                format_sqlite_utc(validated.expires_at),
                format_sqlite_utc(validated.created_at),
                format_sqlite_utc(validated.decided_at)
                if validated.decided_at is not None
                else None,
                format_sqlite_utc(validated.executed_at)
                if validated.executed_at is not None
                else None,
            ),
        )
        return validated

    @staticmethod
    def get(conn: sqlite3.Connection, action_id: str) -> PendingActionRow | None:
        """Return a pending action row by ``action_id``, or ``None`` if not found."""
        _require_non_blank(action_id, "action_id")
        row = conn.execute(
            f"SELECT {_PENDING_ACTION_SELECT_COLUMNS} FROM pending_actions WHERE action_id = ?",
            (action_id,),
        ).fetchone()
        return _row_to_pending_action(row) if row is not None else None

    @staticmethod
    def count_pending(conn: sqlite3.Connection) -> int:
        """Return the current count of ``status='pending'`` actions across the workspace."""
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM pending_actions WHERE status = 'pending'"
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def list_filtered(
        conn: sqlite3.Connection,
        *,
        status: PendingActionStatus | None = None,
        radar_id: str | None = None,
        limit: int = 50,
    ) -> list[PendingActionRow]:
        """List actions newest-first with optional ``status`` and ``radar_id`` filters."""
        if isinstance(limit, bool) or limit < 1 or limit > 100:
            raise ValueError("limit must be an integer between 1 and 100")
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            if status not in _VALID_PENDING_ACTION_STATUSES:
                raise ValueError(f"Invalid pending_action status filter: {status!r}")
            clauses.append("status = ?")
            params.append(status)
        if radar_id is not None:
            _require_non_blank(radar_id, "radar_id")
            clauses.append("radar_id = ?")
            params.append(radar_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT {_PENDING_ACTION_SELECT_COLUMNS}
            FROM pending_actions
            {where_sql}
            ORDER BY created_at DESC, action_id DESC
            LIMIT ?
            """,
            (*params, limit),
        ).fetchall()
        return [_row_to_pending_action(row) for row in rows]

    @staticmethod
    def claim_for_execution(
        conn: sqlite3.Connection,
        *,
        action_id: str,
        executed_args_json: str,
        decision_note: str | None,
        now: datetime,
    ) -> PendingActionRow | None:
        """Atomically CAS ``pending -> executing`` only while unexpired (C1/H2)."""
        _require_non_blank(action_id, "action_id")
        if len(executed_args_json.encode("utf-8")) > MCP_TOOL_CALL_ARGS_MAX_BYTES:
            raise ValueError(
                f"executed_args_json exceeds {MCP_TOOL_CALL_ARGS_MAX_BYTES} UTF-8 bytes"
            )
        if (
            decision_note is not None
            and len(decision_note) > PENDING_ACTION_DECISION_NOTE_MAX_CHARS
        ):
            raise ValueError(
                f"decision_note exceeds {PENDING_ACTION_DECISION_NOTE_MAX_CHARS} characters"
            )
        now_iso = format_sqlite_utc(validate_utc_datetime(now))
        cursor = conn.execute(
            """
            UPDATE pending_actions
            SET status = 'executing',
                executed_args_json = ?,
                decision_note = ?,
                decided_at = ?
            WHERE action_id = ?
              AND status = 'pending'
              AND expires_at > ?
            """,
            (executed_args_json, decision_note, now_iso, action_id, now_iso),
        )
        if int(cursor.rowcount) != 1:
            return None
        return PendingActionRepository.get(conn, action_id)

    @staticmethod
    def settle_execution(
        conn: sqlite3.Connection,
        *,
        action_id: str,
        status: Literal["executed", "failed"],
        tool_call_id: str | None,
        result_preview: str | None,
        error_message: str | None,
        executed_at: datetime,
    ) -> PendingActionRow | None:
        """Settle an ``executing`` action to ``executed`` or ``failed`` (H2)."""
        _require_non_blank(action_id, "action_id")
        if (
            result_preview is not None
            and len(result_preview.encode("utf-8")) > MCP_TOOL_CALL_RESULT_MAX_BYTES
        ):
            raise ValueError(f"result_preview exceeds {MCP_TOOL_CALL_RESULT_MAX_BYTES} UTF-8 bytes")
        if (
            error_message is not None
            and len(error_message.encode("utf-8")) > MCP_TOOL_CALL_ERROR_MAX_BYTES
        ):
            raise ValueError(f"error_message exceeds {MCP_TOOL_CALL_ERROR_MAX_BYTES} UTF-8 bytes")
        executed_iso = format_sqlite_utc(validate_utc_datetime(executed_at))
        cursor = conn.execute(
            """
            UPDATE pending_actions
            SET status = ?,
                tool_call_id = ?,
                result_preview = ?,
                error_message = ?,
                executed_at = ?
            WHERE action_id = ?
              AND status = 'executing'
            """,
            (status, tool_call_id, result_preview, error_message, executed_iso, action_id),
        )
        if int(cursor.rowcount) != 1:
            return None
        return PendingActionRepository.get(conn, action_id)

    @staticmethod
    def reject_pending(
        conn: sqlite3.Connection,
        *,
        action_id: str,
        decision_note: str | None,
        decided_at: datetime,
    ) -> PendingActionRow | None:
        """Atomically transition an unexpired ``pending`` action to ``rejected`` (C1/H3)."""
        _require_non_blank(action_id, "action_id")
        if (
            decision_note is not None
            and len(decision_note) > PENDING_ACTION_DECISION_NOTE_MAX_CHARS
        ):
            raise ValueError(
                f"decision_note exceeds {PENDING_ACTION_DECISION_NOTE_MAX_CHARS} characters"
            )
        decided_iso = format_sqlite_utc(validate_utc_datetime(decided_at))
        cursor = conn.execute(
            """
            UPDATE pending_actions
            SET status = 'rejected',
                decision_note = ?,
                decided_at = ?
            WHERE action_id = ?
              AND status = 'pending'
              AND expires_at > ?
            """,
            (decision_note, decided_iso, action_id, decided_iso),
        )
        if int(cursor.rowcount) != 1:
            return None
        return PendingActionRepository.get(conn, action_id)

    @staticmethod
    def expire_overdue(
        conn: sqlite3.Connection,
        *,
        now: datetime,
        secrets: Sequence[str] = (),
    ) -> int:
        """Transition overdue ``pending`` actions to ``expired`` with audit rows (C1/r1).

        Checks the partial index ``idx_pending_actions_pending_expires`` first and returns ``0``
        without writing when no overdue rows exist so routine ``GET`` calls perform zero writes.
        """
        now_utc = validate_utc_datetime(now)
        now_iso = format_sqlite_utc(now_utc)
        rows = conn.execute(
            """
            SELECT action_id
            FROM pending_actions
            WHERE status = 'pending'
              AND expires_at <= ?
            ORDER BY expires_at ASC, action_id ASC
            """,
            (now_iso,),
        ).fetchall()
        if not rows:
            return 0
        expired_ids = [str(row["action_id"]) for row in rows]
        conn.execute(
            """
            UPDATE pending_actions
            SET status = 'expired',
                decided_at = ?
            WHERE status = 'pending'
              AND expires_at <= ?
            """,
            (now_iso, now_iso),
        )
        for aid in expired_ids:
            AuditLogRepository.insert(
                conn,
                actor="system",
                action="action.expired",
                resource_type="pending_action",
                resource_id=aid,
                detail={"reason": "ttl_expired"},
                created_at=now_utc,
                secrets=secrets,
            )
        return len(expired_ids)

    @staticmethod
    def fail_orphaned_executing(
        conn: sqlite3.Connection,
        *,
        now: datetime,
        error_message: str = "interrupted_by_shutdown",
        secrets: Sequence[str] = (),
    ) -> int:
        """Sweep orphaned ``executing`` actions to ``failed`` on startup (H2/I4)."""
        now_utc = validate_utc_datetime(now)
        now_iso = format_sqlite_utc(now_utc)
        _require_non_blank(error_message, "error_message")
        rows = conn.execute(
            """
            SELECT action_id
            FROM pending_actions
            WHERE status = 'executing'
            ORDER BY created_at ASC, action_id ASC
            """
        ).fetchall()
        if not rows:
            return 0
        orphan_ids = [str(row["action_id"]) for row in rows]
        conn.execute(
            """
            UPDATE pending_actions
            SET status = 'failed',
                error_message = ?,
                executed_at = ?
            WHERE status = 'executing'
            """,
            (error_message, now_iso),
        )
        for aid in orphan_ids:
            AuditLogRepository.insert(
                conn,
                actor="system",
                action="action.failed",
                resource_type="pending_action",
                resource_id=aid,
                detail={"reason": error_message},
                created_at=now_utc,
                secrets=secrets,
            )
        return len(orphan_ids)

    @staticmethod
    def prune_terminal_older_than(conn: sqlite3.Connection, *, cutoff: datetime) -> int:
        """Delete strictly terminal ``pending_actions`` older than ``cutoff`` UTC (I4)."""
        cutoff_iso = format_sqlite_utc(validate_utc_datetime(cutoff))
        cursor = conn.execute(
            """
            DELETE FROM pending_actions
            WHERE status IN ('executed', 'failed', 'rejected', 'expired')
              AND created_at < ?
            """,
            (cutoff_iso,),
        )
        return int(cursor.rowcount)


class SkillSlugConflictError(Exception):
    """Raised when creating/updating/importing a ``Skill`` collides on ``skills.slug``."""


_SKILL_SELECT_COLUMNS: str = (
    "skill_id, slug, name, description, instructions, tags_json, scope_radar_id, "
    "enabled, is_builtin, created_at, updated_at"
)


class SkillRow(BaseModel):
    """Persisted Markdown+YAML Skill row in ``skills`` (M6b H4)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    skill_id: str
    slug: str
    name: str
    description: str = ""
    instructions: str
    tags_json: str = "[]"
    scope_radar_id: str | None = None
    enabled: bool = True
    is_builtin: bool = False
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @model_validator(mode="after")
    def _validate_row(self) -> SkillRow:
        _require_non_blank(self.skill_id, "skill_id")
        _require_non_blank(self.slug, "slug")
        _require_non_blank(self.name, "name")
        _require_non_blank(self.instructions, "instructions")
        if len(self.slug) > SKILL_SLUG_MAX_CHARS:
            raise ValueError(f"slug exceeds {SKILL_SLUG_MAX_CHARS} characters")
        if len(self.name) > SKILL_NAME_MAX_CHARS:
            raise ValueError(f"name exceeds {SKILL_NAME_MAX_CHARS} characters")
        if len(self.description) > SKILL_DESCRIPTION_MAX_CHARS:
            raise ValueError(f"description exceeds {SKILL_DESCRIPTION_MAX_CHARS} characters")
        if len(self.instructions) > SKILL_INSTRUCTIONS_MAX_CHARS:
            raise ValueError(f"instructions exceeds {SKILL_INSTRUCTIONS_MAX_CHARS} characters")
        if self.scope_radar_id is not None:
            _require_non_blank(self.scope_radar_id, "scope_radar_id")
        return self


def _row_to_skill(row: sqlite3.Row) -> SkillRow:
    return SkillRow(
        skill_id=str(row["skill_id"]),
        slug=str(row["slug"]),
        name=str(row["name"]),
        description=str(row["description"]),
        instructions=str(row["instructions"]),
        tags_json=str(row["tags_json"]),
        scope_radar_id=str(row["scope_radar_id"]) if row["scope_radar_id"] is not None else None,
        enabled=bool(int(row["enabled"])),
        is_builtin=bool(int(row["is_builtin"])),
        created_at=parse_sqlite_utc(str(row["created_at"])),
        updated_at=parse_sqlite_utc(str(row["updated_at"])),
    )


class SkillRepository:
    """Transactional CRUD and bounded Analyst lookup repository for ``skills`` (M6b H4)."""

    @staticmethod
    def create(conn: sqlite3.Connection, skill: SkillRow) -> SkillRow:
        """Insert a new Skill row; raises ``SkillSlugConflictError`` on duplicate slug."""
        validated = SkillRow.model_validate(skill.model_dump())
        try:
            conn.execute(
                """
                INSERT INTO skills (
                    skill_id,
                    slug,
                    name,
                    description,
                    instructions,
                    tags_json,
                    scope_radar_id,
                    enabled,
                    is_builtin,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    validated.skill_id,
                    validated.slug,
                    validated.name,
                    validated.description,
                    validated.instructions,
                    validated.tags_json,
                    validated.scope_radar_id,
                    1 if validated.enabled else 0,
                    1 if validated.is_builtin else 0,
                    format_sqlite_utc(validated.created_at),
                    format_sqlite_utc(validated.updated_at),
                ),
            )
        except sqlite3.IntegrityError as exc:
            if "skills.slug" in str(exc) or "UNIQUE constraint failed: skills.slug" in str(exc):
                raise SkillSlugConflictError(
                    f"Skill slug {validated.slug!r} already exists"
                ) from exc
            raise
        return validated

    @staticmethod
    def get(conn: sqlite3.Connection, skill_id: str) -> SkillRow | None:
        """Return a Skill row by ``skill_id``, or ``None`` if not found."""
        _require_non_blank(skill_id, "skill_id")
        row = conn.execute(
            f"SELECT {_SKILL_SELECT_COLUMNS} FROM skills WHERE skill_id = ?",
            (skill_id,),
        ).fetchone()
        return _row_to_skill(row) if row is not None else None

    @staticmethod
    def get_by_slug(conn: sqlite3.Connection, slug: str) -> SkillRow | None:
        """Return a Skill row by ``slug``, or ``None`` if not found."""
        _require_non_blank(slug, "slug")
        row = conn.execute(
            f"SELECT {_SKILL_SELECT_COLUMNS} FROM skills WHERE slug = ?",
            (slug,),
        ).fetchone()
        return _row_to_skill(row) if row is not None else None

    @staticmethod
    def list_all(
        conn: sqlite3.Connection,
        *,
        enabled: bool | None = None,
        scope_radar_id: str | None = None,
    ) -> list[SkillRow]:
        """List Skills ordered by ``name ASC, skill_id ASC`` with optional filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if enabled is not None:
            clauses.append("enabled = ?")
            params.append(1 if enabled else 0)
        if scope_radar_id is not None:
            _require_non_blank(scope_radar_id, "scope_radar_id")
            clauses.append("scope_radar_id = ?")
            params.append(scope_radar_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT {_SKILL_SELECT_COLUMNS}
            FROM skills
            {where_sql}
            ORDER BY name ASC, skill_id ASC
            """,
            tuple(params),
        ).fetchall()
        return [_row_to_skill(row) for row in rows]

    @staticmethod
    def list_for_analyst(
        conn: sqlite3.Connection,
        *,
        radar_id: str | None,
        limit: int = 5,
    ) -> list[SkillRow]:
        """Return up to ``limit`` enabled skills matching ``radar_id`` (Radar-scoped first, C3)."""
        if isinstance(limit, bool) or limit < 1 or limit > 20:
            raise ValueError("limit must be an integer between 1 and 20")
        if radar_id is None:
            rows = conn.execute(
                f"""
                SELECT {_SKILL_SELECT_COLUMNS}
                FROM skills
                WHERE enabled = 1
                  AND scope_radar_id IS NULL
                ORDER BY name ASC, skill_id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        else:
            _require_non_blank(radar_id, "radar_id")
            rows = conn.execute(
                f"""
                SELECT {_SKILL_SELECT_COLUMNS}
                FROM skills
                WHERE enabled = 1
                  AND (scope_radar_id = ? OR scope_radar_id IS NULL)
                ORDER BY CASE WHEN scope_radar_id IS NOT NULL THEN 0 ELSE 1 END ASC,
                         name ASC,
                         skill_id ASC
                LIMIT ?
                """,
                (radar_id, limit),
            ).fetchall()
        return [_row_to_skill(row) for row in rows]

    @staticmethod
    def update(conn: sqlite3.Connection, skill: SkillRow) -> SkillRow:
        """Update an existing Skill row; raises ``SkillSlugConflictError`` or ``LookupError``."""
        validated = SkillRow.model_validate(skill.model_dump())
        try:
            cursor = conn.execute(
                """
                UPDATE skills
                SET slug = ?,
                    name = ?,
                    description = ?,
                    instructions = ?,
                    tags_json = ?,
                    scope_radar_id = ?,
                    enabled = ?,
                    is_builtin = ?,
                    updated_at = ?
                WHERE skill_id = ?
                """,
                (
                    validated.slug,
                    validated.name,
                    validated.description,
                    validated.instructions,
                    validated.tags_json,
                    validated.scope_radar_id,
                    1 if validated.enabled else 0,
                    1 if validated.is_builtin else 0,
                    format_sqlite_utc(validated.updated_at),
                    validated.skill_id,
                ),
            )
        except sqlite3.IntegrityError as exc:
            if "skills.slug" in str(exc) or "UNIQUE constraint failed: skills.slug" in str(exc):
                raise SkillSlugConflictError(
                    f"Skill slug {validated.slug!r} already exists"
                ) from exc
            raise
        if int(cursor.rowcount) == 0:
            raise LookupError(f"Skill not found: {validated.skill_id}")
        return validated

    @staticmethod
    def delete(conn: sqlite3.Connection, skill_id: str) -> bool:
        """Delete a Skill row by ``skill_id``; returns True if deleted."""
        _require_non_blank(skill_id, "skill_id")
        cursor = conn.execute("DELETE FROM skills WHERE skill_id = ?", (skill_id,))
        return int(cursor.rowcount) > 0


# ---------------------------------------------------------------------------
# M7 — Preference Rules & Opaque Telegram Callback Tokens
# ---------------------------------------------------------------------------

PreferenceRuleKind = Literal["boost", "mute", "keyword_filter"]
PreferenceRuleOrigin = Literal["user", "distilled"]

PREFERENCE_RULE_PATTERN_MIN_CHARS: int = 2
PREFERENCE_RULE_PATTERN_MAX_CHARS: int = 160
PREFERENCE_RULE_FIELD_NAME_MAX_CHARS: int = 64
PREFERENCE_RULE_MAX_TOTAL: int = 200
TELEGRAM_CALLBACK_TOKEN_TTL_DAYS: int = 30

_PREFERENCE_RULE_FIELD_NAME_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

_PREFERENCE_RULE_SELECT_COLUMNS: str = (
    "rule_id, scope_radar_id, source_id, kind, pattern, field_name, "
    "weight, enabled, origin, created_at, updated_at"
)


class PreferenceRuleRow(BaseModel):
    """Persisted row in ``preference_rules`` (M7)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    scope_radar_id: str | None = None
    source_id: str | None = None
    kind: PreferenceRuleKind
    pattern: str
    field_name: str | None = None
    weight: float = 0.35
    enabled: bool = True
    origin: PreferenceRuleOrigin = "user"
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @field_validator("rule_id")
    @classmethod
    def _validate_rule_id(cls, value: str) -> str:
        return _require_non_blank(value, "rule_id")

    @field_validator("pattern")
    @classmethod
    def _validate_pattern(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("pattern must be a string")
        cleaned = value.strip()
        if (
            len(cleaned) < PREFERENCE_RULE_PATTERN_MIN_CHARS
            or len(cleaned) > PREFERENCE_RULE_PATTERN_MAX_CHARS
        ):
            raise ValueError(
                f"pattern must be between {PREFERENCE_RULE_PATTERN_MIN_CHARS} and "
                f"{PREFERENCE_RULE_PATTERN_MAX_CHARS} characters"
            )
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F for ch in cleaned):
            raise ValueError("pattern must not contain control characters")
        return cleaned

    @field_validator("field_name")
    @classmethod
    def _validate_field_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _PREFERENCE_RULE_FIELD_NAME_RE.fullmatch(cleaned):
            raise ValueError("field_name must match ^[A-Za-z0-9_.-]{1,64}$")
        return cleaned

    @field_validator("weight")
    @classmethod
    def _validate_weight(cls, value: float) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("weight must be a finite number in [0.0, 1.0]")
        numeric = float(value)
        if not math.isfinite(numeric) or numeric < 0.0 or numeric > 1.0:
            raise ValueError("weight must be a finite number in [0.0, 1.0]")
        return round(numeric, 4)

    @model_validator(mode="after")
    def _validate_kind_weight(self) -> PreferenceRuleRow:
        if self.kind == "boost" and self.weight <= 0.0:
            raise ValueError("boost rule weight must be strictly > 0.0")
        return self


def _row_to_preference_rule(row: sqlite3.Row) -> PreferenceRuleRow:
    return PreferenceRuleRow(
        rule_id=str(row["rule_id"]),
        scope_radar_id=str(row["scope_radar_id"]) if row["scope_radar_id"] is not None else None,
        source_id=str(row["source_id"]) if row["source_id"] is not None else None,
        kind=row["kind"],
        pattern=str(row["pattern"]),
        field_name=str(row["field_name"]) if row["field_name"] is not None else None,
        weight=float(row["weight"]),
        enabled=bool(int(row["enabled"])),
        origin=row["origin"],
        created_at=parse_sqlite_utc(str(row["created_at"])),
        updated_at=parse_sqlite_utc(str(row["updated_at"])),
    )


class PreferenceRuleRepository:
    """CRUD & scope-query repository for ``preference_rules`` (M7)."""

    @staticmethod
    def insert(conn: sqlite3.Connection, row: PreferenceRuleRow) -> PreferenceRuleRow:
        validated = PreferenceRuleRow.model_validate(row.model_dump())
        conn.execute(
            """
            INSERT INTO preference_rules (
                rule_id, scope_radar_id, source_id, kind, pattern, field_name,
                weight, enabled, origin, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                validated.rule_id,
                validated.scope_radar_id,
                validated.source_id,
                validated.kind,
                validated.pattern,
                validated.field_name,
                validated.weight,
                1 if validated.enabled else 0,
                validated.origin,
                format_sqlite_utc(validated.created_at),
                format_sqlite_utc(validated.updated_at),
            ),
        )
        return validated

    @staticmethod
    def get(conn: sqlite3.Connection, rule_id: str) -> PreferenceRuleRow | None:
        _require_non_blank(rule_id, "rule_id")
        row = conn.execute(
            f"SELECT {_PREFERENCE_RULE_SELECT_COLUMNS} FROM preference_rules WHERE rule_id = ?",
            (rule_id,),
        ).fetchone()
        return _row_to_preference_rule(row) if row is not None else None

    @staticmethod
    def count_all(conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM preference_rules").fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def list_all(
        conn: sqlite3.Connection,
        *,
        scope_radar_id: str | None = None,
        source_id: str | None = None,
        kind: PreferenceRuleKind | None = None,
        enabled: bool | None = None,
        limit: int = PREFERENCE_RULE_MAX_TOTAL,
    ) -> list[PreferenceRuleRow]:
        validated_limit = _validate_bounded_limit(limit, max_limit=PREFERENCE_RULE_MAX_TOTAL)
        conditions: list[str] = []
        params: list[Any] = []
        if scope_radar_id is not None:
            conditions.append("scope_radar_id = ?")
            params.append(scope_radar_id)
        if source_id is not None:
            conditions.append("source_id = ?")
            params.append(source_id)
        if kind is not None:
            conditions.append("kind = ?")
            params.append(kind)
        if enabled is not None:
            conditions.append("enabled = ?")
            params.append(1 if enabled else 0)
        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(validated_limit)
        rows = conn.execute(
            f"""
            SELECT {_PREFERENCE_RULE_SELECT_COLUMNS}
            FROM preference_rules
            {where_sql}
            ORDER BY created_at DESC, rule_id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [_row_to_preference_rule(row) for row in rows]

    @staticmethod
    def list_enabled_for_scope(
        conn: sqlite3.Connection,
        *,
        radar_id: str | None = None,
        source_ids: Sequence[str] = (),
    ) -> list[PreferenceRuleRow]:
        """Return enabled rules that can match ``(radar_id, source_ids)``."""
        clean_sources = list(dict.fromkeys(sid for sid in source_ids if sid and sid.strip()))
        params: list[Any] = []
        if radar_id is not None and radar_id.strip():
            radar_cond = "(scope_radar_id IS NULL OR scope_radar_id = ?)"
            params.append(radar_id.strip())
        else:
            radar_cond = "scope_radar_id IS NULL"

        if clean_sources:
            placeholders = ", ".join("?" for _ in clean_sources)
            source_cond = f"(source_id IS NULL OR source_id IN ({placeholders}))"
            params.extend(clean_sources)
        else:
            source_cond = "source_id IS NULL"

        rows = conn.execute(
            f"""
            SELECT {_PREFERENCE_RULE_SELECT_COLUMNS}
            FROM preference_rules
            WHERE enabled = 1 AND {radar_cond} AND {source_cond}
            ORDER BY created_at DESC, rule_id DESC
            """,
            params,
        ).fetchall()
        return [_row_to_preference_rule(row) for row in rows]

    @staticmethod
    def update(conn: sqlite3.Connection, row: PreferenceRuleRow) -> PreferenceRuleRow:
        validated = PreferenceRuleRow.model_validate(row.model_dump())
        cursor = conn.execute(
            """
            UPDATE preference_rules
            SET scope_radar_id = ?,
                source_id = ?,
                kind = ?,
                pattern = ?,
                field_name = ?,
                weight = ?,
                enabled = ?,
                origin = ?,
                updated_at = ?
            WHERE rule_id = ?
            """,
            (
                validated.scope_radar_id,
                validated.source_id,
                validated.kind,
                validated.pattern,
                validated.field_name,
                validated.weight,
                1 if validated.enabled else 0,
                validated.origin,
                format_sqlite_utc(validated.updated_at),
                validated.rule_id,
            ),
        )
        if int(cursor.rowcount) == 0:
            raise LookupError(f"Preference rule not found: {validated.rule_id}")
        return validated

    @staticmethod
    def delete(conn: sqlite3.Connection, rule_id: str) -> bool:
        _require_non_blank(rule_id, "rule_id")
        cursor = conn.execute("DELETE FROM preference_rules WHERE rule_id = ?", (rule_id,))
        return int(cursor.rowcount) > 0


_TELEGRAM_CALLBACK_SELECT_COLUMNS: str = (
    "token, alert_id, brief_id, source_id, record_key, created_at, expires_at"
)


class TelegramCallbackTokenRow(BaseModel):
    """Opaque <= 64-byte Telegram inline callback token row (M7 P3)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str
    alert_id: str | None = None
    brief_id: str | None = None
    source_id: str
    record_key: str
    created_at: UtcDatetime
    expires_at: UtcDatetime

    @field_validator("token", "source_id", "record_key")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")


def _row_to_telegram_callback_token(row: sqlite3.Row) -> TelegramCallbackTokenRow:
    return TelegramCallbackTokenRow(
        token=str(row["token"]),
        alert_id=str(row["alert_id"]) if row["alert_id"] is not None else None,
        brief_id=str(row["brief_id"]) if row["brief_id"] is not None else None,
        source_id=str(row["source_id"]),
        record_key=str(row["record_key"]),
        created_at=parse_sqlite_utc(str(row["created_at"])),
        expires_at=parse_sqlite_utc(str(row["expires_at"])),
    )


class TelegramCallbackTokenRepository:
    """Insert, lookup, and startup prune repository for ``telegram_callback_tokens`` (M7)."""

    @staticmethod
    def insert(
        conn: sqlite3.Connection,
        row: TelegramCallbackTokenRow,
    ) -> TelegramCallbackTokenRow:
        validated = TelegramCallbackTokenRow.model_validate(row.model_dump())
        conn.execute(
            """
            INSERT INTO telegram_callback_tokens (
                token, alert_id, brief_id, source_id, record_key, created_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                validated.token,
                validated.alert_id,
                validated.brief_id,
                validated.source_id,
                validated.record_key,
                format_sqlite_utc(validated.created_at),
                format_sqlite_utc(validated.expires_at),
            ),
        )
        return validated

    @staticmethod
    def get(conn: sqlite3.Connection, token: str) -> TelegramCallbackTokenRow | None:
        if not isinstance(token, str) or not token.strip():
            return None
        row = conn.execute(
            f"SELECT {_TELEGRAM_CALLBACK_SELECT_COLUMNS} FROM telegram_callback_tokens "
            "WHERE token = ?",
            (token.strip(),),
        ).fetchone()
        return _row_to_telegram_callback_token(row) if row is not None else None

    @staticmethod
    def prune_expired(conn: sqlite3.Connection, *, now: datetime) -> int:
        cutoff = format_sqlite_utc(validate_utc_datetime(now))
        cursor = conn.execute(
            "DELETE FROM telegram_callback_tokens WHERE expires_at <= ?",
            (cutoff,),
        )
        return int(cursor.rowcount)


__all__ = [
    "AUDIT_LOG_DETAIL_MAX_BYTES",
    "AUDIT_LOG_RETENTION_DAYS",
    "DEFAULT_STALE_EXPLORE_FAILURE_REASON",
    "DEFAULT_STALE_RUN_ERROR_MESSAGE",
    "DEFAULT_UI_LOCALE",
    "MCP_SERVER_DISCOVERED_TOOLS_MAX_BYTES",
    "MCP_SERVER_LAST_ERROR_MAX_CHARS",
    "MCP_TOOL_CALLS_RETENTION_DAYS",
    "MCP_TOOL_CALL_ARGS_MAX_BYTES",
    "MCP_TOOL_CALL_ERROR_MAX_BYTES",
    "MCP_TOOL_CALL_RESULT_MAX_BYTES",
    "PENDING_ACTION_DECISION_NOTE_MAX_CHARS",
    "PENDING_ACTION_RATIONALE_MAX_CHARS",
    "PENDING_ACTION_RETENTION_DAYS",
    "PENDING_ACTION_TITLE_MAX_CHARS",
    "PREFERENCE_RULE_FIELD_NAME_MAX_CHARS",
    "PREFERENCE_RULE_MAX_TOTAL",
    "PREFERENCE_RULE_PATTERN_MAX_CHARS",
    "PREFERENCE_RULE_PATTERN_MIN_CHARS",
    "RUN_EVENTS_RETENTION_DAYS",
    "RUN_EVENT_PAYLOAD_MAX_BYTES",
    "SKILL_DESCRIPTION_MAX_CHARS",
    "SKILL_INSTRUCTIONS_MAX_CHARS",
    "SKILL_NAME_MAX_CHARS",
    "SKILL_SLUG_MAX_CHARS",
    "TELEGRAM_CALLBACK_TOKEN_TTL_DAYS",
    "UI_LOCALE_SETTING_KEY",
    "AlertRepository",
    "AlertRow",
    "AlertSeverity",
    "AppLocale",
    "AppSettingsRepository",
    "AuditActor",
    "AuditLogRepository",
    "AuditLogRow",
    "BriefStatus",
    "ChangeEventPage",
    "ChangeEventRepository",
    "ExploreSessionRepository",
    "ExploreSessionRow",
    "ExploreSessionState",
    "FeedbackRepository",
    "FeedbackRow",
    "FeedbackVote",
    "HealthCanaryCheckRepository",
    "HealthCanaryCheckRow",
    "HealthCanaryOutcome",
    "InvalidCursorError",
    "LatestRunEventSummary",
    "McpServerNameConflictError",
    "McpServerRepository",
    "McpServerRow",
    "McpToolCallRepository",
    "McpToolCallRow",
    "McpToolCallStatus",
    "McpToolInvocationKind",
    "McpToolPolicy",
    "PendingActionRepository",
    "PendingActionRow",
    "PendingActionStatus",
    "PreferenceRuleKind",
    "PreferenceRuleOrigin",
    "PreferenceRuleRepository",
    "PreferenceRuleRow",
    "ProbationOutcome",
    "ProbationVerificationRepository",
    "ProbationVerificationRow",
    "RadarBriefRepository",
    "RadarBriefRow",
    "RadarRepository",
    "RadarRow",
    "RadarStats",
    "RadarStatus",
    "RecordPage",
    "RecordRepository",
    "RecordStatusFilter",
    "RepairAttemptRepository",
    "RepairAttemptRow",
    "RepairAttemptStatus",
    "RepairTriggerReason",
    "RunEventPage",
    "RunEventRepository",
    "RunEventRow",
    "RunRepository",
    "RunRow",
    "RunRowStatus",
    "SkillRepository",
    "SkillRow",
    "SkillSlugConflictError",
    "SnapshotRepository",
    "SnapshotRow",
    "SourceRepository",
    "SourceRow",
    "SourceSpecRepository",
    "SourceSpecRow",
    "TelegramCallbackTokenRepository",
    "TelegramCallbackTokenRow",
    "decode_alert_cursor",
    "decode_change_event_cursor",
    "decode_radar_brief_cursor",
    "decode_record_cursor",
    "decode_run_event_cursor",
    "encode_alert_cursor",
    "encode_change_event_cursor",
    "encode_radar_brief_cursor",
    "encode_record_cursor",
    "encode_run_event_cursor",
    "redact_and_cap_json_payload",
]
