"""Immutable SourceSpec management, sandboxed manual editing, rollback, snapshot preview & usage."""

from __future__ import annotations

import asyncio
import difflib
import json
import re
import socket
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address, IPv6Address
from typing import Any, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from faren.agent.dom_inspector import decode_snapshot_bytes, is_pdf_document
from faren.events import (
    EventPublisher,
    SpecUpdatedEvent,
    make_spec_updated_event,
    persist_sse_event_in_tx,
)
from faren.fetch.http_fetcher import is_pdf_magic
from faren.fetch.snapshot_store import SAFE_SEGMENT_PATTERN, SnapshotStore
from faren.fetch.ssrf import (
    FetchPolicy,
    SSRFBlockedError,
    _has_whitespace_or_control,
    _is_plain_loopback,
    _normalize_dns_hostname,
    classify_ip_blocked,
)
from faren.ids import new_ulid
from faren.llm.redaction import redact_secrets
from faren.radar.models import HealthState
from faren.records.models import (
    Expectations,
    RecordSchema,
    schemas_match_for_lock,
    validate_record_batch,
)
from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxRequest,
    SandboxRunner,
    SandboxRunResult,
)
from faren.sources.locks import SourceLockRegistry
from faren.sources.models import (
    MAX_SUMMARY_LENGTH,
    BuiltinExtractorRef,
    CapturedXHR,
    ExtractorCode,
    ExtractorSpec,
    FetchPlan,
    Learning,
    SnapshotBundle,
    SnapshotDoc,
    SourceSpec,
    UrlTemplatePagination,
)
from faren.sources.patch import PatchSyntaxError, validate_extractor_ast
from faren.storage.db import Database
from faren.storage.repositories import (
    AuditLogRepository,
    RepairAttemptRepository,
    RunRepository,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
    SourceSpecRow,
)
from faren.storage.secrets import validate_secret_header_bindings_for_plan
from faren.time import validate_utc_datetime

SNAPSHOT_PREVIEW_MAX_BYTES: int = 32_768
DRY_RUN_MAX_PREVIEW_RECORDS: int = 20
DRY_RUN_STDERR_MAX_CHARS: int = 2_048

_SAFE_SEGMENT_RE: re.Pattern[str] = re.compile(SAFE_SEGMENT_PATTERN, re.ASCII)
_PDF_MEDIA_TYPES: frozenset[str] = frozenset({"application/pdf", "application/x-pdf"})
_BLOCKED_MUTATION_HEALTH_STATES: frozenset[str] = frozenset({"repairing", "confirmed_drift"})


class SpecManagerError(Exception):
    """Base error for ``SpecManager`` domain operations."""


class SpecNotFoundError(SpecManagerError):
    """Raised when a source, spec version, or snapshot bundle is missing or wrong-owned (404)."""


class SpecConflictError(SpecManagerError):
    """Raised on busy locks, incompatible source states, Schema Lock, or active rollback (409)."""


class SpecValidationError(SpecManagerError):
    """Raised on AST, SSRF, secret binding, schema, or sandbox dry-run validation errors (422)."""

    def __init__(
        self,
        message: str,
        *,
        errors: Sequence[str] = (),
        dry_run_result: DryRunOutcome | None = None,
    ) -> None:
        super().__init__(message)
        self.errors: tuple[str, ...] = tuple(errors)
        self.dry_run_result: DryRunOutcome | None = dry_run_result


class SpecSandboxUnavailableError(SpecManagerError):
    """Raised when the sandbox runner is unavailable during manual spec dry-run (503)."""


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for numeric field")
    return value


class ManualSpecEditRequest(BaseModel):
    """Typed request payload for manual ``SourceSpec`` dry-run or append-only activation."""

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
    def _validate_snapshot_bundle_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "snapshot_bundle_id")
        return value


class DryRunOutcome(BaseModel):
    """Bounded, secret-redacted outcome of running a candidate spec against a pinned snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    bundle_id: str | None
    records_extracted: int = Field(..., ge=0)
    preview_records: list[dict[str, Any]]
    validation_errors: list[str]
    stderr_tail: str
    duration_ms: float = Field(..., ge=0.0, allow_inf_nan=False)

    @field_validator("records_extracted", "duration_ms", mode="before")
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool(value)


class SpecMutationOutcome(BaseModel):
    """Committed outcome of a manual edit or append-only rollback."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: SourceRow
    spec_row: SourceSpecRow
    dry_run: DryRunOutcome | None


class SpecDiffOutcome(BaseModel):
    """Structured diff between two immutable ``SourceSpec`` versions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str
    from_version: int = Field(..., ge=1)
    to_version: int = Field(..., ge=1)
    extractor_unified_diff: str
    fetch_plan_changed: bool
    fetch_plan_diff: dict[str, Any]
    expectations_changed: bool
    expectations_diff: dict[str, Any]
    schema_changed: bool
    learnings_changed: bool

    @field_validator("from_version", "to_version", mode="before")
    @classmethod
    def _validate_versions(cls, value: Any) -> Any:
        return _reject_bool(value)


class SnapshotPreviewOutcome(BaseModel):
    """Bounded, secret-redacted preview of a persisted snapshot document or captured XHR."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str
    source_id: str
    doc_index: int = Field(..., ge=0)
    xhr_index: int | None = Field(default=None, ge=0)
    url: str
    content_type: str
    size_bytes: int = Field(..., ge=0)
    is_pdf: bool
    truncated: bool
    preview_text: str

    @field_validator("doc_index", "xhr_index", "size_bytes", mode="before")
    @classmethod
    def _validate_ints(cls, value: Any) -> Any:
        return _reject_bool(value)


class DailyTokenUsagePoint(BaseModel):
    """Single UTC calendar day bucket of token and LLM call usage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    day_utc: str
    tokens: int = Field(..., ge=0)
    llm_calls: int = Field(..., ge=0)

    @field_validator("tokens", "llm_calls", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool(value)


class SourceUsageSummary(BaseModel):
    """7-day UTC per-source token and run-cost summary (no canary double-counting, C6)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    days: list[DailyTokenUsagePoint]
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
        return _reject_bool(value)


class WorkspaceUsageSummary(BaseModel):
    """Workspace-wide 7-day / 30-day ledger token usage and steady-state $0 ratio (C6)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    days_7d: list[DailyTokenUsagePoint]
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
        return _reject_bool(value)


def _truncate_utf8_bytes(text: str, max_bytes: int) -> tuple[str, bool]:
    """Truncate ``text`` cleanly on a UTF-8 codepoint boundary to ``<= max_bytes`` bytes."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return truncated, True


def _redact_json_value(value: Any, secrets: Sequence[str]) -> Any:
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


def _redact_record_dict(record: dict[str, Any], secrets: Sequence[str]) -> dict[str, Any]:
    """Redact explicit secrets and header/cookie patterns from a preview record dict."""
    redacted_obj = cast(dict[str, Any], _redact_json_value(record, secrets))
    try:
        serialized = json.dumps(redacted_obj, ensure_ascii=False, allow_nan=False)
        scrubbed = redact_secrets(serialized, secrets)
        parsed = json.loads(scrubbed)
        if isinstance(parsed, dict):
            return cast(dict[str, Any], parsed)
    except (TypeError, ValueError):
        pass
    return redacted_obj


def _redact_and_bound_stderr(stderr_tail: str, secrets: Sequence[str]) -> str:
    """Redact live secrets BEFORE bounding stderr to ``DRY_RUN_STDERR_MAX_CHARS``."""
    scrubbed = redact_secrets(stderr_tail, secrets)
    if len(scrubbed) <= DRY_RUN_STDERR_MAX_CHARS:
        return scrubbed
    return scrubbed[-DRY_RUN_STDERR_MAX_CHARS:]


def _is_legacy_ipv4_shorthand(host: str) -> bool:
    """Return True if ``host`` parses as a legacy non-canonical IPv4 shorthand via inet_aton."""
    try:
        socket.inet_aton(host)
    except OSError:
        return False
    return True


def _validate_single_url_static(url: str, *, policy: FetchPolicy) -> str | None:
    """Statically validate URL syntax, scheme, authority, port, and literal IPs without DNS."""
    if not url or _has_whitespace_or_control(url):
        return f"URL {url!r} is empty or contains whitespace/control characters"

    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        return f"Malformed URL {url!r}: {exc}"

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return f"Unsupported URL scheme {parsed.scheme!r} in {url!r} (only http/https allowed)"

    if not parsed.netloc:
        return f"URL {url!r} is missing authority/host"
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return f"URL {url!r} must not contain userinfo '@'"
    if "\\" in parsed.netloc:
        return f"URL {url!r} must not contain backslashes in authority"
    if parsed.netloc.endswith(":"):
        return f"URL {url!r} has an empty port in authority"

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        return f"Invalid port in URL {url!r}: {exc}"

    default_port = 443 if scheme == "https" else 80
    if explicit_port is not None:
        if not (1 <= explicit_port <= 65535):
            return f"Port out of range ({explicit_port}) in URL {url!r}"
        port = explicit_port
    else:
        port = default_port

    raw_hostname = parsed.hostname
    if not raw_hostname:
        return f"URL {url!r} is missing host"
    if "%" in raw_hostname:
        return f"URL {url!r} must not contain percent-encoded or scoped hosts"

    is_ipv6_literal = parsed.netloc.startswith("[")
    literal_ip: IPv4Address | IPv6Address | None = None
    if is_ipv6_literal:
        try:
            literal_ip = IPv6Address(raw_hostname)
        except ValueError:
            return f"Invalid IPv6 literal {raw_hostname!r} in URL {url!r}"
    else:
        try:
            ascii_host = _normalize_dns_hostname(url, raw_hostname)
        except SSRFBlockedError as exc:
            return f"Invalid hostname in URL {url!r}: {exc.reason}"

        if ascii_host == "localhost" or ascii_host.endswith(".localhost"):
            return (
                f"Hostname {raw_hostname!r} in URL {url!r} is blocked "
                "(use an allowlisted literal loopback IP:port for dev fixtures)"
            )

        try:
            literal_ip = IPv4Address(ascii_host)
        except ValueError:
            if _is_legacy_ipv4_shorthand(ascii_host):
                return (
                    f"Non-canonical numeric IP literal {raw_hostname!r} is blocked in URL {url!r}"
                )

    if literal_ip is not None:
        block_reason = classify_ip_blocked(literal_ip)
        if block_reason is not None:
            if _is_plain_loopback(literal_ip) and (str(literal_ip), port) in (
                policy.dev_loopback_allow
            ):
                return None
            return f"Literal IP {literal_ip} in URL {url!r} is blocked: {block_reason}"

    return None


def validate_fetch_plan_urls_static(fetch_plan: FetchPlan, *, policy: FetchPolicy) -> list[str]:
    """Validate all static URLs in ``fetch_plan`` against SSRF syntax and literal-IP rules (C5)."""
    urls: list[str] = list(fetch_plan.seed_urls)
    if isinstance(fetch_plan.pagination, UrlTemplatePagination):
        urls.append(
            fetch_plan.pagination.template.replace("{page}", str(fetch_plan.pagination.start_page))
        )
        if fetch_plan.pagination.end_page != fetch_plan.pagination.start_page:
            urls.append(
                fetch_plan.pagination.template.replace(
                    "{page}", str(fetch_plan.pagination.end_page)
                )
            )

    errors: list[str] = []
    for url in urls:
        err = _validate_single_url_static(url, policy=policy)
        if err is not None:
            errors.append(err)
    return errors


def _extractor_diff_lines(extractor: ExtractorSpec) -> list[str]:
    if isinstance(extractor, ExtractorCode):
        return extractor.source.splitlines()
    return [f"# builtin:{extractor.builtin_id}"]


def _is_xhr_pdf(xhr: CapturedXHR, raw_bytes: bytes) -> bool:
    if is_pdf_magic(raw_bytes[:1024]):
        return True
    media_type = xhr.content_type.split(";", 1)[0].strip().lower()
    if media_type in _PDF_MEDIA_TYPES:
        return True
    return urlsplit(xhr.url).path.lower().endswith(".pdf")


def _validate_source_mutable_in_tx(
    conn: sqlite3.Connection,
    source_id: str,
) -> tuple[SourceRow, SourceSpec]:
    """Verify source exists, is in a mutable state with no active run/repair, and has a spec."""
    source = SourceRepository.get(conn, source_id)
    if source is None:
        raise SpecNotFoundError(f"Source {source_id!r} was not found")

    if source.graduation_state == "exploring":
        raise SpecConflictError(
            f"Source {source_id!r} is currently exploring and cannot modify its SourceSpec"
        )
    if source.health_state in _BLOCKED_MUTATION_HEALTH_STATES:
        raise SpecConflictError(
            f"Source {source_id!r} is in health state {source.health_state!r} and cannot be edited"
        )
    if RepairAttemptRepository.has_running(conn, source_id):
        raise SpecConflictError(f"Source {source_id!r} has an active repair attempt in progress")
    if RunRepository.has_running_for_source(conn, source_id):
        raise SpecConflictError(f"Source {source_id!r} has an active monitoring run in progress")

    active_spec = SourceSpecRepository.get_active(conn, source_id)
    if active_spec is None or source.active_spec_version is None:
        raise SpecConflictError(f"Source {source_id!r} has no active SourceSpec")

    return source, active_spec


def _resolve_snapshot_in_tx(
    conn: sqlite3.Connection,
    source: SourceRow,
    *,
    requested_bundle_id: str | None,
) -> SnapshotBundle | None:
    """Resolve an explicit (ownership-checked, 404 on mismatch) or latest snapshot bundle."""
    if requested_bundle_id is not None:
        snap_row = SnapshotRepository.get(conn, requested_bundle_id)
        if snap_row is None or snap_row.source_id != source.source_id:
            raise SpecNotFoundError(
                f"Snapshot bundle {requested_bundle_id!r} was not found for source "
                f"{source.source_id!r}"
            )
        return snap_row.bundle

    snapshots = SnapshotRepository.list_for_source(conn, source.source_id)
    if snapshots:
        return snapshots[0].bundle

    if source.last_healthy_bundle_id is not None:
        fallback_row = SnapshotRepository.get(conn, source.last_healthy_bundle_id)
        if fallback_row is not None and fallback_row.source_id == source.source_id:
            return fallback_row.bundle

    return None


def _compute_updated_source_row(
    source: SourceRow,
    *,
    next_version: int,
    new_seed_url: str,
    now: datetime,
) -> SourceRow:
    """Apply C5 safe health/graduation transition on manual edit or rollback."""
    new_health_state: HealthState = "healthy" if source.health_state == "healthy" else "probation"
    new_probation_verified = (
        0 if source.graduation_state == "probation" else source.probation_verified_runs
    )
    effective_updated_at = max(now, source.created_at)
    return source.model_copy(
        update={
            "seed_url": new_seed_url,
            "active_spec_version": next_version,
            "health_state": new_health_state,
            "consecutive_suspect_runs": 0,
            "repair_attempts_for_incident": 0,
            "probation_verified_runs": new_probation_verified,
            "updated_at": effective_updated_at,
        }
    )


def get_source_usage_7d(
    conn: sqlite3.Connection,
    source_id: str,
    *,
    now: datetime | None = None,
) -> SourceUsageSummary:
    """Aggregate 7-day UTC per-source token usage from persisted per-source tables (M5 C6).

    Sums ``runs``, ``explore_sessions``, ``repair_attempts``, and per-source ``radar_briefs``.
    Intentionally excludes ``health_canary_checks`` and ``probation_verifications`` because
    their token and call totals are already included in ``runs``.
    """
    now_utc = validate_utc_datetime(now) if now is not None else datetime.now(UTC)
    today = now_utc.date()
    day_keys = [(today - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]
    window_start_iso = f"{day_keys[0]}T00:00:00.000000Z"
    window_end_iso = f"{(today + timedelta(days=1)).isoformat()}T00:00:00.000000Z"

    tokens_by_day: dict[str, int] = {day: 0 for day in day_keys}
    calls_by_day: dict[str, int] = {day: 0 for day in day_keys}
    zero_llm_runs_7d = 0
    llm_runs_7d = 0

    run_rows = conn.execute(
        """
        SELECT substr(started_at, 1, 10) AS day_utc,
               COALESCE(SUM(total_tokens), 0) AS tokens,
               COALESCE(SUM(llm_calls), 0) AS llm_calls,
               COALESCE(
                   SUM(CASE WHEN status = 'ok' AND llm_calls = 0 THEN 1 ELSE 0 END),
                   0
               ) AS zero_llm_runs,
               COALESCE(
                   SUM(CASE WHEN llm_calls > 0 THEN 1 ELSE 0 END),
                   0
               ) AS llm_runs
        FROM runs
        WHERE source_id = ?
          AND started_at >= ?
          AND started_at < ?
        GROUP BY substr(started_at, 1, 10)
        """,
        (source_id, window_start_iso, window_end_iso),
    ).fetchall()
    for row in run_rows:
        day = str(row["day_utc"])
        if day in tokens_by_day:
            tokens_by_day[day] += int(row["tokens"])
            calls_by_day[day] += int(row["llm_calls"])
            zero_llm_runs_7d += int(row["zero_llm_runs"])
            llm_runs_7d += int(row["llm_runs"])

    explore_rows = conn.execute(
        """
        SELECT substr(created_at, 1, 10) AS day_utc,
               COALESCE(SUM(total_tokens), 0) AS tokens,
               COALESCE(SUM(turns_used), 0) AS llm_calls
        FROM explore_sessions
        WHERE source_id = ?
          AND created_at >= ?
          AND created_at < ?
        GROUP BY substr(created_at, 1, 10)
        """,
        (source_id, window_start_iso, window_end_iso),
    ).fetchall()
    for row in explore_rows:
        day = str(row["day_utc"])
        if day in tokens_by_day:
            tokens_by_day[day] += int(row["tokens"])
            calls_by_day[day] += int(row["llm_calls"])

    repair_rows = conn.execute(
        """
        SELECT substr(started_at, 1, 10) AS day_utc,
               COALESCE(SUM(total_tokens), 0) AS tokens,
               COALESCE(SUM(llm_calls), 0) AS llm_calls
        FROM repair_attempts
        WHERE source_id = ?
          AND started_at >= ?
          AND started_at < ?
        GROUP BY substr(started_at, 1, 10)
        """,
        (source_id, window_start_iso, window_end_iso),
    ).fetchall()
    for row in repair_rows:
        day = str(row["day_utc"])
        if day in tokens_by_day:
            tokens_by_day[day] += int(row["tokens"])
            calls_by_day[day] += int(row["llm_calls"])

    brief_rows = conn.execute(
        """
        SELECT substr(created_at, 1, 10) AS day_utc,
               COALESCE(SUM(total_tokens), 0) AS tokens,
               COALESCE(SUM(llm_calls), 0) AS llm_calls
        FROM radar_briefs
        WHERE source_id = ?
          AND created_at >= ?
          AND created_at < ?
        GROUP BY substr(created_at, 1, 10)
        """,
        (source_id, window_start_iso, window_end_iso),
    ).fetchall()
    for row in brief_rows:
        day = str(row["day_utc"])
        if day in tokens_by_day:
            tokens_by_day[day] += int(row["tokens"])
            calls_by_day[day] += int(row["llm_calls"])

    days = [
        DailyTokenUsagePoint(
            day_utc=day,
            tokens=tokens_by_day[day],
            llm_calls=calls_by_day[day],
        )
        for day in day_keys
    ]
    return SourceUsageSummary(
        days=days,
        total_tokens_7d=sum(point.tokens for point in days),
        total_llm_calls_7d=sum(point.llm_calls for point in days),
        zero_llm_runs_7d=zero_llm_runs_7d,
        llm_runs_7d=llm_runs_7d,
    )


def get_workspace_usage(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
) -> WorkspaceUsageSummary:
    """Aggregate workspace-wide 7d/30d token usage from global ``llm_budget_ledger`` & ``runs``."""
    now_utc = validate_utc_datetime(now) if now is not None else datetime.now(UTC)
    today = now_utc.date()
    day_keys_7d = [(today - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]
    start_30d_day = (today - timedelta(days=29)).isoformat()
    end_day = today.isoformat()
    next_day_iso = f"{(today + timedelta(days=1)).isoformat()}T00:00:00.000000Z"
    start_30d_iso = f"{start_30d_day}T00:00:00.000000Z"

    tokens_7d_by_day: dict[str, int] = {day: 0 for day in day_keys_7d}
    calls_7d_by_day: dict[str, int] = {day: 0 for day in day_keys_7d}
    total_tokens_30d = 0
    total_llm_calls_30d = 0

    ledger_rows = conn.execute(
        """
        SELECT day_utc,
               COALESCE(
                   SUM(
                       CASE
                           WHEN state = 'reserved' THEN reserved_tokens
                           ELSE settled_tokens
                       END
                   ),
                   0
               ) AS tokens,
               COUNT(*) AS llm_calls
        FROM llm_budget_ledger
        WHERE scope = 'global'
          AND state IN ('settled', 'expired', 'reserved')
          AND day_utc >= ?
          AND day_utc <= ?
        GROUP BY day_utc
        """,
        (start_30d_day, end_day),
    ).fetchall()
    for row in ledger_rows:
        day = str(row["day_utc"])
        day_tokens = int(row["tokens"])
        day_calls = int(row["llm_calls"])
        total_tokens_30d += day_tokens
        total_llm_calls_30d += day_calls
        if day in tokens_7d_by_day:
            tokens_7d_by_day[day] += day_tokens
            calls_7d_by_day[day] += day_calls

    days_7d = [
        DailyTokenUsagePoint(
            day_utc=day,
            tokens=tokens_7d_by_day[day],
            llm_calls=calls_7d_by_day[day],
        )
        for day in day_keys_7d
    ]

    run_row = conn.execute(
        """
        SELECT
            COALESCE(
                SUM(CASE WHEN status = 'ok' AND llm_calls = 0 THEN 1 ELSE 0 END),
                0
            ) AS zero_llm_runs,
            COUNT(*) AS total_runs
        FROM runs
        WHERE started_at >= ?
          AND started_at < ?
          AND status != 'running'
        """,
        (start_30d_iso, next_day_iso),
    ).fetchone()
    zero_llm_runs_30d = int(run_row["zero_llm_runs"]) if run_row is not None else 0
    total_runs_30d = int(run_row["total_runs"]) if run_row is not None else 0
    ratio = (zero_llm_runs_30d / total_runs_30d) if total_runs_30d > 0 else 0.0
    clamped_ratio = max(0.0, min(1.0, ratio))

    return WorkspaceUsageSummary(
        days_7d=days_7d,
        total_tokens_7d=sum(point.tokens for point in days_7d),
        total_tokens_30d=total_tokens_30d,
        total_llm_calls_7d=sum(point.llm_calls for point in days_7d),
        total_llm_calls_30d=total_llm_calls_30d,
        zero_llm_runs_30d=zero_llm_runs_30d,
        total_runs_30d=total_runs_30d,
        steady_state_zero_cost_ratio=clamped_ratio,
    )


class SpecManager:
    """Service owning immutable ``SourceSpec`` inspection, manual editing, rollback & previews."""

    def __init__(
        self,
        *,
        db: Database,
        snapshot_store: SnapshotStore,
        sandbox: SandboxRunner,
        policy: FetchPolicy,
        source_locks: SourceLockRegistry,
        event_bus: EventPublisher | None = None,
        secrets_provider: Callable[[], Iterable[str]] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._snapshot_store = snapshot_store
        self._sandbox = sandbox
        self._policy = policy
        self._source_locks = source_locks
        self._event_bus = event_bus
        self._secrets_provider = secrets_provider
        self._now_fn = now_fn

    def _now(self) -> datetime:
        raw = self._now_fn() if self._now_fn is not None else datetime.now(UTC)
        return validate_utc_datetime(raw)

    def _current_secrets(self) -> tuple[str, ...]:
        if self._secrets_provider is None:
            return ()
        return tuple(self._secrets_provider())

    def _pin_if_safe(self, bundle_id: str) -> AbstractContextManager[None]:
        if _SAFE_SEGMENT_RE.fullmatch(bundle_id) is not None:
            return self._snapshot_store.pin_bundle(bundle_id)
        return nullcontext()

    def _build_candidate_spec(
        self,
        *,
        source: SourceRow,
        active_spec: SourceSpec,
        request: ManualSpecEditRequest,
    ) -> SourceSpec:
        candidate_fetch_plan = (
            request.fetch_plan.model_copy(deep=True)
            if request.fetch_plan is not None
            else active_spec.fetch_plan.model_copy(deep=True)
        )
        candidate_expectations = (
            request.expectations.model_copy(deep=True)
            if request.expectations is not None
            else active_spec.expectations.model_copy(deep=True)
        )
        candidate_extractor = (
            request.extractor.model_copy(deep=True)
            if request.extractor is not None
            else active_spec.extractor.model_copy(deep=True)
        )
        candidate_schema = (
            request.record_schema.model_copy(deep=True)
            if request.record_schema is not None
            else active_spec.record_schema.model_copy(deep=True)
        )
        candidate_record_key = (
            list(request.record_key)
            if request.record_key is not None
            else list(active_spec.record_key)
        )
        candidate_learnings = (
            [item.model_copy(deep=True) for item in request.learnings]
            if request.learnings is not None
            else [item.model_copy(deep=True) for item in active_spec.learnings]
        )

        # Enforce Schema Lock (S4 / C11) BEFORE SourceSpec validation so locked changes yield 409.
        if source.schema_locked and not schemas_match_for_lock(
            active_spec.record_schema,
            candidate_schema,
            active_spec.record_key,
            candidate_record_key,
        ):
            raise SpecConflictError(
                f"Source {source.source_id!r} has schema_locked=True; "
                "record_schema and record_key cannot be modified"
            )

        try:
            candidate_spec = SourceSpec(
                version=active_spec.version + 1,
                fetch_plan=candidate_fetch_plan,
                record_schema=candidate_schema,
                record_key=candidate_record_key,
                expectations=candidate_expectations,
                extractor=candidate_extractor,
                learnings=candidate_learnings,
                author="manual",
                summary=request.summary.strip(),
            )
        except ValidationError as exc:
            error_lines = tuple(
                f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}"
                for err in exc.errors()
            )
            raise SpecValidationError(
                f"Invalid SourceSpec: {'; '.join(error_lines)}",
                errors=error_lines,
            ) from exc

        url_errors = validate_fetch_plan_urls_static(candidate_spec.fetch_plan, policy=self._policy)
        if url_errors:
            raise SpecValidationError(
                f"FetchPlan URL validation failed: {'; '.join(url_errors)}",
                errors=url_errors,
            )

        if isinstance(candidate_spec.extractor, ExtractorCode):
            try:
                validate_extractor_ast(candidate_spec.extractor.source)
            except PatchSyntaxError as exc:
                raise SpecValidationError(str(exc), errors=(str(exc),)) from exc

        return candidate_spec

    async def _execute_dry_run(
        self,
        *,
        candidate_spec: SourceSpec,
        bundle: SnapshotBundle,
        already_pinned: bool = False,
    ) -> DryRunOutcome:
        current_secrets = self._current_secrets()
        sandbox_request = SandboxRequest(
            run_id=f"dry_{new_ulid()}",
            extractor=candidate_spec.extractor,
            snapshot=bundle,
        )

        pin_cm: AbstractContextManager[None] = (
            nullcontext() if already_pinned else self._snapshot_store.pin_bundle(bundle.bundle_id)
        )
        with pin_cm:
            try:
                sandbox_result: SandboxRunResult = await self._sandbox.run(sandbox_request)
            except SandboxConfigurationError as exc:
                redacted_err = redact_secrets(str(exc), current_secrets)
                if "unknown built-in extractor" in str(exc).lower():
                    raise SpecValidationError(redacted_err, errors=(redacted_err,)) from exc
                raise SpecSandboxUnavailableError(redacted_err) from exc
            except FileNotFoundError as exc:
                raise SpecNotFoundError(
                    f"Snapshot bundle {bundle.bundle_id!r} files are missing on disk"
                ) from exc

        if sandbox_result.status == "sandbox_unavailable":
            detail = redact_secrets(
                sandbox_result.stderr_tail.strip() or "Sandbox runner is unavailable",
                current_secrets,
            )
            raise SpecSandboxUnavailableError(detail)

        duration_ms = round(sandbox_result.duration_s * 1000.0, 3)
        stderr_tail = _redact_and_bound_stderr(sandbox_result.stderr_tail, current_secrets)

        if sandbox_result.status != "ok" or sandbox_result.exit_code != 0:
            err_msg = (
                f"Sandbox dry-run failed with status={sandbox_result.status!r} "
                f"(exit_code={sandbox_result.exit_code})"
            )
            return DryRunOutcome(
                ok=False,
                bundle_id=bundle.bundle_id,
                records_extracted=0,
                preview_records=[],
                validation_errors=[err_msg],
                stderr_tail=stderr_tail,
                duration_ms=duration_ms,
            )

        validated_records, _fill_rate, validation_errors = validate_record_batch(
            sandbox_result.records,
            candidate_spec.record_schema,
            candidate_spec.record_key,
        )
        expected = candidate_spec.expectations
        if (
            not validation_errors
            and len(validated_records) < expected.min_records
            and not (expected.can_be_empty and not validated_records)
        ):
            validation_errors = [
                f"too_few_records: extracted {len(validated_records)}, "
                f"at least {expected.min_records} expected"
            ]
        redacted_errors = [redact_secrets(err, current_secrets) for err in validation_errors]

        if redacted_errors:
            raw_preview = [
                _redact_record_dict(row, current_secrets)
                for row in sandbox_result.records[:DRY_RUN_MAX_PREVIEW_RECORDS]
                if isinstance(row, dict)
            ]
            return DryRunOutcome(
                ok=False,
                bundle_id=bundle.bundle_id,
                records_extracted=len(sandbox_result.records),
                preview_records=raw_preview,
                validation_errors=redacted_errors,
                stderr_tail=stderr_tail,
                duration_ms=duration_ms,
            )

        preview_records = [
            _redact_record_dict(record_data, current_secrets)
            for _key, record_data in validated_records[:DRY_RUN_MAX_PREVIEW_RECORDS]
        ]
        return DryRunOutcome(
            ok=True,
            bundle_id=bundle.bundle_id,
            records_extracted=len(validated_records),
            preview_records=preview_records,
            validation_errors=[],
            stderr_tail=stderr_tail,
            duration_ms=duration_ms,
        )

    async def list_specs(self, source_id: str) -> list[SourceSpecRow]:
        """List all immutable ``SourceSpec`` versions for ``source_id`` ordered by version ASC."""

        def _query(conn: sqlite3.Connection) -> list[SourceSpecRow]:
            if SourceRepository.get(conn, source_id) is None:
                raise SpecNotFoundError(f"Source {source_id!r} was not found")
            return SourceSpecRepository.list_for_source(conn, source_id)

        return await self._db.run(_query)

    async def get_spec(self, source_id: str, version: int) -> SourceSpecRow:
        """Fetch one immutable ``SourceSpecRow`` by ``(source_id, version)``."""
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise SpecNotFoundError(f"Spec version {version!r} was not found for {source_id!r}")

        def _query(conn: sqlite3.Connection) -> SourceSpecRow:
            if SourceRepository.get(conn, source_id) is None:
                raise SpecNotFoundError(f"Source {source_id!r} was not found")
            row = SourceSpecRepository.get_row(conn, source_id, version)
            if row is None:
                raise SpecNotFoundError(
                    f"Spec version v{version} was not found for source {source_id!r}"
                )
            return row

        return await self._db.run(_query)

    async def diff_specs(
        self,
        source_id: str,
        *,
        from_version: int,
        to_version: int,
    ) -> SpecDiffOutcome:
        """Compute structured & unified extractor diff between two spec versions."""
        if (
            isinstance(from_version, bool)
            or not isinstance(from_version, int)
            or from_version < 1
            or isinstance(to_version, bool)
            or not isinstance(to_version, int)
            or to_version < 1
        ):
            raise SpecNotFoundError(
                f"Invalid spec version range v{from_version}..v{to_version} for {source_id!r}"
            )

        def _query(conn: sqlite3.Connection) -> tuple[SourceSpecRow, SourceSpecRow]:
            if SourceRepository.get(conn, source_id) is None:
                raise SpecNotFoundError(f"Source {source_id!r} was not found")
            from_row = SourceSpecRepository.get_row(conn, source_id, from_version)
            if from_row is None:
                raise SpecNotFoundError(
                    f"Spec version v{from_version} was not found for source {source_id!r}"
                )
            to_row = SourceSpecRepository.get_row(conn, source_id, to_version)
            if to_row is None:
                raise SpecNotFoundError(
                    f"Spec version v{to_version} was not found for source {source_id!r}"
                )
            return from_row, to_row

        from_row, to_row = await self._db.run(_query)
        from_spec = from_row.spec
        to_spec = to_row.spec
        current_secrets = self._current_secrets()

        raw_diff = "\n".join(
            difflib.unified_diff(
                _extractor_diff_lines(from_spec.extractor),
                _extractor_diff_lines(to_spec.extractor),
                fromfile=f"v{from_version}/extractor.py",
                tofile=f"v{to_version}/extractor.py",
                lineterm="",
            )
        )
        redacted_diff = redact_secrets(raw_diff, current_secrets)

        fetch_plan_changed = from_spec.fetch_plan != to_spec.fetch_plan
        fetch_plan_diff: dict[str, Any] = (
            cast(
                dict[str, Any],
                _redact_json_value(
                    {
                        "before": from_spec.fetch_plan.model_dump(mode="json"),
                        "after": to_spec.fetch_plan.model_dump(mode="json"),
                    },
                    current_secrets,
                ),
            )
            if fetch_plan_changed
            else {}
        )

        expectations_changed = from_spec.expectations != to_spec.expectations
        expectations_diff: dict[str, Any] = (
            cast(
                dict[str, Any],
                _redact_json_value(
                    {
                        "before": from_spec.expectations.model_dump(mode="json"),
                        "after": to_spec.expectations.model_dump(mode="json"),
                    },
                    current_secrets,
                ),
            )
            if expectations_changed
            else {}
        )

        schema_changed = (
            from_spec.record_schema != to_spec.record_schema
            or from_spec.record_key != to_spec.record_key
        )
        learnings_changed = from_spec.learnings != to_spec.learnings

        return SpecDiffOutcome(
            source_id=source_id,
            from_version=from_version,
            to_version=to_version,
            extractor_unified_diff=redacted_diff,
            fetch_plan_changed=fetch_plan_changed,
            fetch_plan_diff=fetch_plan_diff,
            expectations_changed=expectations_changed,
            expectations_diff=expectations_diff,
            schema_changed=schema_changed,
            learnings_changed=learnings_changed,
        )

    async def preview_snapshot(
        self,
        source_id: str,
        bundle_id: str,
        *,
        doc_index: int = 0,
        xhr_index: int | None = None,
    ) -> SnapshotPreviewOutcome:
        """Return a bounded, secret-redacted preview of a snapshot doc or captured XHR (M5 m5)."""
        if isinstance(doc_index, bool) or not isinstance(doc_index, int) or doc_index < 0:
            msg = f"doc_index must be a non-negative integer, got {doc_index!r}"
            raise SpecValidationError(msg, errors=(msg,))
        if xhr_index is not None and (
            isinstance(xhr_index, bool) or not isinstance(xhr_index, int) or xhr_index < 0
        ):
            msg = f"xhr_index must be a non-negative integer, got {xhr_index!r}"
            raise SpecValidationError(msg, errors=(msg,))

        def _load_bundle(conn: sqlite3.Connection) -> SnapshotBundle:
            if SourceRepository.get(conn, source_id) is None:
                raise SpecNotFoundError(f"Source {source_id!r} was not found")
            snap_row = SnapshotRepository.get(conn, bundle_id)
            if snap_row is None or snap_row.source_id != source_id:
                raise SpecNotFoundError(
                    f"Snapshot bundle {bundle_id!r} was not found for source {source_id!r}"
                )
            return snap_row.bundle

        with self._pin_if_safe(bundle_id):
            bundle = await self._db.run(_load_bundle)

            if doc_index >= len(bundle.documents):
                msg = (
                    f"doc_index {doc_index} is out of range "
                    f"(bundle has {len(bundle.documents)} document(s))"
                )
                raise SpecValidationError(msg, errors=(msg,))

            doc: SnapshotDoc = bundle.documents[doc_index]
            target_xhr: CapturedXHR | None = None
            target_item: SnapshotDoc | CapturedXHR = doc
            target_url = doc.url
            target_content_type = doc.content_type

            if xhr_index is not None:
                if xhr_index >= len(doc.captured_xhr):
                    msg = (
                        f"xhr_index {xhr_index} is out of range "
                        f"(doc[{doc_index}] has {len(doc.captured_xhr)} captured XHR(s))"
                    )
                    raise SpecValidationError(msg, errors=(msg,))
                target_xhr = doc.captured_xhr[xhr_index]
                target_item = target_xhr
                target_url = target_xhr.url
                target_content_type = target_xhr.content_type

            current_secrets = self._current_secrets()

            def _read_and_preview() -> tuple[int, bool, bool, str]:
                reader = self._snapshot_store.open_reader(bundle)
                raw_bytes = reader.read_bytes(target_item)
                is_pdf_flag = (
                    _is_xhr_pdf(target_xhr, raw_bytes)
                    if target_xhr is not None
                    else (is_pdf_document(doc) or is_pdf_magic(raw_bytes[:1024]))
                )
                if is_pdf_flag:
                    return len(raw_bytes), True, False, ""

                decoded = decode_snapshot_bytes(raw_bytes, content_type=target_content_type)
                # Redact live secrets BEFORE UTF-8 byte truncation so boundary secrets never leak.
                redacted = redact_secrets(decoded, current_secrets)
                preview_slice, was_truncated = _truncate_utf8_bytes(
                    redacted,
                    SNAPSHOT_PREVIEW_MAX_BYTES,
                )
                return len(raw_bytes), False, was_truncated, preview_slice

            try:
                size_bytes, is_pdf, truncated, preview_text = await asyncio.to_thread(
                    _read_and_preview
                )
            except (FileNotFoundError, OSError) as exc:
                raise SpecNotFoundError(
                    f"Snapshot file for bundle {bundle_id!r} is missing or unreadable on disk"
                ) from exc
            except ValueError as exc:
                msg = f"Snapshot file path validation failed for bundle {bundle_id!r}: {exc}"
                raise SpecValidationError(msg, errors=(msg,)) from exc

        safe_url = redact_secrets(target_url, current_secrets)

        return SnapshotPreviewOutcome(
            bundle_id=bundle.bundle_id,
            source_id=bundle.source_id,
            doc_index=doc_index,
            xhr_index=xhr_index,
            url=safe_url,
            content_type=target_content_type,
            size_bytes=size_bytes,
            is_pdf=is_pdf,
            truncated=truncated,
            preview_text=preview_text,
        )

    async def dry_run_manual_spec(
        self,
        source_id: str,
        request: ManualSpecEditRequest,
    ) -> DryRunOutcome:
        """Validate and sandbox-dry-run a candidate spec edit unlocked without touching DB state."""
        pinned_bundle_id: str | None = None

        def _prepare(conn: sqlite3.Connection) -> tuple[SourceSpec, SnapshotBundle]:
            nonlocal pinned_bundle_id
            source = SourceRepository.get(conn, source_id)
            if source is None:
                raise SpecNotFoundError(f"Source {source_id!r} was not found")

            active_spec = SourceSpecRepository.get_active(conn, source_id)
            if active_spec is None or source.active_spec_version is None:
                raise SpecConflictError(f"Source {source_id!r} has no active SourceSpec")

            candidate = self._build_candidate_spec(
                source=source,
                active_spec=active_spec,
                request=request,
            )

            binding_errors = validate_secret_header_bindings_for_plan(
                conn,
                candidate.fetch_plan,
                policy=self._policy,
            )
            if binding_errors:
                raise SpecValidationError(
                    f"Secret header binding validation failed: {'; '.join(binding_errors)}",
                    errors=binding_errors,
                )

            bundle = _resolve_snapshot_in_tx(
                conn,
                source,
                requested_bundle_id=request.snapshot_bundle_id,
            )
            if bundle is None:
                msg = f"No snapshot bundle is available for dry-run on source {source_id!r}"
                raise SpecValidationError(msg, errors=(msg,))

            self._snapshot_store.add_ephemeral_pin(bundle.bundle_id)
            pinned_bundle_id = bundle.bundle_id
            return candidate, bundle

        try:
            candidate_spec, bundle = await self._db.run(_prepare)
            return await self._execute_dry_run(
                candidate_spec=candidate_spec,
                bundle=bundle,
                already_pinned=True,
            )
        finally:
            if pinned_bundle_id is not None:
                self._snapshot_store.remove_ephemeral_pin(pinned_bundle_id)

    async def save_manual_spec(
        self,
        source_id: str,
        request: ManualSpecEditRequest,
    ) -> SpecMutationOutcome:
        """Validate, sandbox-test, and commit append-only ``vN+1`` (``author='manual'``)."""
        if request.dry_run:
            msg = "save_manual_spec cannot be called with dry_run=True; use dry_run_manual_spec"
            raise SpecValidationError(msg, errors=(msg,))

        # Non-blocking per-source lock check (M5 C5: zero await between locked() and acquire).
        lock = self._source_locks.get(source_id)
        if lock.locked():
            raise SpecConflictError(f"Source {source_id!r} is busy")

        async with lock:
            pinned_bundle_id: str | None = None

            def _precheck(
                conn: sqlite3.Connection,
            ) -> tuple[int, SourceSpec, SnapshotBundle | None]:
                nonlocal pinned_bundle_id
                source, active_spec = _validate_source_mutable_in_tx(conn, source_id)
                candidate = self._build_candidate_spec(
                    source=source,
                    active_spec=active_spec,
                    request=request,
                )

                binding_errors = validate_secret_header_bindings_for_plan(
                    conn,
                    candidate.fetch_plan,
                    policy=self._policy,
                )
                if binding_errors:
                    raise SpecValidationError(
                        f"Secret header binding validation failed: {'; '.join(binding_errors)}",
                        errors=binding_errors,
                    )

                extractor_changed = candidate.extractor != active_spec.extractor
                schema_changed = (
                    candidate.record_schema != active_spec.record_schema
                    or candidate.record_key != active_spec.record_key
                )
                tier_or_seed_changed = (
                    candidate.fetch_plan.tier != active_spec.fetch_plan.tier
                    or candidate.fetch_plan.seed_urls != active_spec.fetch_plan.seed_urls
                )
                dry_run_required = isinstance(candidate.extractor, ExtractorCode) and (
                    extractor_changed or isinstance(active_spec.extractor, BuiltinExtractorRef)
                )

                should_resolve_snapshot = (
                    dry_run_required
                    or request.snapshot_bundle_id is not None
                    or extractor_changed
                    or (schema_changed and not tier_or_seed_changed)
                )

                bundle: SnapshotBundle | None = None
                if should_resolve_snapshot:
                    bundle = _resolve_snapshot_in_tx(
                        conn,
                        source,
                        requested_bundle_id=request.snapshot_bundle_id,
                    )
                    if dry_run_required and bundle is None:
                        msg = (
                            f"Cannot validate edited extractor for source {source_id!r}: "
                            "no snapshot bundle is available for sandbox dry-run"
                        )
                        raise SpecValidationError(msg, errors=(msg,))
                    if bundle is not None:
                        self._snapshot_store.add_ephemeral_pin(bundle.bundle_id)
                        pinned_bundle_id = bundle.bundle_id

                return active_spec.version, candidate, bundle

            dry_run_outcome: DryRunOutcome | None = None
            try:
                precheck_active_version, candidate_spec, bundle = await self._db.run(_precheck)

                if bundle is not None:
                    dry_run_outcome = await self._execute_dry_run(
                        candidate_spec=candidate_spec,
                        bundle=bundle,
                        already_pinned=True,
                    )
                    if not dry_run_outcome.ok:
                        error_summary = (
                            "; ".join(dry_run_outcome.validation_errors) or "Sandbox dry-run failed"
                        )
                        raise SpecValidationError(
                            f"Manual spec dry-run failed: {error_summary}",
                            errors=dry_run_outcome.validation_errors,
                            dry_run_result=dry_run_outcome,
                        )
            finally:
                if pinned_bundle_id is not None:
                    self._snapshot_store.remove_ephemeral_pin(pinned_bundle_id)

            # Atomic commit transaction (M5 C5 TOCTOU closure).
            def _commit(
                conn: sqlite3.Connection,
            ) -> tuple[SourceRow, SourceSpecRow, SpecUpdatedEvent]:
                source, current_active = _validate_source_mutable_in_tx(conn, source_id)
                if current_active.version != precheck_active_version:
                    raise SpecConflictError(
                        f"Source {source_id!r} active spec changed concurrently "
                        f"(expected v{precheck_active_version}, found v{current_active.version})"
                    )

                if source.schema_locked and not schemas_match_for_lock(
                    current_active.record_schema,
                    candidate_spec.record_schema,
                    current_active.record_key,
                    candidate_spec.record_key,
                ):
                    raise SpecConflictError(
                        f"Source {source_id!r} has schema_locked=True; "
                        "record_schema and record_key cannot be modified"
                    )

                binding_errors = validate_secret_header_bindings_for_plan(
                    conn,
                    candidate_spec.fetch_plan,
                    policy=self._policy,
                )
                if binding_errors:
                    raise SpecValidationError(
                        f"Secret header binding validation failed: {'; '.join(binding_errors)}",
                        errors=binding_errors,
                    )

                now = self._now()
                current_secrets = self._current_secrets()
                from_version = current_active.version
                next_version = (SourceSpecRepository.latest_version(conn, source_id) or 0) + 1
                redacted_summary = redact_secrets(candidate_spec.summary, current_secrets)[
                    :MAX_SUMMARY_LENGTH
                ]
                final_spec = SourceSpec.model_validate(
                    candidate_spec.model_copy(
                        update={
                            "version": next_version,
                            "author": "manual",
                            "summary": redacted_summary,
                        }
                    ).model_dump()
                )
                spec_row = SourceSpecRepository.insert(conn, source_id, final_spec, created_at=now)

                updated_source = SourceRepository.update(
                    conn,
                    _compute_updated_source_row(
                        source,
                        next_version=next_version,
                        new_seed_url=final_spec.fetch_plan.seed_urls[0],
                        now=now,
                    ),
                )

                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="spec.edited",
                    resource_type="source",
                    resource_id=source_id,
                    detail={
                        "from_version": from_version,
                        "to_version": next_version,
                        "author": "manual",
                        "summary": final_spec.summary,
                        "health_state": updated_source.health_state,
                        "dry_run_bundle_id": (
                            dry_run_outcome.bundle_id if dry_run_outcome is not None else None
                        ),
                    },
                    created_at=now,
                    secrets=current_secrets,
                )

                spec_event = make_spec_updated_event(
                    source_id,
                    from_version=from_version,
                    to_version=next_version,
                    author="manual",
                    summary=final_spec.summary,
                    health_state=updated_source.health_state,
                    radar_id=updated_source.radar_id,
                    now=now,
                )
                persist_sse_event_in_tx(conn, spec_event, secrets=current_secrets)
                return updated_source, spec_row, spec_event

            updated_source, spec_row, spec_event = await self._db.run(_commit)

        # Post-commit SSE publish (strict commit-before-publish, spec §3.9).
        if self._event_bus is not None:
            self._event_bus.publish(spec_event)

        return SpecMutationOutcome(
            source=updated_source,
            spec_row=spec_row,
            dry_run=dry_run_outcome,
        )

    async def rollback_spec(
        self,
        source_id: str,
        *,
        target_version: int,
        summary: str | None = None,
    ) -> SpecMutationOutcome:
        """Create append-only ``vN+1`` (``author='rollback'``) restoring ``target_version``."""
        if (
            isinstance(target_version, bool)
            or not isinstance(target_version, int)
            or target_version < 1
        ):
            msg = f"target_version must be an integer >= 1, got {target_version!r}"
            raise SpecValidationError(msg, errors=(msg,))

        cleaned_summary: str | None = None
        if summary is not None:
            if not summary.strip():
                msg = "summary must not be empty or whitespace-only"
                raise SpecValidationError(msg, errors=(msg,))
            stripped = summary.strip()
            if len(stripped) > MAX_SUMMARY_LENGTH:
                msg = f"summary exceeds maximum length ({MAX_SUMMARY_LENGTH} chars)"
                raise SpecValidationError(msg, errors=(msg,))
            cleaned_summary = stripped

        # Non-blocking per-source lock check (M5 C5: zero await between locked() and acquire).
        lock = self._source_locks.get(source_id)
        if lock.locked():
            raise SpecConflictError(f"Source {source_id!r} is busy")

        async with lock:

            def _commit_rollback(
                conn: sqlite3.Connection,
            ) -> tuple[SourceRow, SourceSpecRow, SpecUpdatedEvent]:
                source, active_spec = _validate_source_mutable_in_tx(conn, source_id)
                target_row = SourceSpecRepository.get_row(conn, source_id, target_version)
                if target_row is None:
                    raise SpecNotFoundError(
                        f"Spec version v{target_version} was not found for source {source_id!r}"
                    )

                if target_version == active_spec.version:
                    raise SpecConflictError(
                        f"Spec version v{target_version} is already active for source {source_id!r}"
                    )

                target_spec = target_row.spec
                if source.schema_locked and not schemas_match_for_lock(
                    active_spec.record_schema,
                    target_spec.record_schema,
                    active_spec.record_key,
                    target_spec.record_key,
                ):
                    raise SpecConflictError(
                        f"Cannot roll back source {source_id!r} to v{target_version}: "
                        "schema_locked=True and target schema/record_key differs from active spec"
                    )

                if isinstance(target_spec.extractor, ExtractorCode):
                    try:
                        validate_extractor_ast(target_spec.extractor.source)
                    except PatchSyntaxError as exc:
                        raise SpecValidationError(str(exc), errors=(str(exc),)) from exc

                url_errors = validate_fetch_plan_urls_static(
                    target_spec.fetch_plan,
                    policy=self._policy,
                )
                if url_errors:
                    raise SpecValidationError(
                        f"Target spec FetchPlan URL validation failed: {'; '.join(url_errors)}",
                        errors=url_errors,
                    )

                binding_errors = validate_secret_header_bindings_for_plan(
                    conn,
                    target_spec.fetch_plan,
                    policy=self._policy,
                )
                if binding_errors:
                    detail_msg = "; ".join(binding_errors)
                    raise SpecValidationError(
                        f"Target spec secret binding validation failed: {detail_msg}",
                        errors=binding_errors,
                    )

                now = self._now()
                current_secrets = self._current_secrets()
                from_version = active_spec.version
                next_version = (SourceSpecRepository.latest_version(conn, source_id) or 0) + 1
                raw_summary = (
                    cleaned_summary
                    if cleaned_summary is not None
                    else f"Rolled back to v{target_version}"
                )
                effective_summary = redact_secrets(raw_summary, current_secrets)[
                    :MAX_SUMMARY_LENGTH
                ]
                rolled_spec = SourceSpec.model_validate(
                    target_spec.model_copy(
                        update={
                            "version": next_version,
                            "author": "rollback",
                            "summary": effective_summary,
                        }
                    ).model_dump()
                )
                spec_row = SourceSpecRepository.insert(conn, source_id, rolled_spec, created_at=now)

                updated_source = SourceRepository.update(
                    conn,
                    _compute_updated_source_row(
                        source,
                        next_version=next_version,
                        new_seed_url=rolled_spec.fetch_plan.seed_urls[0],
                        now=now,
                    ),
                )

                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="spec.rolled_back",
                    resource_type="source",
                    resource_id=source_id,
                    detail={
                        "from_version": from_version,
                        "to_version": next_version,
                        "rolled_back_to_version": target_version,
                        "author": "rollback",
                        "summary": rolled_spec.summary,
                        "health_state": updated_source.health_state,
                    },
                    created_at=now,
                    secrets=current_secrets,
                )

                spec_event = make_spec_updated_event(
                    source_id,
                    from_version=from_version,
                    to_version=next_version,
                    author="rollback",
                    rolled_back_to_version=target_version,
                    summary=rolled_spec.summary,
                    health_state=updated_source.health_state,
                    radar_id=updated_source.radar_id,
                    now=now,
                )
                persist_sse_event_in_tx(conn, spec_event, secrets=current_secrets)
                return updated_source, spec_row, spec_event

            updated_source, spec_row, spec_event = await self._db.run(_commit_rollback)

        # Post-commit SSE publish (strict commit-before-publish, spec §3.9).
        if self._event_bus is not None:
            self._event_bus.publish(spec_event)

        return SpecMutationOutcome(
            source=updated_source,
            spec_row=spec_row,
            dry_run=None,
        )

    async def get_source_usage_7d(self, source_id: str) -> SourceUsageSummary:
        """Return the 7-day UTC token usage summary for ``source_id`` (404 if missing)."""

        def _query(conn: sqlite3.Connection) -> SourceUsageSummary:
            if SourceRepository.get(conn, source_id) is None:
                raise SpecNotFoundError(f"Source {source_id!r} was not found")
            return get_source_usage_7d(conn, source_id, now=self._now())

        return await self._db.run(_query)

    async def get_workspace_usage(self) -> WorkspaceUsageSummary:
        """Return the workspace-wide 7-day / 30-day usage summary."""
        return await self._db.run(lambda conn: get_workspace_usage(conn, now=self._now()))


__all__ = [
    "DRY_RUN_MAX_PREVIEW_RECORDS",
    "DRY_RUN_STDERR_MAX_CHARS",
    "SNAPSHOT_PREVIEW_MAX_BYTES",
    "DailyTokenUsagePoint",
    "DryRunOutcome",
    "ManualSpecEditRequest",
    "SnapshotPreviewOutcome",
    "SourceUsageSummary",
    "SpecConflictError",
    "SpecDiffOutcome",
    "SpecManager",
    "SpecManagerError",
    "SpecMutationOutcome",
    "SpecNotFoundError",
    "SpecSandboxUnavailableError",
    "SpecValidationError",
    "WorkspaceUsageSummary",
    "get_source_usage_7d",
    "get_workspace_usage",
    "validate_fetch_plan_urls_static",
]
