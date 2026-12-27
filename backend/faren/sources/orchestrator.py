"""Crash-safe single-source run orchestrator with commit-before-publish SSE and Analyst dispatch."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import re
import sqlite3
import statistics
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable
from uuid import uuid4

from faren.agent.analyst import AnalystService
from faren.agent.canary import (
    DEFAULT_CANARY_CALL_DEADLINE_S,
    CanaryVerificationResult,
    CanaryVerifier,
)
from faren.agent.health_canary import HealthCanaryResult
from faren.agent.repairer import (
    MAX_DAILY_REPAIR_ATTEMPTS,
    MAX_REPAIR_ATTEMPTS_PER_INCIDENT,
    RepairerService,
)
from faren.events import (
    EventPublisher,
    ExtractEventStatus,
    SSEEvent,
    make_diff_computed_event,
    make_extract_completed_event,
    make_fetch_completed_event,
    make_graduation_changed_event,
    make_health_changed_event,
    make_run_finished_event,
    make_run_started_event,
    persist_sse_event_in_tx,
)
from faren.fetch.http_fetcher import FetchedDocument, FetchError
from faren.ids import new_ulid
from faren.llm.models import LLMRouterError
from faren.llm.redaction import redact_secrets
from faren.llm.router import LLMRouter
from faren.radar.models import (
    ChangeEvent,
    GraduationState,
    HealthMetrics,
    HealthState,
    RunResult,
    RunStatus,
    RunTriggerKind,
    compute_next_run_at,
)
from faren.records.diff import DiffOutcome, compute_record_diff
from faren.records.models import Expectations, Record, RecordSchema, validate_record_batch
from faren.records.quarantine import AnomalyKind, evaluate_run_anomaly
from faren.sandbox.base import SandboxRequest, SandboxRunner, SandboxStatus, SnapshotReader
from faren.sources.empty_streak import (
    MIN_EMPTY_CHECKS,
    is_empty_confirmed,
    seen_empty_enough,
    should_escalate_empty_streak,
)
from faren.sources.health import (
    DEFAULT_SUSPECT_ESCALATION_THRESHOLD,
    HealthTransition,
    M1RunOutcome,
    compute_next_health,
)
from faren.sources.incident_alerts import insert_incident_alert_in_tx
from faren.sources.locks import SourceLockRegistry
from faren.sources.models import FetchPlan, FetchTier, SnapshotBundle, SourceSpec
from faren.sources.probation import (
    ReplayVerificationResult,
    SnapshotNotFoundError,
    SourceNotReadyError,
    compute_record_set_fingerprint,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    ExploreSessionRepository,
    FeedbackRepository,
    HealthCanaryCheckRepository,
    ProbationOutcome,
    ProbationVerificationRepository,
    ProbationVerificationRow,
    RecordRepository,
    RepairAttemptRepository,
    RepairTriggerReason,
    RunRepository,
    RunRow,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.time import validate_utc_datetime

logger = logging.getLogger(__name__)

DEFAULT_MAX_DAILY_INCONCLUSIVE_CANARY_RETRIES: int = 3

_EPOCH: datetime = datetime(1970, 1, 1, tzinfo=UTC)
_ROLLING_MEDIAN_WINDOW: int = 10
_MAX_ERROR_SUMMARY_CHARS: int = 300
_TRACEBACK_FRAME_RE: re.Pattern[str] = re.compile(r'^\s*File\s+"[^"]+",\s+line\s+\d+')
_CARET_LINE_RE: re.Pattern[str] = re.compile(r"^[~^\s]+$")
_URL_OR_HOST_PATH_RE: re.Pattern[str] = re.compile(
    r"(?P<url>https?://[^\s'\"<>]+)"
    r"|(?P<winpath>[A-Za-z]:\\(?:[^\s'\"<>\\]+\\)*[^\s'\"<>\\]+)"
    r"|(?P<posixpath>(?<![A-Za-z0-9_<:/])/(?:[A-Za-z0-9_.+-]+/)+[A-Za-z0-9_.+-]*)"
)
_TRACEBACK_BANNER_PREFIXES: tuple[str, ...] = (
    "Traceback (most recent call last):",
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
)
_SAFE_SNAPSHOT_SEGMENT_RE: re.Pattern[str] = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", re.ASCII
)


class SourceNotFoundError(Exception):
    """Raised when a requested source (or its active SourceSpec) does not exist."""

    def __init__(self, source_id: str, message: str | None = None) -> None:
        self.source_id = source_id
        super().__init__(message or f"Source not found: {source_id!r}")


class RunAlreadyInProgressError(Exception):
    """Raised when an overlapping run is triggered while a source already has a run in flight."""

    def __init__(self, source_id: str, message: str | None = None) -> None:
        self.source_id = source_id
        super().__init__(message or f"Run already in progress for source {source_id!r}")


class SourceRepairInProgressError(RuntimeError):
    """Raised when a run/replay/rebaseline/repair hits a source in confirmed_drift/repairing."""

    def __init__(
        self,
        source_id: str,
        *,
        health_state: HealthState = "repairing",
        message: str | None = None,
    ) -> None:
        self.source_id = source_id
        self.health_state = health_state
        super().__init__(
            message
            or (
                f"Source {source_id!r} is in {health_state!r} state while automatic repair "
                "is queued or in progress"
            )
        )


class RepairNotConfiguredError(RuntimeError):
    """Raised when manual repair is requested without configured LLM / self-healing (503)."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or "Automatic repair is disabled because no LLM is configured")


class RepairBuiltinUnsupportedError(ValueError):
    """Raised when manual repair is requested for a BuiltinExtractorRef source (400)."""

    def __init__(self, source_id: str, message: str | None = None) -> None:
        self.source_id = source_id
        super().__init__(
            message or f"Source {source_id!r} uses a built-in extractor and cannot be auto-repaired"
        )


class RepairConflictError(RuntimeError):
    """Raised when manual repair cannot start due to source state, missing snapshot, or cap."""

    def __init__(self, source_id: str, message: str | None = None) -> None:
        self.source_id = source_id
        super().__init__(
            message or f"Source {source_id!r} cannot start automatic repair in its current state"
        )


@dataclass(frozen=True, slots=True)
class ManualRepairStartResult:
    """Synchronous acceptance result returned for ``POST /api/sources/{id}/repair`` (202)."""

    source_id: str
    health_state: HealthState
    from_spec_version: int
    broken_bundle_id: str
    repair_attempts_today: int
    max_daily_repair_attempts: int
    queued_at: datetime


class RebaselineFetchError(RuntimeError):
    """Raised when live fetching fails during manual rebaseline (mapped to HTTP 502)."""

    def __init__(
        self,
        source_id: str,
        message: str | None = None,
        *,
        code: str | None = None,
    ) -> None:
        self.source_id = source_id
        self.code = code
        super().__init__(message or f"Live fetch failed during rebaseline for source {source_id!r}")


class RebaselineValidationError(ValueError):
    """Raised when manual rebaseline extraction fails schema/min_records/fill_rate gates (422)."""

    def __init__(self, source_id: str, message: str | None = None) -> None:
        self.source_id = source_id
        super().__init__(
            message or f"Extracted records failed rebaseline validation for source {source_id!r}"
        )


class RebaselineConflictError(RuntimeError):
    """Raised when a source's current state forbids manual rebaseline (mapped to HTTP 409)."""

    def __init__(self, source_id: str, message: str | None = None) -> None:
        self.source_id = source_id
        super().__init__(
            message or f"Source {source_id!r} cannot be rebaselined in its current state"
        )


class RebaselineSandboxUnavailableError(RuntimeError):
    """Raised when the sandbox backend is unavailable during manual rebaseline (HTTP 503)."""

    def __init__(self, source_id: str, message: str | None = None) -> None:
        self.source_id = source_id
        super().__init__(
            message or f"Sandbox is unavailable during rebaseline for source {source_id!r}"
        )


@dataclass(frozen=True, slots=True)
class RebaselineResult:
    """Committed outcome returned by ``SourceRunOrchestrator.rebaseline_source``."""

    source: SourceRow
    run_id: str
    bundle_id: str
    archived_count: int
    new_baseline_count: int


@runtime_checkable
class FetcherProtocol(Protocol):
    """Async fetcher boundary satisfied by ``Tier1HttpFetcher`` and test doubles."""

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        """Execute a declarative ``FetchPlan`` and return fetched documents."""
        ...


@runtime_checkable
class SnapshotStoreProtocol(Protocol):
    """Snapshot storage boundary satisfied by ``SnapshotStore`` and test doubles."""

    def save_bundle(
        self,
        source_id: str,
        documents: Sequence[FetchedDocument],
        *,
        fetched_at: datetime,
        bundle_id: str | None = None,
    ) -> SnapshotBundle:
        """Persist fetched documents on disk and return their immutable ``SnapshotBundle``."""
        ...

    def prune_source_db(
        self,
        conn: sqlite3.Connection,
        source_id: str,
        *,
        now: datetime,
        protected_bundle_ids: AbstractSet[str] = frozenset(),
    ) -> list[str]:
        """Delete expired snapshot rows inside the caller-owned SQLite transaction."""
        ...

    def cleanup_pruned_and_orphan_files(
        self,
        source_id: str,
        pruned_bundle_ids: Sequence[str],
        remaining_bundle_ids: AbstractSet[str],
    ) -> list[str]:
        """Unlink pruned bundle directories and sweep orphan dirs strictly after DB commit."""
        ...


@runtime_checkable
class CanaryVerifierProtocol(Protocol):
    """Independent Canary verification boundary satisfied by ``CanaryVerifier`` and stubs."""

    async def verify(
        self,
        *,
        source_id: str,
        bundle: SnapshotBundle,
        reader: SnapshotReader,
        schema: RecordSchema,
        record_key: Sequence[str],
        extractor_records: Sequence[tuple[str, Mapping[str, Any]]],
        budget_key: str,
        explorer_model: str | None = None,
        call_deadline_s: float = DEFAULT_CANARY_CALL_DEADLINE_S,
        goal: str | None = None,
    ) -> CanaryVerificationResult:
        """Independently verify extracted records against the snapshot's primary DOM subtree."""
        ...


@runtime_checkable
class HealthCanaryProtocol(Protocol):
    """Grounded Health Canary boundary satisfied by ``HealthCanary`` and test doubles."""

    async def evaluate(
        self,
        *,
        source_id: str,
        spec_version: int,
        reader: SnapshotReader,
        schema: RecordSchema,
        expectations: Expectations,
        extracted_count: int,
        budget_key: str | None = None,
        fetch_tier: FetchTier | None = None,
        baseline_reader: SnapshotReader | None = None,
        stored_keys: AbstractSet[str] = frozenset(),
        extracted_keys: AbstractSet[str] = frozenset(),
        record_key: Sequence[str] = (),
    ) -> HealthCanaryResult:
        """Triage a low/zero-record anomaly on a baseline-established code extractor."""
        ...


@dataclass(frozen=True, slots=True)
class _ProbationPrecheck:
    current_source: SourceRow
    previous_records: list[Record]
    recent_counts: list[int]
    already_verified: bool
    goal: str | None
    inconclusive_count_today: int
    explorer_model: str | None


@dataclass(frozen=True, slots=True)
class _ProbationCheckResult:
    fingerprint: str
    outcome: ProbationOutcome
    overlap_score: float | None = None
    grounded_canary_count: int = 0
    canary_model: str | None = None
    used_distinct_model: bool | None = None
    llm_calls: int = 0
    total_tokens: int = 0
    diff_table: list[dict[str, Any]] | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class _ExtractErrorCommit:
    updated_source: SourceRow
    final_run: RunRow
    transition: HealthTransition
    should_enqueue_repair: bool = False
    events: tuple[SSEEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class _Stage5Commit:
    updated_source: SourceRow
    final_run: RunRow
    diff: DiffOutcome
    transition: HealthTransition
    run_status: RunStatus
    changes_detected: int
    diff_bulk_summary: bool
    diff_quarantined: bool
    graduation_changed: bool
    previous_graduation_state: GraduationState
    graduation_reason: str | None
    pending_brief_id: str | None = None
    should_enqueue_repair: bool = False
    repair_trigger_reason: RepairTriggerReason | None = None
    repair_error_detail: str = ""
    events: tuple[SSEEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class _ReplayCommit:
    updated_source: SourceRow
    graduation_changed: bool
    previous_graduation_state: GraduationState
    graduation_reason: str | None
    events: tuple[SSEEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class _RebaselineCommit:
    updated_source: SourceRow
    previous_health_state: HealthState
    archived_count: int
    new_baseline_count: int
    events: tuple[SSEEvent, ...] = ()


def _remove_empty_source_snapshot_dir(base_dir: Path, source_id: str) -> None:
    """Remove an empty confined source snapshot directory without following symlinks."""
    if _SAFE_SNAPSHOT_SEGMENT_RE.fullmatch(source_id) is None:
        return
    base_root = base_dir.resolve()
    candidate = base_root / source_id
    if candidate.is_symlink() or not candidate.exists() or not candidate.is_dir():
        return
    resolved = candidate.resolve()
    if resolved == base_root or not resolved.is_relative_to(base_root):
        return
    with suppress(OSError):
        resolved.rmdir()


def _datetime_to_epoch_ms(dt: datetime) -> int:
    delta = dt - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000 + delta.microseconds // 1_000


def _compute_required_fill_rate(
    validated_records: Sequence[tuple[str, dict[str, Any]]],
    schema: RecordSchema,
    *,
    total_raw_count: int,
    fallback_fill_rate: float,
) -> float:
    denominator_records = max(total_raw_count, len(validated_records))
    if denominator_records == 0 or not validated_records:
        return 0.0
    required_fields = [field.name for field in schema.fields if field.required]
    if not required_fields:
        return fallback_fill_rate
    filled = 0
    for _, data in validated_records:
        for field_name in required_fields:
            value = data.get(field_name)
            if value is not None and (not isinstance(value, str) or bool(value.strip())):
                filled += 1
    return filled / (denominator_records * len(required_fields))


def _map_sandbox_status_to_extract_event(status: SandboxStatus) -> ExtractEventStatus:
    if status == "timeout":
        return "timeout"
    if status == "validation_error":
        return "validation_error"
    return "extractor_error"


def _drift_health(
    source: SourceRow,
    *,
    outcome: Literal["confirmed_drift", "repair_exhausted"],
    suspect_escalation_threshold: int,
) -> HealthTransition:
    """Health step for drift; an "empty for days" alert must not block the repair of a redesign."""
    only_empty_alert = source.health_state == "needs_attention" and source.empty_since is not None
    transition = compute_next_health(
        "healthy" if only_empty_alert else source.health_state,
        source.consecutive_suspect_runs,
        outcome=outcome,
        suspect_escalation_threshold=suspect_escalation_threshold,
    )
    return replace(
        transition,
        previous_state=source.health_state,
        state_changed=transition.next_state != source.health_state,
    )


def _map_anomaly_to_health_outcome(kind: AnomalyKind) -> M1RunOutcome:
    if kind == "clean":
        return "healthy_run"
    return kind


def _map_stage5_run_status(kind: AnomalyKind, next_state: HealthState) -> RunStatus:
    if next_state == "needs_attention":
        return "needs_attention"
    if kind in ("clean", "bulk_rotation"):
        return "ok"
    return "quarantined"


def _redact_host_paths(text: str) -> str:
    """Redact POSIX and Windows host filesystem paths while keeping http(s) URLs intact."""

    def _replace(match: re.Match[str]) -> str:
        url = match.group("url")
        if url is not None:
            return url
        return "<path>"

    return _URL_OR_HOST_PATH_RE.sub(_replace, text)


def _truncate_error_summary(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= _MAX_ERROR_SUMMARY_CHARS:
        return collapsed
    return collapsed[: _MAX_ERROR_SUMMARY_CHARS - 3].rstrip() + "..."


def _extract_safe_stderr_summary(stderr_tail: str, *, fallback: str) -> str:
    """Extract a single-line safe summary from sandbox stderr without tracebacks or host paths."""
    if not stderr_tail or not stderr_tail.strip():
        return fallback

    candidate_lines: list[str] = []
    in_frame = False
    for raw_line in stderr_tail.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if any(stripped.startswith(prefix) for prefix in _TRACEBACK_BANNER_PREFIXES):
            in_frame = False
            continue
        if _TRACEBACK_FRAME_RE.match(raw_line) is not None:
            in_frame = True
            continue
        if in_frame and (raw_line[0].isspace() or _CARET_LINE_RE.fullmatch(stripped) is not None):
            continue
        in_frame = False
        if _CARET_LINE_RE.fullmatch(stripped) is not None:
            continue
        candidate_lines.append(stripped)

    if not candidate_lines:
        return fallback

    summary = _truncate_error_summary(_redact_host_paths(candidate_lines[-1]))
    if not summary or summary.lower().startswith("traceback"):
        return fallback
    return summary


def _collect_llm_secrets(llm: Any, extra_secrets: Sequence[str]) -> tuple[str, ...]:
    """Collect secrets from explicit config and ``LLMRouter`` without touching ``ForbiddenLLM``."""
    collected: list[str] = [s for s in extra_secrets if isinstance(s, str) and s]
    if isinstance(llm, LLMRouter):
        for chain in llm.config.chains.values():
            for target in chain:
                raw = target.api_key.get_secret_value()
                if raw:
                    collected.append(raw)
    return tuple(dict.fromkeys(collected))


NEEDS_ATTENTION_RETRY_INTERVAL_S: int = 3600


def _compute_post_run_schedule_outcome(
    source: SourceRow,
    *,
    run_status: RunStatus,
    finished_at: datetime,
) -> tuple[int, datetime | None]:
    """Compute post-run ``(consecutive_fetch_errors, next_run_at)`` per C1.2 / n1."""
    interval_s = source.schedule_interval_s
    if run_status == "needs_attention":
        # Keep looking, so the source recovers by itself, but do not hammer a broken page.
        interval_s = max(interval_s, NEEDS_ATTENTION_RETRY_INTERVAL_S)
    if run_status == "fetch_error":
        next_fetch_errors = source.consecutive_fetch_errors + 1
        backoff_errors = next_fetch_errors
    elif run_status in ("sandbox_unavailable", "interrupted"):
        next_fetch_errors = source.consecutive_fetch_errors
        backoff_errors = 0
    else:
        next_fetch_errors = 0
        backoff_errors = 0

    next_run_at = (
        compute_next_run_at(
            finished_at,
            interval_s=interval_s,
            consecutive_fetch_errors=backoff_errors,
        )
        if source.schedule_enabled
        else None
    )
    return next_fetch_errors, next_run_at


def _summarize_sandbox_error(
    status: str,
    stderr_tail: str,
    *,
    secrets: Sequence[str] = (),
) -> str:
    """Extract a single-line safe summary from sandbox stderr without tracebacks or host paths."""
    summary = _extract_safe_stderr_summary(
        stderr_tail,
        fallback=f"Extractor failed with status={status}",
    )
    return _truncate_error_summary(redact_secrets(summary, secrets))


def _format_sandbox_unavailable_error(
    stderr_tail: str,
    *,
    secrets: Sequence[str] = (),
) -> str:
    """Format a bounded single-line ``sandbox_unavailable: <detail>`` error message."""
    fallback = "Docker sandbox is unavailable"
    detail = _extract_safe_stderr_summary(stderr_tail, fallback=fallback)
    if detail.lower().startswith("sandbox_unavailable:"):
        detail = detail[len("sandbox_unavailable:") :].strip() or fallback
    return _truncate_error_summary(redact_secrets(f"sandbox_unavailable: {detail}", secrets))


def _format_browser_unavailable_error(
    raw_detail: str,
    *,
    secrets: Sequence[str] = (),
) -> str:
    """Format a bounded single-line ``browser_unavailable: <detail>`` error message (C7/n2)."""
    fallback = "Isolated browser tier is unavailable"
    detail = _extract_safe_stderr_summary(raw_detail, fallback=fallback)
    if detail.lower().startswith("browser_unavailable:"):
        detail = detail[len("browser_unavailable:") :].strip() or fallback
    return _truncate_error_summary(redact_secrets(f"browser_unavailable: {detail}", secrets))


def _format_exception_message(
    exc: BaseException,
    *,
    secrets: Sequence[str] = (),
) -> str:
    detail = str(exc).strip()
    raw = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
    return _truncate_error_summary(redact_secrets(_redact_host_paths(raw), secrets))


def _format_canary_mismatch_detail(
    detail: str,
    *,
    secrets: Sequence[str] = (),
) -> str:
    """Format a bounded single-line ``canary_mismatch: <detail>`` failure summary (C4)."""
    fallback = "Canary verification mismatch"
    cleaned = (
        _truncate_error_summary(redact_secrets(_redact_host_paths(detail.strip()), secrets))
        if detail.strip()
        else ""
    )
    if cleaned.lower().startswith("canary_mismatch:"):
        cleaned = cleaned[len("canary_mismatch:") :].strip()
    body = cleaned or fallback
    return _truncate_error_summary(f"canary_mismatch: {body}")


def _resolve_explorer_model(conn: sqlite3.Connection, source_id: str) -> str | None:
    """Resolve explorer_model preferring the latest approved explore session (fallback: latest)."""
    approved = ExploreSessionRepository.latest_for_source(conn, source_id, state="approved")
    if approved is not None:
        return approved.explorer_model
    latest = ExploreSessionRepository.latest_for_source(conn, source_id)
    return latest.explorer_model if latest is not None else None


def _normalize_canary_result(
    fingerprint: str,
    canary: CanaryVerificationResult,
    *,
    secrets: Sequence[str] = (),
) -> _ProbationCheckResult:
    """Normalize a ``CanaryVerificationResult`` into a sanitized ``_ProbationCheckResult``."""
    normalized_model = (
        canary.canary_model.strip()
        if isinstance(canary.canary_model, str) and canary.canary_model.strip()
        else None
    )
    serialized_diff = [row.model_dump() for row in canary.diff_table] if canary.diff_table else None
    if canary.outcome == "failed":
        resolved_detail: str | None = _format_canary_mismatch_detail(canary.detail, secrets=secrets)
    else:
        stripped_detail = canary.detail.strip()
        resolved_detail = (
            _truncate_error_summary(redact_secrets(_redact_host_paths(stripped_detail), secrets))
            if stripped_detail
            else None
        )

    return _ProbationCheckResult(
        fingerprint=fingerprint,
        outcome=canary.outcome,
        overlap_score=canary.overlap_score,
        grounded_canary_count=canary.grounded_canary_count,
        canary_model=normalized_model,
        used_distinct_model=canary.used_distinct_model_from_explorer,
        llm_calls=canary.llm_calls,
        total_tokens=canary.total_tokens,
        diff_table=serialized_diff,
        detail=resolved_detail,
    )


def _open_and_verify_snapshot_reader(
    snapshot_store: SnapshotStoreProtocol,
    *,
    source_id: str,
    bundle: SnapshotBundle,
) -> SnapshotReader:
    """Open a confined ``SnapshotReader`` and verify all bundle files exist and match sha256."""
    open_reader_fn = getattr(snapshot_store, "open_reader", None)
    if not callable(open_reader_fn):
        raise SnapshotNotFoundError(
            source_id,
            bundle.bundle_id,
            f"Snapshot store does not support reading bundle {bundle.bundle_id!r}",
        )
    try:
        reader = open_reader_fn(bundle)
        if not isinstance(reader, SnapshotReader):
            raise TypeError(f"Expected SnapshotReader, got {type(reader).__name__}")
        for doc in bundle.documents:
            raw_bytes = reader.read_bytes(doc)
            if hashlib.sha256(raw_bytes).hexdigest() != doc.sha256.lower():
                raise SnapshotNotFoundError(
                    source_id,
                    bundle.bundle_id,
                    f"Snapshot bundle {bundle.bundle_id!r} document {doc.raw_bytes_path!r} "
                    "is corrupt (sha256 mismatch)",
                )
            for xhr in doc.captured_xhr:
                xhr_bytes = reader.read_bytes(xhr)
                if hashlib.sha256(xhr_bytes).hexdigest() != xhr.body_sha256.lower():
                    raise SnapshotNotFoundError(
                        source_id,
                        bundle.bundle_id,
                        f"Snapshot bundle {bundle.bundle_id!r} XHR {xhr.raw_bytes_path!r} "
                        "is corrupt (sha256 mismatch)",
                    )
    except SnapshotNotFoundError:
        raise
    except (FileNotFoundError, IsADirectoryError, OSError, ValueError, TypeError) as exc:
        raise SnapshotNotFoundError(
            source_id,
            bundle.bundle_id,
            f"Snapshot bundle {bundle.bundle_id!r} files are missing or unreadable for "
            f"source {source_id!r}",
        ) from exc
    return reader


class SourceRunOrchestrator:
    """Single-source monitoring, probation, and Analyst-dispatch pipeline orchestrator.

    Invariants:
    - Per-source non-blocking ``asyncio.Lock`` rejects overlapping runs, replays, or explores
      with ``RunAlreadyInProgressError`` instead of interleaving diffs.
    - Every SSE event is published strictly AFTER its owning ``await db.run(...)`` commits,
      carrying the source's live ``SourceRow.radar_id``.
    - Every terminal commit path (``ok``, ``fetch_error``, ``sandbox_unavailable``,
      ``extract_error``, ``quarantined``, ``needs_attention``, ``interrupted``) updates schedule
      completion bookkeeping (``consecutive_fetch_errors`` and ``next_run_at``) inside the
      terminal SQLite transaction.
    - Any unhandled exception after persisting ``runs(status="running")`` finalizes the row to
      ``status="interrupted"`` in SQLite, advances schedule state, publishes terminal
      ``run.finished(status="interrupted")`` post-commit, releases the per-source lock, and
      re-raises.
    - Stage 5 atomically persists ``radar_briefs(status="pending")`` for confirmed actionable
      changes, releases the per-source lock, and schedules background ``AnalystService``
      finalization (unless ``defer_analyst_dispatch=True`` for Radar batch consolidation).
    - Scripted, baseline, unchanged, and already-verified probation runs invoke zero LLM calls
      (verifiable via ``ForbiddenLLM``); ``AssertionError`` is never swallowed.
    """

    def __init__(
        self,
        db: Database,
        fetcher: FetcherProtocol,
        snapshot_store: SnapshotStoreProtocol,
        sandbox_runner: SandboxRunner,
        event_publisher: EventPublisher,
        *,
        llm: Any = None,
        canary_verifier: CanaryVerifierProtocol | None = None,
        analyst_service: AnalystService | None = None,
        health_canary: HealthCanaryProtocol | None = None,
        repair_service: RepairerService | None = None,
        lock_registry: SourceLockRegistry | None = None,
        secrets: Sequence[str] = (),
        secrets_provider: Callable[[], Sequence[str]] | None = None,
        clock: Callable[[], datetime] | None = None,
        suspect_escalation_threshold: int = DEFAULT_SUSPECT_ESCALATION_THRESHOLD,
        max_daily_inconclusive_canary_retries: int = (
            DEFAULT_MAX_DAILY_INCONCLUSIVE_CANARY_RETRIES
        ),
    ) -> None:
        if (
            isinstance(suspect_escalation_threshold, bool)
            or not isinstance(suspect_escalation_threshold, int)
            or suspect_escalation_threshold < 1
        ):
            raise ValueError(
                "suspect_escalation_threshold must be an integer >= 1, "
                f"got {suspect_escalation_threshold!r}"
            )
        if (
            isinstance(max_daily_inconclusive_canary_retries, bool)
            or not isinstance(max_daily_inconclusive_canary_retries, int)
            or max_daily_inconclusive_canary_retries < 1
        ):
            raise ValueError(
                "max_daily_inconclusive_canary_retries must be an integer >= 1, "
                f"got {max_daily_inconclusive_canary_retries!r}"
            )
        if isinstance(secrets, (str, bytes, bytearray)):
            raise TypeError("secrets must be a sequence of strings, not a bare str or bytes")

        self._db = db
        self._fetcher = fetcher
        self._snapshot_store = snapshot_store
        self._sandbox_runner = sandbox_runner
        self._event_publisher = event_publisher
        self._llm = llm
        self._canary_verifier = canary_verifier
        self._analyst_service = analyst_service
        self._health_canary = health_canary
        self._repair_service = repair_service
        self._static_secrets: tuple[str, ...] = _collect_llm_secrets(llm, secrets)
        self._secrets_provider = secrets_provider
        self._custom_clock = clock is not None
        self._clock: Callable[[], datetime] = (
            clock if clock is not None else lambda: datetime.now(UTC)
        )
        self._suspect_escalation_threshold = suspect_escalation_threshold
        self._max_daily_inconclusive_canary_retries = max_daily_inconclusive_canary_retries
        self._lock_registry = lock_registry if lock_registry is not None else SourceLockRegistry()

    def get_source_lock(self, source_id: str) -> asyncio.Lock:
        """Return the shared per-source ``asyncio.Lock`` (reused by Explore/Repair per C9/p5).

        Concurrency invariant:
        Callers sharing this lock MUST perform a non-blocking ``if lock.locked():`` check
        synchronously BEFORE entering ``async with lock:`` (with no ``await`` between check
        and acquire) so ``lock._waiters`` stays empty and overlapping runs, replays, or
        explores fail fast with a conflict error instead of queuing behind an in-flight task.
        """
        return self._lock_registry.get(source_id)

    def _now(self) -> datetime:
        return validate_utc_datetime(self._clock())

    def _effective_finished_at(self, started_at: datetime) -> datetime:
        now = self._now()
        return now if now >= started_at else started_at

    @staticmethod
    def _duration_ms(started_at: datetime, finished_at: datetime) -> float:
        return max(0.0, (finished_at - started_at).total_seconds() * 1000.0)

    def _new_id(self, ts: datetime) -> str:
        if self._custom_clock:
            return new_ulid(_datetime_to_epoch_ms(ts))
        return new_ulid()

    @property
    def _secrets(self) -> tuple[str, ...]:
        if self._secrets_provider is None:
            return self._static_secrets
        try:
            dynamic = tuple(self._secrets_provider())
        except Exception:
            return self._static_secrets
        if not dynamic:
            return self._static_secrets
        return tuple(dict.fromkeys((*self._static_secrets, *dynamic)))

    def _persist_event_in_tx(self, conn: sqlite3.Connection, event: SSEEvent) -> SSEEvent:
        persist_sse_event_in_tx(conn, event, secrets=self._secrets)
        return event

    def _safe_publish(self, event: SSEEvent) -> None:
        """Publish an SSE event defensively so publisher errors never corrupt committed runs."""
        try:
            self._event_publisher.publish(event)
        except AssertionError:
            raise
        except Exception:
            logger.warning(
                "Failed to publish SSE event %s for run %s (source %s)",
                event.type,
                event.run_id,
                event.source_id,
                exc_info=True,
            )

    async def run_source(
        self,
        source_id: str,
        *,
        trigger: RunTriggerKind = "manual",
        defer_analyst_dispatch: bool = False,
    ) -> RunResult:
        """Execute a full crash-safe monitoring run for ``source_id`` and return ``RunResult``."""
        if trigger not in ("manual", "scheduled"):
            raise ValueError(f"Invalid run trigger: {trigger!r}")
        if not isinstance(defer_analyst_dispatch, bool):
            raise TypeError(
                "defer_analyst_dispatch must be a bool, "
                f"got {type(defer_analyst_dispatch).__name__}"
            )

        lock = self.get_source_lock(source_id)
        if lock.locked():
            raise RunAlreadyInProgressError(source_id)

        pending_brief_id: str | None = None
        async with lock:
            result, pending_brief_id = await self._execute_locked_run(
                source_id,
                trigger=trigger,
            )

        # C3 / n2: Release per-source lock BEFORE dispatching background Analyst finalization.
        if (
            pending_brief_id is not None
            and not defer_analyst_dispatch
            and self._analyst_service is not None
        ):
            try:
                self._analyst_service.schedule_finalize_brief(pending_brief_id)
            except AssertionError:
                raise
            except Exception:
                logger.warning(
                    "Failed to schedule background Analyst finalization for pending brief %s "
                    "(source %s); startup recovery sweep will finalize it",
                    pending_brief_id,
                    source_id,
                    exc_info=True,
                )

        return result

    async def replay_source(self, source_id: str, bundle_id: str) -> ReplayVerificationResult:
        """Execute verification-only probation replay against a persisted snapshot (C2, n4)."""
        lock = self.get_source_lock(source_id)
        if lock.locked():
            raise RunAlreadyInProgressError(source_id)

        async with lock:
            return await self._execute_locked_replay(source_id, bundle_id)

    async def rebaseline_source(self, source_id: str) -> RebaselineResult:
        """Fetch live snapshot, validate schema/expectations, and atomically swap baseline (H4)."""
        lock = self.get_source_lock(source_id)
        if lock.locked():
            raise RunAlreadyInProgressError(source_id)

        async with lock:
            return await self._execute_locked_rebaseline(source_id)

    async def _cleanup_uncommitted_bundle(self, source_id: str, bundle_id: str) -> None:
        """Remove a staged snapshot bundle from disk after a pre-commit failure (n2)."""
        delete_fn = getattr(self._snapshot_store, "delete_bundle_files", None)
        if not callable(delete_fn):
            return
        try:
            await asyncio.to_thread(delete_fn, source_id, bundle_id)
            base_dir = getattr(self._snapshot_store, "base_dir", None)
            if isinstance(base_dir, Path):
                await asyncio.to_thread(_remove_empty_source_snapshot_dir, base_dir, source_id)
        except AssertionError:
            raise
        except Exception:
            logger.warning(
                "Failed to clean up uncommitted snapshot bundle %s for source %s",
                bundle_id,
                source_id,
                exc_info=True,
            )

    async def _execute_locked_rebaseline(self, source_id: str) -> RebaselineResult:
        """Execute manual rebaseline under per-source lock with zero-orphan cleanup on failure."""
        started_at = self._now()
        run_id = self._new_id(started_at)

        def _load_rebaseline_context(conn: sqlite3.Connection) -> tuple[SourceRow, SourceSpec]:
            source_row = SourceRepository.get(conn, source_id)
            if source_row is None:
                raise SourceNotFoundError(source_id)
            if source_row.graduation_state == "exploring":
                raise SourceNotReadyError(
                    source_row.source_id,
                    graduation_state="exploring",
                    message=(
                        f"Source {source_row.source_id!r} is in 'exploring' state and cannot be "
                        "rebaselined"
                    ),
                )
            if source_row.active_spec_version is None:
                raise RebaselineConflictError(
                    source_row.source_id,
                    f"Source {source_row.source_id!r} has no active SourceSpec and cannot be "
                    "rebaselined",
                )
            if source_row.health_state in ("confirmed_drift", "repairing"):
                raise RebaselineConflictError(
                    source_row.source_id,
                    f"Source {source_row.source_id!r} is in {source_row.health_state!r} state "
                    "and cannot be rebaselined while repair is active",
                )
            active_spec = SourceSpecRepository.get(
                conn, source_row.source_id, source_row.active_spec_version
            )
            if active_spec is None:
                raise SourceNotFoundError(
                    source_id,
                    f"Active SourceSpec (version {source_row.active_spec_version}) not found "
                    f"for source {source_id!r}",
                )
            return source_row, active_spec

        source, spec = await self._db.run(_load_rebaseline_context)

        # Fetch fresh live snapshot under SSRF policy (zero DB writes or disk files on failure).
        try:
            documents = await self._fetcher.fetch_plan(spec.fetch_plan)
        except FetchError as fetch_err:
            raw_fetch_err = str(fetch_err).strip() or fetch_err.code
            detail = _truncate_error_summary(redact_secrets(raw_fetch_err, self._secrets))
            raise RebaselineFetchError(
                source.source_id,
                detail,
                code=fetch_err.code,
            ) from fetch_err

        fetched_at = self._effective_finished_at(started_at)
        staged_bundle_id = self._new_id(fetched_at)
        save_task: asyncio.Task[SnapshotBundle] | None = None
        saved_bundle: SnapshotBundle | None = None
        commit_dispatched = False
        committed = False
        try:
            save_task = asyncio.create_task(
                asyncio.to_thread(
                    self._snapshot_store.save_bundle,
                    source.source_id,
                    documents,
                    fetched_at=fetched_at,
                    bundle_id=staged_bundle_id,
                )
            )
            saved_bundle = await asyncio.shield(save_task)

            sandbox_request = SandboxRequest(
                run_id=run_id,
                extractor=spec.extractor,
                snapshot=saved_bundle,
            )
            sandbox_result = await self._sandbox_runner.run(sandbox_request)

            if sandbox_result.status == "sandbox_unavailable":
                if sandbox_result.stderr_tail.strip():
                    logger.warning(
                        "Rebaseline sandbox unavailable for source %s (run %s, exit_code=%s):\n%s",
                        source.source_id,
                        run_id,
                        sandbox_result.exit_code,
                        redact_secrets(sandbox_result.stderr_tail, self._secrets),
                    )
                raise RebaselineSandboxUnavailableError(
                    source.source_id,
                    _format_sandbox_unavailable_error(
                        sandbox_result.stderr_tail,
                        secrets=self._secrets,
                    ),
                )

            if sandbox_result.status != "ok" or sandbox_result.exit_code != 0:
                if sandbox_result.stderr_tail.strip():
                    logger.warning(
                        "Rebaseline sandbox execution failed for source %s (run %s, status=%s, "
                        "exit_code=%s):\n%s",
                        source.source_id,
                        run_id,
                        sandbox_result.status,
                        sandbox_result.exit_code,
                        redact_secrets(sandbox_result.stderr_tail, self._secrets),
                    )
                raise RebaselineValidationError(
                    source.source_id,
                    _summarize_sandbox_error(
                        sandbox_result.status,
                        sandbox_result.stderr_tail,
                        secrets=self._secrets,
                    ),
                )

            validated_records, fill_rate, validation_errors = validate_record_batch(
                sandbox_result.records,
                spec.record_schema,
                spec.record_key,
            )
            if validation_errors:
                detail = _truncate_error_summary(
                    redact_secrets(
                        _redact_host_paths(f"Validation failed: {'; '.join(validation_errors)}"),
                        self._secrets,
                    )
                )
                raise RebaselineValidationError(source.source_id, detail)

            record_count = len(validated_records)
            if record_count == 0:
                if not spec.expectations.can_be_empty:
                    raise RebaselineValidationError(
                        source.source_id,
                        "Rebaseline extracted 0 records and source does not allow empty results",
                    )
                required_fill_rate = 0.0
            else:
                if record_count < spec.expectations.min_records:
                    raise RebaselineValidationError(
                        source.source_id,
                        f"Rebaseline extracted {record_count} record(s), below "
                        f"expectations.min_records ({spec.expectations.min_records})",
                    )
                required_fill_rate = _compute_required_fill_rate(
                    validated_records,
                    spec.record_schema,
                    total_raw_count=len(sandbox_result.records),
                    fallback_fill_rate=fill_rate,
                )
                effective_fill_rate = min(fill_rate, required_fill_rate)
                if effective_fill_rate < spec.expectations.min_fill_rate:
                    raise RebaselineValidationError(
                        source.source_id,
                        f"Rebaseline fill rate ({effective_fill_rate:.3f}) is below "
                        f"expectations.min_fill_rate ({spec.expectations.min_fill_rate:.3f})",
                    )

            finished_at = self._effective_finished_at(started_at)
            duration_ms = self._duration_ms(started_at, finished_at)
            bundle_to_commit = saved_bundle

            def _commit_rebaseline(conn: sqlite3.Connection) -> _RebaselineCommit:
                current_source = SourceRepository.get(conn, source.source_id)
                if current_source is None:
                    raise SourceNotFoundError(source.source_id)
                if current_source.graduation_state == "exploring":
                    raise SourceNotReadyError(
                        current_source.source_id,
                        graduation_state="exploring",
                        message=(
                            f"Source {current_source.source_id!r} is in 'exploring' state and "
                            "cannot be rebaselined"
                        ),
                    )
                if (
                    current_source.active_spec_version is None
                    or current_source.active_spec_version != spec.version
                ):
                    raise RebaselineConflictError(
                        current_source.source_id,
                        f"Source {current_source.source_id!r} active spec changed during "
                        "rebaseline",
                    )
                if current_source.health_state in ("confirmed_drift", "repairing"):
                    raise RebaselineConflictError(
                        current_source.source_id,
                        f"Source {current_source.source_id!r} is in {current_source.health_state!r}"
                        " state and cannot be rebaselined while repair is active",
                    )

                prior_records = RecordRepository.list_all(
                    conn, current_source.source_id, status="all"
                )
                prior_by_key = {rec.record_key: rec for rec in prior_records}
                new_by_key = {key: data for key, data in validated_records}
                prior_active = [rec for rec in prior_records if rec.status == "active"]
                archived_records = [rec for rec in prior_active if rec.record_key not in new_by_key]
                archived_keys = [rec.record_key for rec in archived_records]

                records_to_upsert: list[Record] = [
                    Record(
                        record_key=prev.record_key,
                        data=copy.deepcopy(prev.data),
                        status="gone",
                        first_seen=prev.first_seen,
                        last_seen=prev.last_seen,
                    )
                    for prev in archived_records
                ]
                for position, (key, data) in enumerate(validated_records):
                    prev_existing = prior_by_key.get(key)
                    first_seen = (
                        prev_existing.first_seen if prev_existing is not None else finished_at
                    )
                    last_seen = (
                        max(finished_at, prev_existing.last_seen)
                        if prev_existing is not None
                        else finished_at
                    )
                    records_to_upsert.append(
                        Record(
                            record_key=key,
                            data=copy.deepcopy(data),
                            status="active",
                            first_seen=first_seen,
                            last_seen=last_seen,
                            position=position,
                        )
                    )

                if records_to_upsert:
                    RecordRepository.upsert_many(conn, current_source.source_id, records_to_upsert)

                # n1: Delete feedback ONLY for archived keys; preserve surviving-key feedback.
                FeedbackRepository.delete_for_source_keys(
                    conn, current_source.source_id, archived_keys
                )

                # n2: Persist the rebaseline snapshot row atomically alongside records & source.
                SnapshotRepository.insert(conn, bundle_to_commit)

                recent_counts = RunRepository.recent_healthy_record_counts(
                    conn, current_source.source_id, limit=_ROLLING_MEDIAN_WINDOW
                )
                rolling_median = float(statistics.median(recent_counts)) if recent_counts else None
                prior_active_keys = {rec.record_key for rec in prior_active}
                key_overlap: float | None = (
                    len(prior_active_keys & new_by_key.keys()) / len(prior_active_keys)
                    if prior_active_keys
                    else None
                )
                health_metrics = HealthMetrics(
                    record_count=record_count,
                    rolling_median=rolling_median,
                    key_overlap=key_overlap,
                    required_fill_rate=required_fill_rate,
                    dom_fingerprint=None,
                    health_state="healthy",
                    graduation_state=current_source.graduation_state,
                )

                rebaseline_run = RunRow(
                    run_id=run_id,
                    source_id=current_source.source_id,
                    spec_version=spec.version,
                    status="ok",
                    started_at=started_at,
                    finished_at=finished_at,
                    duration_ms=duration_ms,
                    records_extracted=record_count,
                    changes_detected=0,
                    llm_calls=0,
                    total_tokens=0,
                    health_metrics=health_metrics,
                    error_message=None,
                )
                RunRepository.insert(conn, rebaseline_run)

                # Non-actionable audit event (kind="incident" is ignored by Analyst).
                audit_event = ChangeEvent(
                    event_id=self._new_id(finished_at),
                    source_id=current_source.source_id,
                    run_id=run_id,
                    record_key=None,
                    kind="incident",
                    changed_fields=[],
                    before=None,
                    after={
                        "reason": "manual_rebaseline",
                        "archived_count": len(archived_keys),
                        "new_baseline_count": record_count,
                    },
                    quarantined=False,
                    created_at=finished_at,
                )
                ChangeEventRepository.insert(conn, audit_event)

                next_fetch_errors, next_run_at = _compute_post_run_schedule_outcome(
                    current_source,
                    run_status="ok",
                    finished_at=finished_at,
                )
                updated_at = max(
                    finished_at,
                    current_source.created_at,
                    current_source.updated_at,
                )
                updated_source = current_source.model_copy(
                    update={
                        "baseline_established": True,
                        "health_state": "healthy",
                        "consecutive_suspect_runs": 0,
                        "repair_attempts_for_incident": 0,
                        "empty_since": None,
                        "consecutive_fetch_errors": next_fetch_errors,
                        "last_run_at": finished_at,
                        "last_healthy_at": finished_at,
                        "last_healthy_bundle_id": bundle_to_commit.bundle_id,
                        "next_run_at": next_run_at,
                        "updated_at": updated_at,
                    }
                )
                SourceRepository.update(conn, updated_source)

                rebaseline_events: list[SSEEvent] = []
                if current_source.health_state != "healthy":
                    rebaseline_events.append(
                        self._persist_event_in_tx(
                            conn,
                            make_health_changed_event(
                                updated_source.source_id,
                                run_id,
                                previous_state=current_source.health_state,
                                new_state="healthy",
                                reason="manual_rebaseline",
                                consecutive_suspect_runs=0,
                                radar_id=updated_source.radar_id,
                                now=finished_at,
                            ),
                        )
                    )
                rebaseline_events.append(
                    self._persist_event_in_tx(
                        conn,
                        make_run_finished_event(
                            updated_source.source_id,
                            run_id,
                            status="ok",
                            records_extracted=record_count,
                            changes_detected=0,
                            health_state="healthy",
                            is_stale=False,
                            duration_ms=duration_ms,
                            radar_id=updated_source.radar_id,
                            now=finished_at,
                        ),
                    )
                )

                return _RebaselineCommit(
                    updated_source=updated_source,
                    previous_health_state=current_source.health_state,
                    archived_count=len(archived_keys),
                    new_baseline_count=record_count,
                    events=tuple(rebaseline_events),
                )

            commit_dispatched = True
            commit = await self._db.run(_commit_rebaseline)
            committed = True
        except BaseException:
            if not committed and save_task is not None:
                settled_bundle = saved_bundle
                if not save_task.done():
                    try:
                        settled_bundle = await asyncio.shield(save_task)
                    except AssertionError:
                        raise
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        settled_bundle = None
                elif not save_task.cancelled():
                    if save_task.exception() is None:
                        settled_bundle = save_task.result()

                bundle_ids_to_clean: list[str] = []
                if settled_bundle is not None:
                    bundle_ids_to_clean.append(settled_bundle.bundle_id)
                if staged_bundle_id not in bundle_ids_to_clean:
                    bundle_ids_to_clean.append(staged_bundle_id)

                for bundle_id_to_clean in bundle_ids_to_clean:
                    should_cleanup = True
                    if commit_dispatched:

                        def _is_snapshot_committed(
                            conn: sqlite3.Connection,
                            *,
                            target_bundle_id: str = bundle_id_to_clean,
                        ) -> bool:
                            return SnapshotRepository.get(conn, target_bundle_id) is not None

                        try:
                            snapshot_committed = await self._db.run(_is_snapshot_committed)
                        except AssertionError:
                            raise
                        except BaseException:
                            should_cleanup = False
                        else:
                            should_cleanup = not snapshot_committed
                    if should_cleanup:
                        await self._cleanup_uncommitted_bundle(
                            source.source_id,
                            bundle_id_to_clean,
                        )
            raise

        # Post-commit SSE strictly after SQLite transaction commits (never wakes AnalystService).
        for evt in commit.events:
            self._safe_publish(evt)

        # Best-effort snapshot retention prune preserving last_healthy_bundle_id.
        await self._best_effort_prune(
            commit.updated_source.source_id,
            now=finished_at,
            last_healthy_bundle_id=commit.updated_source.last_healthy_bundle_id,
        )

        return RebaselineResult(
            source=commit.updated_source,
            run_id=run_id,
            bundle_id=saved_bundle.bundle_id,
            archived_count=commit.archived_count,
            new_baseline_count=commit.new_baseline_count,
        )

    async def _execute_locked_replay(
        self,
        source_id: str,
        bundle_id: str,
    ) -> ReplayVerificationResult:
        """Run verification-only replay under the per-source lock with zero run/record writes."""

        def _load_replay_context(
            conn: sqlite3.Connection,
        ) -> tuple[SourceRow, SourceSpec, SnapshotBundle, str | None, str | None]:
            source_row = SourceRepository.get(conn, source_id)
            if source_row is None:
                raise SourceNotFoundError(source_id)
            if source_row.health_state in ("confirmed_drift", "repairing"):
                raise SourceRepairInProgressError(
                    source_row.source_id,
                    health_state=source_row.health_state,
                )
            if source_row.graduation_state != "probation":
                raise SourceNotReadyError(
                    source_row.source_id,
                    graduation_state=source_row.graduation_state,
                    message=(
                        f"Source {source_row.source_id!r} is in {source_row.graduation_state!r} "
                        "state and cannot be replayed (probation required)"
                    ),
                )
            if source_row.active_spec_version is None:
                raise SourceNotFoundError(
                    source_id,
                    f"Active SourceSpec (version None) not found for source {source_id!r}",
                )
            active_spec = SourceSpecRepository.get(
                conn, source_row.source_id, source_row.active_spec_version
            )
            if active_spec is None:
                raise SourceNotFoundError(
                    source_id,
                    f"Active SourceSpec (version {source_row.active_spec_version}) not found "
                    f"for source {source_id!r}",
                )
            snap_row = SnapshotRepository.get(conn, bundle_id)
            if snap_row is None or snap_row.source_id != source_row.source_id:
                raise SnapshotNotFoundError(source_row.source_id, bundle_id)
            explorer_model = _resolve_explorer_model(conn, source_row.source_id)
            goal = ExploreSessionRepository.latest_goal(conn, source_row.source_id)
            return source_row, active_spec, snap_row.bundle, explorer_model, goal

        source, spec, bundle, explorer_model, goal = await self._db.run(_load_replay_context)
        reader = await asyncio.to_thread(
            _open_and_verify_snapshot_reader,
            self._snapshot_store,
            source_id=source.source_id,
            bundle=bundle,
        )

        # Execute sandbox extractor deterministically against the persisted snapshot (ZERO fetch).
        sandbox_request = SandboxRequest(
            run_id=f"rpl-{uuid4().hex[:16]}",
            extractor=spec.extractor,
            snapshot=bundle,
        )
        sandbox_result = await self._sandbox_runner.run(sandbox_request)

        inconclusive_detail: str | None = None
        validated_records: list[tuple[str, dict[str, Any]]] = []
        if sandbox_result.status != "ok":
            if sandbox_result.stderr_tail.strip():
                logger.warning(
                    "Replay sandbox execution failed for source %s (bundle %s, status=%s, "
                    "exit_code=%s):\n%s",
                    source.source_id,
                    bundle.bundle_id,
                    sandbox_result.status,
                    sandbox_result.exit_code,
                    redact_secrets(sandbox_result.stderr_tail, self._secrets),
                )
            if sandbox_result.status == "sandbox_unavailable":
                inconclusive_detail = _format_sandbox_unavailable_error(
                    sandbox_result.stderr_tail,
                    secrets=self._secrets,
                )
            else:
                inconclusive_detail = _summarize_sandbox_error(
                    sandbox_result.status,
                    sandbox_result.stderr_tail,
                    secrets=self._secrets,
                )
        else:
            validated_records, _, validation_errors = validate_record_batch(
                sandbox_result.records,
                spec.record_schema,
                spec.record_key,
            )
            if validation_errors:
                inconclusive_detail = _truncate_error_summary(
                    redact_secrets(
                        _redact_host_paths(f"Validation failed: {'; '.join(validation_errors)}"),
                        self._secrets,
                    )
                )
            elif not validated_records:
                inconclusive_detail = "Extractor returned 0 records on replay"

        if inconclusive_detail is not None:
            empty_fingerprint = compute_record_set_fingerprint([], spec.record_schema)
            recorded_at = self._now()

            def _record_inconclusive(conn: sqlite3.Connection) -> SourceRow:
                current_source = SourceRepository.get(conn, source.source_id)
                if current_source is None:
                    raise SourceNotFoundError(source.source_id)
                if current_source.health_state in ("confirmed_drift", "repairing"):
                    raise SourceRepairInProgressError(
                        current_source.source_id,
                        health_state=current_source.health_state,
                    )
                if (
                    current_source.graduation_state != "probation"
                    or current_source.active_spec_version != spec.version
                ):
                    raise SourceNotReadyError(
                        current_source.source_id,
                        graduation_state=current_source.graduation_state,
                    )
                ProbationVerificationRepository.insert(
                    conn,
                    ProbationVerificationRow(
                        verification_id=self._new_id(recorded_at),
                        source_id=current_source.source_id,
                        spec_version=spec.version,
                        run_id=None,
                        bundle_id=bundle.bundle_id,
                        record_set_fingerprint=empty_fingerprint,
                        outcome="inconclusive",
                        llm_calls=0,
                        total_tokens=0,
                        detail=inconclusive_detail,
                        created_at=recorded_at,
                    ),
                )
                return current_source

            current_source = await self._db.run(_record_inconclusive)
            return ReplayVerificationResult(
                source_id=current_source.source_id,
                bundle_id=bundle.bundle_id,
                spec_version=spec.version,
                outcome="inconclusive",
                probation_verified_runs=current_source.probation_verified_runs,
                probation_required_runs=current_source.probation_required_runs,
                graduation_state=current_source.graduation_state,
                overlap_score=None,
                grounded_canary_count=0,
                llm_calls=0,
                total_tokens=0,
                detail=inconclusive_detail,
            )

        fingerprint = compute_record_set_fingerprint(validated_records, spec.record_schema)
        skip_detail = "Record set fingerprint already verified for this spec version"

        def _check_or_record_unchanged(conn: sqlite3.Connection) -> tuple[SourceRow, bool]:
            current_source = SourceRepository.get(conn, source.source_id)
            if current_source is None:
                raise SourceNotFoundError(source.source_id)
            if (
                current_source.graduation_state != "probation"
                or current_source.active_spec_version != spec.version
            ):
                raise SourceNotReadyError(
                    current_source.source_id,
                    graduation_state=current_source.graduation_state,
                )
            already_verified = ProbationVerificationRepository.has_verified_fingerprint(
                conn,
                current_source.source_id,
                spec.version,
                fingerprint,
            )
            if already_verified:
                if not ProbationVerificationRepository.is_latest_unchanged_skipped(
                    conn,
                    source_id=current_source.source_id,
                    spec_version=spec.version,
                    record_set_fingerprint=fingerprint,
                ):
                    skipped_at = self._now()
                    ProbationVerificationRepository.insert(
                        conn,
                        ProbationVerificationRow(
                            verification_id=self._new_id(skipped_at),
                            source_id=current_source.source_id,
                            spec_version=spec.version,
                            run_id=None,
                            bundle_id=bundle.bundle_id,
                            record_set_fingerprint=fingerprint,
                            outcome="unchanged_skipped",
                            llm_calls=0,
                            total_tokens=0,
                            detail=skip_detail,
                            created_at=skipped_at,
                        ),
                    )
            return current_source, already_verified

        current_source, already_verified = await self._db.run(_check_or_record_unchanged)
        if already_verified:
            return ReplayVerificationResult(
                source_id=current_source.source_id,
                bundle_id=bundle.bundle_id,
                spec_version=spec.version,
                outcome="unchanged_skipped",
                probation_verified_runs=current_source.probation_verified_runs,
                probation_required_runs=current_source.probation_required_runs,
                graduation_state=current_source.graduation_state,
                overlap_score=None,
                grounded_canary_count=0,
                llm_calls=0,
                total_tokens=0,
                detail=skip_detail,
            )

        # Invoke independent Canary strictly OUTSIDE db.run (C4, m1).
        verifier: CanaryVerifierProtocol = (
            self._canary_verifier
            if self._canary_verifier is not None
            else CanaryVerifier(
                llm=self._llm,
                sandbox_runner=self._sandbox_runner,
                secrets=self._secrets,
            )
        )
        try:
            canary = await verifier.verify(
                source_id=source.source_id,
                bundle=bundle,
                reader=reader,
                schema=spec.record_schema,
                record_key=spec.record_key,
                extractor_records=validated_records,
                budget_key=f"source:{source.source_id}",
                explorer_model=explorer_model,
                goal=goal,
            )
        except LLMRouterError as exc:
            canary = CanaryVerificationResult(
                outcome="inconclusive",
                detail=_format_exception_message(exc, secrets=self._secrets),
            )

        canary_check = _normalize_canary_result(fingerprint, canary, secrets=self._secrets)
        finished_at = self._now()

        def _commit_replay(conn: sqlite3.Connection) -> _ReplayCommit:
            latest_source = SourceRepository.get(conn, source.source_id)
            if latest_source is None:
                raise SourceNotFoundError(source.source_id)
            if latest_source.health_state in ("confirmed_drift", "repairing"):
                raise SourceRepairInProgressError(
                    latest_source.source_id,
                    health_state=latest_source.health_state,
                )
            if (
                latest_source.graduation_state != "probation"
                or latest_source.active_spec_version != spec.version
            ):
                raise SourceNotReadyError(
                    latest_source.source_id,
                    graduation_state=latest_source.graduation_state,
                )

            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id=self._new_id(finished_at),
                    source_id=latest_source.source_id,
                    spec_version=spec.version,
                    run_id=None,
                    bundle_id=bundle.bundle_id,
                    record_set_fingerprint=canary_check.fingerprint,
                    outcome=canary_check.outcome,
                    overlap_score=canary_check.overlap_score,
                    grounded_canary_count=canary_check.grounded_canary_count,
                    canary_model=canary_check.canary_model,
                    used_distinct_model=canary_check.used_distinct_model,
                    llm_calls=canary_check.llm_calls,
                    total_tokens=canary_check.total_tokens,
                    diff_table=canary_check.diff_table,
                    detail=canary_check.detail,
                    created_at=finished_at,
                ),
            )

            updated_source = latest_source
            graduation_reason: str | None = None

            if canary_check.outcome == "verified":
                SnapshotRepository.pin(conn, bundle.bundle_id)
                verified_count = ProbationVerificationRepository.count_distinct_verified(
                    conn,
                    latest_source.source_id,
                    spec.version,
                )
                next_state: GraduationState = (
                    "scripted"
                    if verified_count >= latest_source.probation_required_runs
                    else latest_source.graduation_state
                )
                graduation_reason = (
                    f"probation_graduated ({verified_count}/"
                    f"{latest_source.probation_required_runs})"
                    if next_state == "scripted"
                    else f"probation_verified ({verified_count}/"
                    f"{latest_source.probation_required_runs})"
                )
                updated_source = latest_source.model_copy(
                    update={
                        "graduation_state": next_state,
                        "probation_verified_runs": verified_count,
                        "updated_at": max(
                            finished_at,
                            latest_source.created_at,
                            latest_source.updated_at,
                        ),
                    }
                )
                SourceRepository.update(conn, updated_source)
            elif canary_check.outcome == "failed":
                SnapshotRepository.pin(conn, bundle.bundle_id)
                failure_detail = canary_check.detail or _format_canary_mismatch_detail("")
                graduation_reason = failure_detail
                updated_source = latest_source.model_copy(
                    update={
                        "graduation_state": "exploring",
                        "probation_verified_runs": 0,
                        "updated_at": max(
                            finished_at,
                            latest_source.created_at,
                            latest_source.updated_at,
                        ),
                    }
                )
                SourceRepository.update(conn, updated_source)

            graduation_changed = (
                updated_source.graduation_state != latest_source.graduation_state
                or updated_source.probation_verified_runs != latest_source.probation_verified_runs
            )
            if graduation_changed and graduation_reason is None:
                graduation_reason = "probation_updated"

            replay_events: list[SSEEvent] = []
            if graduation_changed:
                replay_events.append(
                    self._persist_event_in_tx(
                        conn,
                        make_graduation_changed_event(
                            source.source_id,
                            previous_state=latest_source.graduation_state,
                            new_state=updated_source.graduation_state,
                            probation_verified_runs=updated_source.probation_verified_runs,
                            probation_required_runs=updated_source.probation_required_runs,
                            reason=graduation_reason or "probation_updated",
                            run_id=None,
                            radar_id=updated_source.radar_id,
                            now=finished_at,
                        ),
                    )
                )

            return _ReplayCommit(
                updated_source=updated_source,
                graduation_changed=graduation_changed,
                previous_graduation_state=latest_source.graduation_state,
                graduation_reason=graduation_reason,
                events=tuple(replay_events),
            )

        replay_commit = await self._db.run(_commit_replay)

        for evt in replay_commit.events:
            self._safe_publish(evt)

        return ReplayVerificationResult(
            source_id=replay_commit.updated_source.source_id,
            bundle_id=bundle.bundle_id,
            spec_version=spec.version,
            outcome=canary_check.outcome,
            probation_verified_runs=replay_commit.updated_source.probation_verified_runs,
            probation_required_runs=replay_commit.updated_source.probation_required_runs,
            graduation_state=replay_commit.updated_source.graduation_state,
            overlap_score=canary_check.overlap_score,
            grounded_canary_count=canary_check.grounded_canary_count,
            llm_calls=canary_check.llm_calls,
            total_tokens=canary_check.total_tokens,
            detail=canary_check.detail or "",
        )

    async def trigger_manual_repair(self, source_id: str) -> ManualRepairStartResult:
        """Start a fresh manual self-healing incident (C4, p3) returning 202 acceptance."""
        if self._repair_service is None:
            raise RepairNotConfiguredError()

        lock = self.get_source_lock(source_id)
        if lock.locked():
            raise RunAlreadyInProgressError(source_id)

        async with lock:
            queued_at = self._now()
            utc_day = queued_at.strftime("%Y-%m-%d")

            def _prepare_manual_repair(
                conn: sqlite3.Connection,
            ) -> tuple[SourceRow, HealthState, int, str, int, str | None, int, str, SSEEvent]:
                source = SourceRepository.get(conn, source_id)
                if source is None:
                    raise SourceNotFoundError(source_id)
                if source.graduation_state == "exploring" or source.active_spec_version is None:
                    raise RepairConflictError(
                        source_id,
                        f"Source {source_id!r} cannot be repaired while exploring or without an "
                        "active SourceSpec",
                    )
                spec = SourceSpecRepository.get(conn, source.source_id, source.active_spec_version)
                if spec is None:
                    raise SourceNotFoundError(
                        source_id,
                        f"Active SourceSpec (version {source.active_spec_version}) not found",
                    )
                if spec.extractor.kind != "code":
                    raise RepairBuiltinUnsupportedError(source_id)
                if source.health_state in ("confirmed_drift", "repairing"):
                    raise SourceRepairInProgressError(
                        source.source_id,
                        health_state=source.health_state,
                    )
                if source.health_state not in ("needs_attention", "suspect"):
                    raise RepairConflictError(
                        source_id,
                        f"Source {source_id!r} is in {source.health_state!r} state and does not "
                        "need repair",
                    )
                if RepairAttemptRepository.get_running_for_source(conn, source.source_id):
                    raise SourceRepairInProgressError(
                        source.source_id,
                        health_state="repairing",
                    )

                used_today = RepairAttemptRepository.count_for_day(
                    conn, source_id=source.source_id, day_utc=utc_day
                )
                if used_today >= MAX_DAILY_REPAIR_ATTEMPTS:
                    raise RepairConflictError(
                        source_id,
                        f"Daily repair limit reached ({used_today}/{MAX_DAILY_REPAIR_ATTEMPTS}) "
                        f"for source {source_id!r}",
                    )

                snapshots = SnapshotRepository.list_for_source(conn, source.source_id)
                if not snapshots:
                    raise RepairConflictError(
                        source_id,
                        f"No stored snapshot available to repair source {source_id!r}",
                    )
                broken_bundle_id = snapshots[0].bundle_id

                latest_run = RunRepository.latest_for_source(conn, source.source_id)
                latest_run_id = latest_run.run_id if latest_run is not None else None
                broken_count = latest_run.records_extracted if latest_run is not None else 0
                broken_detail = (
                    latest_run.error_message
                    if latest_run is not None and latest_run.error_message
                    else "Manual repair requested"
                )

                prev_health = source.health_state
                # C4 + p3: reset per-incident counter and queue via unified confirmed_drift state.
                updated_source = source.model_copy(
                    update={
                        "health_state": "confirmed_drift",
                        "repair_attempts_for_incident": 0,
                        "updated_at": max(queued_at, source.created_at, source.updated_at),
                    }
                )
                SourceRepository.update(conn, updated_source)
                queued_event = self._persist_event_in_tx(
                    conn,
                    make_health_changed_event(
                        updated_source.source_id,
                        None,
                        previous_state=prev_health,
                        new_state="confirmed_drift",
                        reason="manual_repair_queued",
                        consecutive_suspect_runs=updated_source.consecutive_suspect_runs,
                        radar_id=updated_source.radar_id,
                        now=queued_at,
                    ),
                )
                return (
                    updated_source,
                    prev_health,
                    spec.version,
                    broken_bundle_id,
                    used_today,
                    latest_run_id,
                    broken_count,
                    broken_detail,
                    queued_event,
                )

            (
                updated_source,
                prev_health,
                from_spec_version,
                broken_bundle_id,
                used_today,
                latest_run_id,
                broken_count,
                broken_detail,
                queued_event,
            ) = await self._db.run(_prepare_manual_repair)

            enqueued = self._repair_service.enqueue_repair(
                source_id=updated_source.source_id,
                from_spec_version=from_spec_version,
                broken_bundle_id=broken_bundle_id,
                trigger_reason="manual",
                run_id=latest_run_id,
                broken_extracted_count=broken_count,
                broken_error_detail=broken_detail,
                last_healthy_bundle_id=updated_source.last_healthy_bundle_id,
            )
            if not enqueued:

                def _revert(conn: sqlite3.Connection) -> None:
                    cur = SourceRepository.get(conn, updated_source.source_id)
                    if cur is not None and cur.health_state == "confirmed_drift":
                        SourceRepository.update(
                            conn,
                            cur.model_copy(
                                update={
                                    "health_state": prev_health,
                                    "updated_at": max(self._now(), cur.created_at, cur.updated_at),
                                }
                            ),
                        )
                    conn.execute(
                        "DELETE FROM run_events WHERE event_id = ?",
                        (queued_event.event_id,),
                    )

                await self._db.run(_revert)
                raise RepairConflictError(
                    source_id,
                    f"Repair service could not queue repair for source {source_id!r}",
                )

            self._safe_publish(queued_event)
            return ManualRepairStartResult(
                source_id=updated_source.source_id,
                health_state="confirmed_drift",
                from_spec_version=from_spec_version,
                broken_bundle_id=broken_bundle_id,
                repair_attempts_today=used_today,
                max_daily_repair_attempts=MAX_DAILY_REPAIR_ATTEMPTS,
                queued_at=queued_at,
            )

    async def _settle_declined_auto_repair(
        self,
        *,
        source_id: str,
        run_id: str,
        trigger_reason: RepairTriggerReason,
        previous_transition: HealthTransition,
        final_run: RunRow,
        finished_at: datetime,
    ) -> tuple[SourceRow | None, RunRow, HealthTransition]:
        """Fallback when automatic enqueue_repair returns False (e.g. shutting down; I1/W2)."""

        def _tx(conn: sqlite3.Connection) -> tuple[SourceRow | None, RunRow, SSEEvent | None]:
            cur = SourceRepository.get(conn, source_id)
            if cur is None or cur.health_state != "confirmed_drift":
                return cur, final_run, None
            updated_source = cur.model_copy(
                update={
                    "health_state": "needs_attention",
                    "updated_at": max(finished_at, cur.created_at, cur.updated_at),
                }
            )
            SourceRepository.update(conn, updated_source)
            updated_metrics = (
                final_run.health_metrics.model_copy(update={"health_state": "needs_attention"})
                if final_run.health_metrics is not None
                else None
            )
            updated_run = final_run.model_copy(
                update={
                    "status": "needs_attention",
                    "health_metrics": updated_metrics,
                }
            )
            RunRepository.update(conn, updated_run)
            incident = ChangeEvent(
                event_id=self._new_id(finished_at),
                source_id=source_id,
                run_id=run_id,
                record_key=None,
                kind="incident",
                changed_fields=[],
                before=None,
                after={
                    "reason": "repair_budget_exhausted",
                    "trigger_reason": trigger_reason,
                    "detail": "repair_enqueue_declined",
                },
                quarantined=True,
                created_at=finished_at,
            )
            ChangeEventRepository.insert_many(conn, [incident])
            insert_incident_alert_in_tx(conn, incident)
            declined_event = self._persist_event_in_tx(
                conn,
                make_health_changed_event(
                    source_id,
                    run_id,
                    previous_state="confirmed_drift",
                    new_state="needs_attention",
                    reason="repair_enqueue_declined",
                    consecutive_suspect_runs=updated_source.consecutive_suspect_runs,
                    radar_id=updated_source.radar_id,
                    now=finished_at,
                ),
            )
            return updated_source, updated_run, declined_event

        updated_source, updated_run, declined_event = await self._db.run(_tx)
        if declined_event is not None:
            self._safe_publish(declined_event)
        if updated_source is None or updated_source.health_state != "needs_attention":
            return updated_source, updated_run, previous_transition
        settled_transition = HealthTransition(
            previous_state=previous_transition.previous_state,
            next_state="needs_attention",
            next_consecutive_suspect=previous_transition.next_consecutive_suspect,
            is_stale=True,
            state_changed=(previous_transition.previous_state != "needs_attention"),
            emit_escalation_event=True,
            reason="repair_enqueue_declined",
        )
        return updated_source, updated_run, settled_transition

    async def _evaluate_health_canary_outside_tx(
        self,
        *,
        source: SourceRow,
        spec: SourceSpec,
        run_id: str,
        bundle: SnapshotBundle,
        validated_records: Sequence[tuple[str, dict[str, Any]]],
        preview_now: datetime,
    ) -> HealthCanaryResult | None:
        """Run Stage 4.5b Health Canary outside ``db.run`` when low/zero-record anomaly hits."""
        if self._health_canary is None or spec.extractor.kind != "code":
            return None

        def _load_preview(
            conn: sqlite3.Connection,
        ) -> tuple[SourceRow | None, list[Record], list[int], SnapshotBundle | None]:
            cur = SourceRepository.get(conn, source.source_id)
            if cur is None:
                return None, [], [], None
            prev_recs = RecordRepository.list_all(conn, cur.source_id, status="all")
            recent = RunRepository.recent_healthy_record_counts(
                conn, cur.source_id, limit=_ROLLING_MEDIAN_WINDOW
            )
            healthy_bundle: SnapshotBundle | None = None
            if cur.last_healthy_bundle_id is not None:
                snap = SnapshotRepository.get(conn, cur.last_healthy_bundle_id)
                if snap is not None and snap.source_id == cur.source_id:
                    healthy_bundle = snap.bundle
            return cur, prev_recs, recent, healthy_bundle

        (
            current_source,
            previous_records,
            recent_counts,
            healthy_bundle,
        ) = await self._db.run(_load_preview)
        if (
            current_source is None
            or not current_source.baseline_established
            or current_source.active_spec_version != spec.version
        ):
            return None

        rolling_median = float(statistics.median(recent_counts)) if recent_counts else None
        preview_diff = compute_record_diff(
            previous_records,
            validated_records,
            schema=spec.record_schema,
            source_id=current_source.source_id,
            run_id=run_id,
            now=preview_now,
            baseline_established=current_source.baseline_established,
            alert_on_gone=current_source.notify_on_gone,
        )
        preview_decision = evaluate_run_anomaly(
            previous_records,
            validated_records,
            preview_diff,
            schema=spec.record_schema,
            record_key=spec.record_key,
            expectations=spec.expectations,
            baseline_established=current_source.baseline_established,
            rolling_median_count=rolling_median,
            source_id=current_source.source_id,
            run_id=run_id,
            now=preview_now,
        )
        if preview_decision.kind != "low_record_suspect":
            return None

        open_reader_fn = getattr(self._snapshot_store, "open_reader", None)
        if not callable(open_reader_fn):
            return None

        reader: SnapshotReader = await asyncio.to_thread(open_reader_fn, bundle)
        baseline_reader: SnapshotReader | None = None
        if healthy_bundle is not None:
            try:
                baseline_reader = await asyncio.to_thread(open_reader_fn, healthy_bundle)
            except (OSError, ValueError):
                baseline_reader = None  # pruned from disk: decide without the layout check
        return await self._health_canary.evaluate(
            source_id=current_source.source_id,
            spec_version=spec.version,
            reader=reader,
            schema=spec.record_schema,
            expectations=spec.expectations,
            extracted_count=len(validated_records),
            budget_key=f"source:{current_source.source_id}",
            fetch_tier=spec.fetch_plan.tier,
            baseline_reader=baseline_reader,
            stored_keys=frozenset(r.record_key for r in previous_records if r.status == "active"),
            extracted_keys=frozenset(key for key, _ in validated_records),
            record_key=spec.record_key,
        )

    async def _evaluate_probation_outside_tx(
        self,
        *,
        source: SourceRow,
        spec: SourceSpec,
        run_id: str,
        bundle: SnapshotBundle,
        validated_records: Sequence[tuple[str, dict[str, Any]]],
        preview_now: datetime,
    ) -> _ProbationCheckResult | None:
        """Run Stage 4.5 probation fingerprint lookup & independent Canary outside ``db.run``."""
        fingerprint = compute_record_set_fingerprint(validated_records, spec.record_schema)
        utc_day = validate_utc_datetime(preview_now).strftime("%Y-%m-%d")

        def _load_precheck(conn: sqlite3.Connection) -> _ProbationPrecheck:
            current_source = SourceRepository.get(conn, source.source_id)
            if current_source is None:
                raise SourceNotFoundError(source.source_id)
            previous_records = RecordRepository.list_all(
                conn, current_source.source_id, status="all"
            )
            recent_counts = RunRepository.recent_healthy_record_counts(
                conn, current_source.source_id, limit=_ROLLING_MEDIAN_WINDOW
            )
            already_verified = ProbationVerificationRepository.has_verified_fingerprint(
                conn,
                current_source.source_id,
                spec.version,
                fingerprint,
            )
            inconclusive_count_today = ProbationVerificationRepository.count_inconclusive_for_day(
                conn,
                source_id=current_source.source_id,
                spec_version=spec.version,
                record_set_fingerprint=fingerprint,
                day_utc=utc_day,
            )
            explorer_model = _resolve_explorer_model(conn, current_source.source_id)
            return _ProbationPrecheck(
                current_source=current_source,
                previous_records=previous_records,
                recent_counts=recent_counts,
                already_verified=already_verified,
                inconclusive_count_today=inconclusive_count_today,
                explorer_model=explorer_model,
                goal=ExploreSessionRepository.latest_goal(conn, current_source.source_id),
            )

        precheck = await self._db.run(_load_precheck)
        if (
            precheck.current_source.graduation_state != "probation"
            or precheck.current_source.active_spec_version != spec.version
        ):
            return None

        rolling_median = (
            float(statistics.median(precheck.recent_counts)) if precheck.recent_counts else None
        )
        preview_diff = compute_record_diff(
            precheck.previous_records,
            validated_records,
            schema=spec.record_schema,
            source_id=precheck.current_source.source_id,
            run_id=run_id,
            now=preview_now,
            baseline_established=precheck.current_source.baseline_established,
            alert_on_gone=precheck.current_source.notify_on_gone,
        )
        preview_decision = evaluate_run_anomaly(
            precheck.previous_records,
            validated_records,
            preview_diff,
            schema=spec.record_schema,
            record_key=spec.record_key,
            expectations=spec.expectations,
            baseline_established=precheck.current_source.baseline_established,
            rolling_median_count=rolling_median,
            source_id=precheck.current_source.source_id,
            run_id=run_id,
            now=preview_now,
        )
        if not preview_decision.apply_diff:
            return None

        if precheck.already_verified:
            return _ProbationCheckResult(
                fingerprint=fingerprint,
                outcome="unchanged_skipped",
                detail="Record set fingerprint already verified for this spec version",
            )

        # C8: Daily per-fingerprint inconclusive Canary cap — skip LLM AND do not insert extra row.
        if precheck.inconclusive_count_today >= self._max_daily_inconclusive_canary_retries:
            logger.info(
                "Skipping Canary for source %s (spec v%d): daily inconclusive cap (%d/%d) reached "
                "for UTC day %s",
                precheck.current_source.source_id,
                spec.version,
                precheck.inconclusive_count_today,
                self._max_daily_inconclusive_canary_retries,
                utc_day,
            )
            return None

        open_reader_fn = getattr(self._snapshot_store, "open_reader", None)
        if not callable(open_reader_fn):
            return _ProbationCheckResult(
                fingerprint=fingerprint,
                outcome="inconclusive",
                detail="Snapshot store does not support open_reader for Canary verification",
            )

        reader: SnapshotReader = await asyncio.to_thread(open_reader_fn, bundle)
        verifier: CanaryVerifierProtocol = (
            self._canary_verifier
            if self._canary_verifier is not None
            else CanaryVerifier(
                llm=self._llm,
                sandbox_runner=self._sandbox_runner,
                secrets=self._secrets,
            )
        )
        try:
            canary = await verifier.verify(
                source_id=precheck.current_source.source_id,
                bundle=bundle,
                reader=reader,
                schema=spec.record_schema,
                record_key=spec.record_key,
                extractor_records=validated_records,
                budget_key=f"source:{precheck.current_source.source_id}",
                explorer_model=precheck.explorer_model,
                goal=precheck.goal,
            )
        except LLMRouterError as exc:
            canary = CanaryVerificationResult(
                outcome="inconclusive",
                detail=_format_exception_message(exc, secrets=self._secrets),
            )

        return _normalize_canary_result(fingerprint, canary, secrets=self._secrets)

    async def _execute_locked_run(
        self,
        source_id: str,
        *,
        trigger: RunTriggerKind = "manual",
    ) -> tuple[RunResult, str | None]:
        started_at = self._now()
        run_id = self._new_id(started_at)

        # Stage 1: Load source + active spec, insert initial runs(status="running") -> COMMIT.
        def _start_run(conn: sqlite3.Connection) -> tuple[SourceRow, SourceSpec, SSEEvent]:
            source_row = SourceRepository.get(conn, source_id)
            if source_row is None:
                raise SourceNotFoundError(source_id)
            if source_row.graduation_state == "exploring":
                raise SourceNotReadyError(source_row.source_id, graduation_state="exploring")
            if source_row.health_state in ("confirmed_drift", "repairing"):
                raise SourceRepairInProgressError(
                    source_row.source_id,
                    health_state=source_row.health_state,
                )
            if source_row.active_spec_version is None:
                raise SourceNotFoundError(
                    source_id,
                    f"Active SourceSpec (version None) not found for source {source_id!r}",
                )
            active_spec = SourceSpecRepository.get_active(conn, source_id)
            if active_spec is None:
                raise SourceNotFoundError(
                    source_id,
                    f"Active SourceSpec (version {source_row.active_spec_version}) not found "
                    f"for source {source_id!r}",
                )
            initial_run = RunRow(
                run_id=run_id,
                source_id=source_row.source_id,
                spec_version=active_spec.version,
                status="running",
                started_at=started_at,
            )
            RunRepository.insert(conn, initial_run)
            started_event = self._persist_event_in_tx(
                conn,
                make_run_started_event(
                    source_row.source_id,
                    run_id,
                    spec_version=active_spec.version,
                    trigger=trigger,
                    radar_id=source_row.radar_id,
                    now=started_at,
                ),
            )
            return source_row, active_spec, started_event

        source, spec, started_event = await self._db.run(_start_run)

        run_finalized = False
        try:
            # Post-commit SSE: run.started
            self._safe_publish(started_event)

            # Stage 2: Fetch via FetcherProtocol; on FetchError commit & exit without health drift.
            try:
                documents = await self._fetcher.fetch_plan(spec.fetch_plan)
            except FetchError as fetch_err:
                raw_fetch_err = str(fetch_err).strip() or fetch_err.code
                if fetch_err.code == "browser_unavailable":
                    # C7/n2: Treat browser_unavailable like sandbox_unavailable (no fetch backoff,
                    # full schedule interval preserved, zero health drift, zero DB migration).
                    _, final_run, _ = await self._commit_no_drift_failure(
                        source_id=source.source_id,
                        run_id=run_id,
                        spec_version=spec.version,
                        started_at=started_at,
                        status="sandbox_unavailable",
                        error_message=_format_browser_unavailable_error(
                            fetch_err.message or raw_fetch_err, secrets=self._secrets
                        ),
                        fetch_error_code="browser_unavailable",
                    )
                    run_finalized = True
                    return final_run.to_run_result(), None
                _, final_run, _ = await self._commit_no_drift_failure(
                    source_id=source.source_id,
                    run_id=run_id,
                    spec_version=spec.version,
                    started_at=started_at,
                    status="fetch_error",
                    error_message=_truncate_error_summary(
                        redact_secrets(raw_fetch_err, self._secrets)
                    ),
                    fetch_error_code=fetch_err.code,
                )
                run_finalized = True
                return final_run.to_run_result(), None

            # Stage 3: Save snapshot bytes to disk + insert SnapshotRow -> COMMIT -> publish.
            fetched_at = self._effective_finished_at(started_at)
            bundle = await asyncio.to_thread(
                self._snapshot_store.save_bundle,
                source.source_id,
                documents,
                fetched_at=fetched_at,
            )

            def _commit_snapshot(conn: sqlite3.Connection) -> SSEEvent:
                SnapshotRepository.insert(conn, bundle)
                latest_source = SourceRepository.get(conn, source.source_id)
                radar_id = latest_source.radar_id if latest_source is not None else source.radar_id
                return self._persist_event_in_tx(
                    conn,
                    make_fetch_completed_event(
                        source.source_id,
                        run_id,
                        status="ok",
                        document_count=len(bundle.documents),
                        bundle_id=bundle.bundle_id,
                        error_code=None,
                        radar_id=radar_id,
                        now=fetched_at,
                    ),
                )

            fetch_completed_event = await self._db.run(_commit_snapshot)
            self._safe_publish(fetch_completed_event)

            # Stage 4: Execute SandboxRunner + schema validation.
            sandbox_request = SandboxRequest(
                run_id=run_id,
                extractor=spec.extractor,
                snapshot=bundle,
            )
            sandbox_result = await self._sandbox_runner.run(sandbox_request)

            # Infrastructure outage (Docker daemon/image missing) MUST NOT trigger source drift.
            if sandbox_result.status == "sandbox_unavailable":
                if sandbox_result.stderr_tail.strip():
                    logger.warning(
                        "Sandbox unavailable for source %s (run %s, exit_code=%s):\n%s",
                        source.source_id,
                        run_id,
                        sandbox_result.exit_code,
                        redact_secrets(sandbox_result.stderr_tail, self._secrets),
                    )
                updated_source, final_run, finished_at = await self._commit_no_drift_failure(
                    source_id=source.source_id,
                    run_id=run_id,
                    spec_version=spec.version,
                    started_at=started_at,
                    status="sandbox_unavailable",
                    error_message=_format_sandbox_unavailable_error(
                        sandbox_result.stderr_tail,
                        secrets=self._secrets,
                    ),
                )
                run_finalized = True
                await self._best_effort_prune(
                    source.source_id,
                    now=finished_at,
                    last_healthy_bundle_id=updated_source.last_healthy_bundle_id,
                )
                return final_run.to_run_result(), None

            extract_failure_status: ExtractEventStatus | None = None
            extract_error_detail: str = ""
            validated_records: list[tuple[str, dict[str, Any]]] = []
            fill_rate: float = 0.0

            if sandbox_result.status != "ok":
                if sandbox_result.stderr_tail.strip():
                    logger.warning(
                        "Sandbox execution failed for source %s (run %s, status=%s, "
                        "exit_code=%s):\n%s",
                        source.source_id,
                        run_id,
                        sandbox_result.status,
                        sandbox_result.exit_code,
                        redact_secrets(sandbox_result.stderr_tail, self._secrets),
                    )
                extract_failure_status = _map_sandbox_status_to_extract_event(sandbox_result.status)
                extract_error_detail = _summarize_sandbox_error(
                    sandbox_result.status,
                    sandbox_result.stderr_tail,
                    secrets=self._secrets,
                )
            else:
                validated_records, fill_rate, validation_errors = validate_record_batch(
                    sandbox_result.records,
                    spec.record_schema,
                    spec.record_key,
                )
                if validation_errors:
                    extract_failure_status = "validation_error"
                    extract_error_detail = redact_secrets(
                        "; ".join(validation_errors),
                        self._secrets,
                    )

            if extract_failure_status is not None:
                finished_at = self._effective_finished_at(started_at)
                duration_ms = self._duration_ms(started_at, finished_at)
                extract_record_count = len(validated_records)
                required_fill_rate = _compute_required_fill_rate(
                    validated_records,
                    spec.record_schema,
                    total_raw_count=len(sandbox_result.records),
                    fallback_fill_rate=fill_rate,
                )

                def _commit_extract_error(conn: sqlite3.Connection) -> _ExtractErrorCommit:
                    current_source = SourceRepository.get(conn, source.source_id)
                    if current_source is None:
                        raise SourceNotFoundError(source.source_id)
                    recent_counts = RunRepository.recent_healthy_record_counts(
                        conn, current_source.source_id, limit=_ROLLING_MEDIAN_WINDOW
                    )
                    rolling_median = (
                        float(statistics.median(recent_counts)) if recent_counts else None
                    )
                    should_enqueue_repair = False
                    self_healing_eligible = (
                        self._repair_service is not None and spec.extractor.kind == "code"
                    )
                    if self_healing_eligible:
                        used_today = RepairAttemptRepository.count_for_day(
                            conn,
                            source_id=current_source.source_id,
                            day_utc=finished_at.strftime("%Y-%m-%d"),
                        )
                        if (
                            current_source.repair_attempts_for_incident
                            < MAX_REPAIR_ATTEMPTS_PER_INCIDENT
                            and used_today < MAX_DAILY_REPAIR_ATTEMPTS
                        ):
                            transition = _drift_health(
                                current_source,
                                outcome="confirmed_drift",
                                suspect_escalation_threshold=self._suspect_escalation_threshold,
                            )
                            should_enqueue_repair = transition.next_state == "confirmed_drift"
                        else:
                            transition = _drift_health(
                                current_source,
                                outcome="repair_exhausted",
                                suspect_escalation_threshold=self._suspect_escalation_threshold,
                            )
                    else:
                        transition = compute_next_health(
                            current_source.health_state,
                            current_source.consecutive_suspect_runs,
                            outcome="extract_error",
                            suspect_escalation_threshold=self._suspect_escalation_threshold,
                        )
                    run_status: RunStatus = (
                        "needs_attention"
                        if transition.next_state == "needs_attention"
                        else "extract_error"
                    )
                    if transition.emit_escalation_event:
                        escalation_reason = (
                            "repair_budget_exhausted"
                            if self_healing_eligible
                            else "consecutive_suspect_escalation"
                        )
                        escalation_event = ChangeEvent(
                            event_id=self._new_id(finished_at),
                            source_id=current_source.source_id,
                            run_id=run_id,
                            record_key=None,
                            kind="incident",
                            changed_fields=[],
                            before=None,
                            after={
                                "reason": escalation_reason,
                                "trigger_reason": "extract_error",
                                "consecutive_suspect_runs": transition.next_consecutive_suspect,
                                "detail": extract_error_detail,
                            },
                            quarantined=True,
                            created_at=finished_at,
                        )
                        ChangeEventRepository.insert_many(conn, [escalation_event])
                        insert_incident_alert_in_tx(conn, escalation_event)

                    next_fetch_errors, next_run_at = _compute_post_run_schedule_outcome(
                        current_source,
                        run_status=run_status,
                        finished_at=finished_at,
                    )
                    updated_at = max(
                        finished_at,
                        current_source.created_at,
                        current_source.updated_at,
                    )
                    updated_source = current_source.model_copy(
                        update={
                            "health_state": transition.next_state,
                            "empty_since": None,
                            "consecutive_suspect_runs": transition.next_consecutive_suspect,
                            "last_run_at": finished_at,
                            "consecutive_fetch_errors": next_fetch_errors,
                            "next_run_at": next_run_at,
                            "updated_at": updated_at,
                        }
                    )
                    SourceRepository.update(conn, updated_source)

                    health_metrics = HealthMetrics(
                        record_count=extract_record_count,
                        rolling_median=rolling_median,
                        key_overlap=None,
                        required_fill_rate=required_fill_rate,
                        dom_fingerprint=None,
                        health_state=transition.next_state,
                        graduation_state=updated_source.graduation_state,
                    )
                    final_run = RunRow(
                        run_id=run_id,
                        source_id=current_source.source_id,
                        spec_version=spec.version,
                        status=run_status,
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_ms=duration_ms,
                        records_extracted=0,
                        changes_detected=0,
                        llm_calls=0,
                        total_tokens=0,
                        health_metrics=health_metrics,
                        error_message=extract_error_detail,
                    )
                    RunRepository.update(conn, final_run)
                    err_events: list[SSEEvent] = [
                        self._persist_event_in_tx(
                            conn,
                            make_extract_completed_event(
                                source.source_id,
                                run_id,
                                status=extract_failure_status,
                                record_count=extract_record_count,
                                fill_rate=fill_rate,
                                radar_id=updated_source.radar_id,
                                now=finished_at,
                            ),
                        )
                    ]
                    if transition.state_changed:
                        err_events.append(
                            self._persist_event_in_tx(
                                conn,
                                make_health_changed_event(
                                    source.source_id,
                                    run_id,
                                    previous_state=transition.previous_state,
                                    new_state=transition.next_state,
                                    reason=transition.reason,
                                    consecutive_suspect_runs=transition.next_consecutive_suspect,
                                    radar_id=updated_source.radar_id,
                                    now=finished_at,
                                ),
                            )
                        )
                    err_events.append(
                        self._persist_event_in_tx(
                            conn,
                            make_run_finished_event(
                                source.source_id,
                                run_id,
                                status=final_run.to_run_result().status,
                                records_extracted=0,
                                changes_detected=0,
                                health_state=transition.next_state,
                                is_stale=transition.is_stale,
                                duration_ms=duration_ms,
                                radar_id=updated_source.radar_id,
                                now=finished_at,
                            ),
                        )
                    )
                    return _ExtractErrorCommit(
                        updated_source=updated_source,
                        final_run=final_run,
                        transition=transition,
                        should_enqueue_repair=should_enqueue_repair,
                        events=tuple(err_events),
                    )

                err_commit = await self._db.run(_commit_extract_error)
                run_finalized = True

                # Post-commit: pin & enqueue repair BEFORE pruning so broken_bundle stays intact.
                err_updated_source = err_commit.updated_source
                err_final_run = err_commit.final_run
                err_transition = err_commit.transition
                declined_auto_repair = False
                if err_commit.should_enqueue_repair and self._repair_service is not None:
                    enqueued = self._repair_service.enqueue_repair(
                        source_id=source.source_id,
                        from_spec_version=spec.version,
                        broken_bundle_id=bundle.bundle_id,
                        trigger_reason="extract_error",
                        run_id=run_id,
                        broken_extracted_count=extract_record_count,
                        broken_error_detail=extract_error_detail,
                        last_healthy_bundle_id=err_commit.updated_source.last_healthy_bundle_id,
                    )
                    if not enqueued and not self._repair_service.is_source_queued_or_repairing(
                        source.source_id
                    ):
                        declined_auto_repair = True
                        (
                            settled_src,
                            err_final_run,
                            err_transition,
                        ) = await self._settle_declined_auto_repair(
                            source_id=source.source_id,
                            run_id=run_id,
                            trigger_reason="extract_error",
                            previous_transition=err_commit.transition,
                            final_run=err_commit.final_run,
                            finished_at=finished_at,
                        )
                        if settled_src is not None:
                            err_updated_source = settled_src

                # Post-commit SSE: publish exact committed events (or updated run.finished).
                err_run_result = err_final_run.to_run_result()
                if not declined_auto_repair:
                    for evt in err_commit.events:
                        self._safe_publish(evt)
                else:
                    for evt in err_commit.events:
                        if evt.type == "extract.completed":
                            self._safe_publish(evt)
                    self._safe_publish(
                        make_run_finished_event(
                            source.source_id,
                            run_id,
                            status=err_run_result.status,
                            records_extracted=0,
                            changes_detected=0,
                            health_state=err_transition.next_state,
                            is_stale=err_transition.is_stale,
                            duration_ms=duration_ms,
                            radar_id=err_updated_source.radar_id,
                            now=finished_at,
                        )
                    )
                await self._best_effort_prune(
                    source.source_id,
                    now=finished_at,
                    last_healthy_bundle_id=err_updated_source.last_healthy_bundle_id,
                )
                return err_run_result, None

            # Stage 4.5: Probation Canary OR Health Canary OUTSIDE db.run (<= 1 LLM call/run, m3).
            probation_result: _ProbationCheckResult | None = None
            if source.graduation_state == "probation":
                probation_result = await self._evaluate_probation_outside_tx(
                    source=source,
                    spec=spec,
                    run_id=run_id,
                    bundle=bundle,
                    validated_records=validated_records,
                    preview_now=fetched_at,
                )

            health_canary_result: HealthCanaryResult | None = None
            if probation_result is None and self._health_canary is not None:
                health_canary_result = await self._evaluate_health_canary_outside_tx(
                    source=source,
                    spec=spec,
                    run_id=run_id,
                    bundle=bundle,
                    validated_records=validated_records,
                    preview_now=fetched_at,
                )

            # Stage 5: Diff + anomaly/quarantine + probation/health/pending-brief commit in ONE tx.
            finished_at = self._effective_finished_at(started_at)
            duration_ms = self._duration_ms(started_at, finished_at)
            required_fill_rate = _compute_required_fill_rate(
                validated_records,
                spec.record_schema,
                total_raw_count=len(sandbox_result.records),
                fallback_fill_rate=fill_rate,
            )

            def _commit_stage5(conn: sqlite3.Connection) -> _Stage5Commit:
                current_source = SourceRepository.get(conn, source.source_id)
                if current_source is None:
                    raise SourceNotFoundError(source.source_id)
                previous_records = RecordRepository.list_all(
                    conn, current_source.source_id, status="all"
                )
                recent_counts = RunRepository.recent_healthy_record_counts(
                    conn, current_source.source_id, limit=_ROLLING_MEDIAN_WINDOW
                )
                rolling_median = float(statistics.median(recent_counts)) if recent_counts else None

                diff = compute_record_diff(
                    previous_records,
                    validated_records,
                    schema=spec.record_schema,
                    source_id=current_source.source_id,
                    run_id=run_id,
                    now=finished_at,
                    baseline_established=current_source.baseline_established,
                    alert_on_gone=current_source.notify_on_gone,
                )

                # C4: Canary confirmed failure quarantines the diff, pins evidence, and reverts
                # source to exploring while keeping schema_locked, active_spec_version, health,
                # and existing records intact.
                if (
                    probation_result is not None
                    and probation_result.outcome == "failed"
                    and current_source.graduation_state == "probation"
                    and current_source.active_spec_version == spec.version
                ):
                    failure_detail = probation_result.detail or _format_canary_mismatch_detail(
                        "", secrets=self._secrets
                    )
                    ProbationVerificationRepository.insert(
                        conn,
                        ProbationVerificationRow(
                            verification_id=self._new_id(finished_at),
                            source_id=current_source.source_id,
                            spec_version=spec.version,
                            run_id=run_id,
                            bundle_id=bundle.bundle_id,
                            record_set_fingerprint=probation_result.fingerprint,
                            outcome="failed",
                            overlap_score=probation_result.overlap_score,
                            grounded_canary_count=probation_result.grounded_canary_count,
                            canary_model=probation_result.canary_model,
                            used_distinct_model=probation_result.used_distinct_model,
                            llm_calls=probation_result.llm_calls,
                            total_tokens=probation_result.total_tokens,
                            diff_table=probation_result.diff_table,
                            detail=failure_detail,
                            created_at=finished_at,
                        ),
                    )
                    SnapshotRepository.pin(conn, bundle.bundle_id)

                    next_fetch_errors, next_run_at = _compute_post_run_schedule_outcome(
                        current_source,
                        run_status="quarantined",
                        finished_at=finished_at,
                    )
                    updated_at = max(
                        finished_at,
                        current_source.created_at,
                        current_source.updated_at,
                    )
                    updated_source = current_source.model_copy(
                        update={
                            "graduation_state": "exploring",
                            "probation_verified_runs": 0,
                            "last_run_at": finished_at,
                            "consecutive_fetch_errors": next_fetch_errors,
                            "next_run_at": next_run_at,
                            "updated_at": updated_at,
                        }
                    )
                    SourceRepository.update(conn, updated_source)

                    preserved_transition = HealthTransition(
                        previous_state=current_source.health_state,
                        next_state=current_source.health_state,
                        next_consecutive_suspect=current_source.consecutive_suspect_runs,
                        is_stale=current_source.is_stale,
                        state_changed=False,
                        emit_escalation_event=False,
                        reason="canary_quarantine_health_preserved",
                    )
                    health_metrics = HealthMetrics(
                        record_count=len(validated_records),
                        rolling_median=rolling_median,
                        key_overlap=diff.key_overlap,
                        required_fill_rate=required_fill_rate,
                        dom_fingerprint=None,
                        health_state=current_source.health_state,
                        graduation_state="exploring",
                    )
                    final_run = RunRow(
                        run_id=run_id,
                        source_id=current_source.source_id,
                        spec_version=spec.version,
                        status="quarantined",
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_ms=duration_ms,
                        records_extracted=len(validated_records),
                        changes_detected=0,
                        llm_calls=probation_result.llm_calls,
                        total_tokens=probation_result.total_tokens,
                        health_metrics=health_metrics,
                        error_message=failure_detail,
                    )
                    RunRepository.update(conn, final_run)
                    quarantine_events: list[SSEEvent] = [
                        self._persist_event_in_tx(
                            conn,
                            make_extract_completed_event(
                                source.source_id,
                                run_id,
                                status="ok",
                                record_count=len(validated_records),
                                fill_rate=fill_rate,
                                radar_id=updated_source.radar_id,
                                now=finished_at,
                            ),
                        ),
                        self._persist_event_in_tx(
                            conn,
                            make_diff_computed_event(
                                source.source_id,
                                run_id,
                                baseline=diff.is_baseline,
                                new_count=len(diff.new_keys),
                                changed_count=len(diff.changed_keys),
                                gone_count=len(diff.gone_keys),
                                bulk_summary=False,
                                quarantined=True,
                                radar_id=updated_source.radar_id,
                                now=finished_at,
                            ),
                        ),
                        self._persist_event_in_tx(
                            conn,
                            make_graduation_changed_event(
                                source.source_id,
                                previous_state=current_source.graduation_state,
                                new_state=updated_source.graduation_state,
                                probation_verified_runs=updated_source.probation_verified_runs,
                                probation_required_runs=updated_source.probation_required_runs,
                                reason=failure_detail,
                                run_id=run_id,
                                radar_id=updated_source.radar_id,
                                now=finished_at,
                            ),
                        ),
                        self._persist_event_in_tx(
                            conn,
                            make_run_finished_event(
                                source.source_id,
                                run_id,
                                status="quarantined",
                                records_extracted=len(validated_records),
                                changes_detected=0,
                                health_state=preserved_transition.next_state,
                                is_stale=preserved_transition.is_stale,
                                duration_ms=duration_ms,
                                radar_id=updated_source.radar_id,
                                now=finished_at,
                            ),
                        ),
                    ]
                    return _Stage5Commit(
                        updated_source=updated_source,
                        final_run=final_run,
                        diff=diff,
                        transition=preserved_transition,
                        run_status="quarantined",
                        changes_detected=0,
                        diff_bulk_summary=False,
                        diff_quarantined=True,
                        graduation_changed=True,
                        previous_graduation_state=current_source.graduation_state,
                        graduation_reason=failure_detail,
                        pending_brief_id=None,
                        events=tuple(quarantine_events),
                    )

                decision = evaluate_run_anomaly(
                    previous_records,
                    validated_records,
                    diff,
                    schema=spec.record_schema,
                    record_key=spec.record_key,
                    expectations=spec.expectations,
                    baseline_established=current_source.baseline_established,
                    rolling_median_count=rolling_median,
                    source_id=current_source.source_id,
                    run_id=run_id,
                    now=finished_at,
                )

                if health_canary_result is not None and health_canary_result.persist_check:
                    HealthCanaryCheckRepository.insert(
                        conn,
                        health_canary_result.to_check_row(
                            source_id=current_source.source_id,
                            spec_version=spec.version,
                            checked_at=finished_at,
                            check_id=self._new_id(finished_at),
                        ),
                    )

                effective_apply_diff = decision.apply_diff
                effective_error_message: str | None = (
                    decision.reason
                    if decision.kind in ("key_drift", "low_record_suspect")
                    else None
                )
                should_enqueue_repair = False
                repair_trigger_reason: RepairTriggerReason | None = None
                repair_error_detail = ""
                self_healing_eligible = (
                    self._repair_service is not None and spec.extractor.kind == "code"
                )
                used_repairs_today: int | None = None

                def _can_enqueue_repair() -> bool:
                    nonlocal used_repairs_today
                    if not self_healing_eligible:
                        return False
                    if used_repairs_today is None:
                        used_repairs_today = RepairAttemptRepository.count_for_day(
                            conn,
                            source_id=current_source.source_id,
                            day_utc=finished_at.strftime("%Y-%m-%d"),
                        )
                    return (
                        current_source.repair_attempts_for_incident
                        < MAX_REPAIR_ATTEMPTS_PER_INCIDENT
                        and used_repairs_today < MAX_DAILY_REPAIR_ATTEMPTS
                    )

                events_to_persist: list[ChangeEvent]
                run_status: RunStatus
                next_empty_since = current_source.empty_since
                confirmed_empty = False
                holds_empty = (
                    decision.kind == "low_record_suspect"
                    and health_canary_result is not None
                    and health_canary_result.outcome == "empty_ok"
                    and any(record.status == "active" for record in previous_records)
                    and not is_empty_confirmed(
                        empty_since=current_source.empty_since,
                        held_checks=current_source.consecutive_suspect_runs,
                        now=finished_at,
                    )
                )
                if holds_empty:
                    effective_apply_diff = False
                    confirmed_empty = True
                    if next_empty_since is None:
                        next_empty_since = finished_at
                    transition = compute_next_health(
                        current_source.health_state,
                        (
                            current_source.consecutive_suspect_runs
                            if current_source.empty_since is not None
                            else 0
                        ),
                        outcome="empty_held",
                        suspect_escalation_threshold=self._suspect_escalation_threshold,
                    )
                    run_status = "quarantined"
                    events_to_persist = []
                    effective_error_message = (
                        f"empty_held: the page showed no records; {len(previous_records)} kept"
                    )
                elif (
                    decision.kind == "low_record_suspect"
                    and health_canary_result is not None
                    and health_canary_result.outcome in ("empty_ok", "count_ok")
                ):
                    effective_apply_diff = True
                    outcome: M1RunOutcome = health_canary_result.outcome
                    if outcome == "empty_ok":
                        confirmed_empty = True
                        # Only sources that ever had records can be suspiciously empty.
                        if next_empty_since is None and previous_records:
                            next_empty_since = finished_at
                        if should_escalate_empty_streak(
                            empty_since=next_empty_since, now=finished_at
                        ) and (
                            seen_empty_enough(recent_counts)
                            or current_source.consecutive_suspect_runs + 1 >= MIN_EMPTY_CHECKS
                        ):
                            outcome = "empty_streak"
                    transition = compute_next_health(
                        current_source.health_state,
                        current_source.consecutive_suspect_runs,
                        outcome=outcome,
                        suspect_escalation_threshold=self._suspect_escalation_threshold,
                    )
                    run_status = "ok"
                    events_to_persist = list(diff.change_events)
                    effective_error_message = None
                    if outcome == "empty_streak" and next_empty_since is not None:
                        run_status = "needs_attention"
                        empty_hours = int((finished_at - next_empty_since).total_seconds() // 3600)
                        effective_error_message = f"empty_streak: no records for {empty_hours} h"
                        if transition.emit_escalation_event:
                            events_to_persist.append(
                                ChangeEvent(
                                    event_id=self._new_id(finished_at),
                                    source_id=current_source.source_id,
                                    run_id=run_id,
                                    record_key=None,
                                    kind="incident",
                                    changed_fields=[],
                                    before=None,
                                    after={
                                        "reason": "empty_streak",
                                        "empty_since": next_empty_since.isoformat(),
                                        "hours": empty_hours,
                                    },
                                    quarantined=True,
                                    created_at=finished_at,
                                )
                            )
                elif (
                    decision.kind == "low_record_suspect"
                    and health_canary_result is not None
                    and health_canary_result.outcome == "confirmed_drift"
                ):
                    effective_apply_diff = False
                    effective_error_message = health_canary_result.detail or decision.reason
                    if _can_enqueue_repair():
                        transition = _drift_health(
                            current_source,
                            outcome="confirmed_drift",
                            suspect_escalation_threshold=self._suspect_escalation_threshold,
                        )
                        run_status = "quarantined"
                        events_to_persist = []
                        should_enqueue_repair = transition.next_state == "confirmed_drift"
                        repair_trigger_reason = "empty_drift"
                        repair_error_detail = effective_error_message
                    else:
                        transition = _drift_health(
                            current_source,
                            outcome="repair_exhausted",
                            suspect_escalation_threshold=self._suspect_escalation_threshold,
                        )
                        run_status = "needs_attention"
                        events_to_persist = (
                            [
                                ChangeEvent(
                                    event_id=self._new_id(finished_at),
                                    source_id=current_source.source_id,
                                    run_id=run_id,
                                    record_key=None,
                                    kind="incident",
                                    changed_fields=[],
                                    before=None,
                                    after={
                                        "reason": "repair_budget_exhausted",
                                        "trigger_reason": "empty_drift",
                                        "consecutive_suspect_runs": (
                                            transition.next_consecutive_suspect
                                        ),
                                        "detail": effective_error_message,
                                    },
                                    quarantined=True,
                                    created_at=finished_at,
                                )
                            ]
                            if transition.emit_escalation_event
                            else []
                        )
                elif decision.kind == "key_drift" and self_healing_eligible:
                    effective_apply_diff = False
                    if _can_enqueue_repair():
                        transition = _drift_health(
                            current_source,
                            outcome="confirmed_drift",
                            suspect_escalation_threshold=self._suspect_escalation_threshold,
                        )
                        run_status = "quarantined"
                        events_to_persist = []
                        should_enqueue_repair = transition.next_state == "confirmed_drift"
                        repair_trigger_reason = "key_drift"
                        repair_error_detail = decision.reason
                    else:
                        transition = compute_next_health(
                            current_source.health_state,
                            current_source.consecutive_suspect_runs,
                            outcome="key_drift",
                            suspect_escalation_threshold=self._suspect_escalation_threshold,
                        )
                        run_status = _map_stage5_run_status(decision.kind, transition.next_state)
                        events_to_persist = (
                            list(decision.events) if transition.emit_escalation_event else []
                        )
                else:
                    outcome = _map_anomaly_to_health_outcome(decision.kind)
                    transition = compute_next_health(
                        current_source.health_state,
                        current_source.consecutive_suspect_runs,
                        outcome=outcome,
                        suspect_escalation_threshold=self._suspect_escalation_threshold,
                    )
                    run_status = _map_stage5_run_status(decision.kind, transition.next_state)

                    if decision.kind == "key_drift":
                        events_to_persist = (
                            list(decision.events) if transition.emit_escalation_event else []
                        )
                    elif decision.kind == "low_record_suspect":
                        if transition.emit_escalation_event:
                            events_to_persist = [
                                ChangeEvent(
                                    event_id=self._new_id(finished_at),
                                    source_id=current_source.source_id,
                                    run_id=run_id,
                                    record_key=None,
                                    kind="incident",
                                    changed_fields=[],
                                    before=None,
                                    after={
                                        "reason": "consecutive_suspect_escalation",
                                        "consecutive_suspect_runs": (
                                            transition.next_consecutive_suspect
                                        ),
                                        "detail": decision.reason,
                                    },
                                    quarantined=True,
                                    created_at=finished_at,
                                )
                            ]
                        else:
                            events_to_persist = []
                    else:
                        events_to_persist = list(decision.events)

                changes_detected = sum(1 for evt in events_to_persist if not evt.quarantined)

                if effective_apply_diff:
                    RecordRepository.upsert_many(conn, current_source.source_id, diff.next_records)
                if events_to_persist:
                    ChangeEventRepository.insert_many(conn, events_to_persist)
                    for event in events_to_persist:
                        insert_incident_alert_in_tx(conn, event)

                next_graduation_state: GraduationState = current_source.graduation_state
                next_probation_verified_runs: int = current_source.probation_verified_runs
                graduation_reason: str | None = None
                run_llm_calls = (
                    probation_result.llm_calls if probation_result is not None else 0
                ) + (health_canary_result.llm_calls if health_canary_result is not None else 0)
                run_total_tokens = (
                    probation_result.total_tokens if probation_result is not None else 0
                ) + (health_canary_result.total_tokens if health_canary_result is not None else 0)

                if (
                    probation_result is not None
                    and current_source.graduation_state == "probation"
                    and current_source.active_spec_version == spec.version
                    and effective_apply_diff
                ):
                    should_insert_probation = not (
                        probation_result.outcome == "unchanged_skipped"
                        and ProbationVerificationRepository.is_latest_unchanged_skipped(
                            conn,
                            source_id=current_source.source_id,
                            spec_version=spec.version,
                            record_set_fingerprint=probation_result.fingerprint,
                        )
                    )
                    if should_insert_probation:
                        ProbationVerificationRepository.insert(
                            conn,
                            ProbationVerificationRow(
                                verification_id=self._new_id(finished_at),
                                source_id=current_source.source_id,
                                spec_version=spec.version,
                                run_id=run_id,
                                bundle_id=bundle.bundle_id,
                                record_set_fingerprint=probation_result.fingerprint,
                                outcome=probation_result.outcome,
                                overlap_score=probation_result.overlap_score,
                                grounded_canary_count=probation_result.grounded_canary_count,
                                canary_model=probation_result.canary_model,
                                used_distinct_model=probation_result.used_distinct_model,
                                llm_calls=probation_result.llm_calls,
                                total_tokens=probation_result.total_tokens,
                                diff_table=probation_result.diff_table,
                                detail=probation_result.detail,
                                created_at=finished_at,
                            ),
                        )

                    if probation_result.outcome == "verified":
                        SnapshotRepository.pin(conn, bundle.bundle_id)
                        verified_count = ProbationVerificationRepository.count_distinct_verified(
                            conn,
                            current_source.source_id,
                            spec.version,
                        )
                        next_probation_verified_runs = verified_count
                        if verified_count >= current_source.probation_required_runs:
                            next_graduation_state = "scripted"
                            graduation_reason = (
                                f"probation_graduated ({verified_count}/"
                                f"{current_source.probation_required_runs})"
                            )
                        else:
                            graduation_reason = (
                                f"probation_verified ({verified_count}/"
                                f"{current_source.probation_required_runs})"
                            )

                graduation_changed = (
                    next_graduation_state != current_source.graduation_state
                    or next_probation_verified_runs != current_source.probation_verified_runs
                )
                if graduation_changed and graduation_reason is None:
                    graduation_reason = "probation_updated"

                next_fetch_errors, next_run_at = _compute_post_run_schedule_outcome(
                    current_source,
                    run_status=run_status,
                    finished_at=finished_at,
                )
                updated_at = max(
                    finished_at,
                    current_source.created_at,
                    current_source.updated_at,
                )
                drift_seen = decision.kind == "key_drift" or (
                    health_canary_result is not None
                    and health_canary_result.outcome == "confirmed_drift"
                )
                if drift_seen or (transition.next_state == "healthy" and not confirmed_empty):
                    next_empty_since = None
                # An empty page is no reference: keep the last page that still had records.
                keeps_healthy_bundle = transition.next_state != "healthy" or (
                    confirmed_empty and current_source.last_healthy_bundle_id is not None
                )
                updated_source = current_source.model_copy(
                    update={
                        "graduation_state": next_graduation_state,
                        "probation_verified_runs": next_probation_verified_runs,
                        "empty_since": next_empty_since,
                        "health_state": transition.next_state,
                        "baseline_established": (
                            True if effective_apply_diff else current_source.baseline_established
                        ),
                        "consecutive_suspect_runs": transition.next_consecutive_suspect,
                        "repair_attempts_for_incident": (
                            0
                            if transition.next_state == "healthy"
                            else current_source.repair_attempts_for_incident
                        ),
                        "last_run_at": finished_at,
                        "last_healthy_at": (
                            finished_at
                            if transition.next_state == "healthy"
                            else current_source.last_healthy_at
                        ),
                        "last_healthy_bundle_id": (
                            current_source.last_healthy_bundle_id
                            if keeps_healthy_bundle
                            else bundle.bundle_id
                        ),
                        "consecutive_fetch_errors": next_fetch_errors,
                        "next_run_at": next_run_at,
                        "updated_at": updated_at,
                    }
                )
                SourceRepository.update(conn, updated_source)

                health_metrics = HealthMetrics(
                    record_count=len(validated_records),
                    rolling_median=rolling_median,
                    key_overlap=diff.key_overlap,
                    required_fill_rate=required_fill_rate,
                    dom_fingerprint=(
                        health_canary_result.dom_fingerprint
                        if health_canary_result is not None
                        else None
                    ),
                    health_state=transition.next_state,
                    graduation_state=updated_source.graduation_state,
                )
                error_message = effective_error_message
                final_run = RunRow(
                    run_id=run_id,
                    source_id=current_source.source_id,
                    spec_version=spec.version,
                    status=run_status,
                    started_at=started_at,
                    finished_at=finished_at,
                    duration_ms=duration_ms,
                    records_extracted=len(validated_records),
                    changes_detected=changes_detected,
                    llm_calls=run_llm_calls,
                    total_tokens=run_total_tokens,
                    health_metrics=health_metrics,
                    error_message=error_message,
                )
                RunRepository.update(conn, final_run)

                pending_brief_id: str | None = None
                if self._analyst_service is not None and effective_apply_diff and events_to_persist:
                    pending_brief = self._analyst_service.create_pending_brief_in_tx(
                        conn,
                        radar_id=updated_source.radar_id,
                        source_id=updated_source.source_id,
                        run_id=run_id,
                        events=events_to_persist,
                        now=finished_at,
                    )
                    if pending_brief is not None:
                        pending_brief_id = pending_brief.brief_id

                stage5_events: list[SSEEvent] = [
                    self._persist_event_in_tx(
                        conn,
                        make_extract_completed_event(
                            source.source_id,
                            run_id,
                            status="ok",
                            record_count=len(validated_records),
                            fill_rate=fill_rate,
                            radar_id=updated_source.radar_id,
                            now=finished_at,
                        ),
                    ),
                    self._persist_event_in_tx(
                        conn,
                        make_diff_computed_event(
                            source.source_id,
                            run_id,
                            baseline=diff.is_baseline,
                            new_count=len(diff.new_keys),
                            changed_count=len(diff.changed_keys),
                            gone_count=len(diff.gone_keys),
                            bulk_summary=(decision.kind == "bulk_rotation"),
                            quarantined=not effective_apply_diff,
                            radar_id=updated_source.radar_id,
                            now=finished_at,
                        ),
                    ),
                ]
                if transition.state_changed:
                    stage5_events.append(
                        self._persist_event_in_tx(
                            conn,
                            make_health_changed_event(
                                source.source_id,
                                run_id,
                                previous_state=transition.previous_state,
                                new_state=transition.next_state,
                                reason=transition.reason,
                                consecutive_suspect_runs=transition.next_consecutive_suspect,
                                radar_id=updated_source.radar_id,
                                now=finished_at,
                            ),
                        )
                    )
                if graduation_changed:
                    stage5_events.append(
                        self._persist_event_in_tx(
                            conn,
                            make_graduation_changed_event(
                                source.source_id,
                                previous_state=current_source.graduation_state,
                                new_state=updated_source.graduation_state,
                                probation_verified_runs=updated_source.probation_verified_runs,
                                probation_required_runs=updated_source.probation_required_runs,
                                reason=graduation_reason or "probation_updated",
                                run_id=run_id,
                                radar_id=updated_source.radar_id,
                                now=finished_at,
                            ),
                        )
                    )
                stage5_events.append(
                    self._persist_event_in_tx(
                        conn,
                        make_run_finished_event(
                            source.source_id,
                            run_id,
                            status=run_status,
                            records_extracted=len(validated_records),
                            changes_detected=changes_detected,
                            health_state=transition.next_state,
                            is_stale=transition.is_stale,
                            duration_ms=duration_ms,
                            radar_id=updated_source.radar_id,
                            now=finished_at,
                        ),
                    )
                )

                return _Stage5Commit(
                    updated_source=updated_source,
                    final_run=final_run,
                    diff=diff,
                    transition=transition,
                    run_status=run_status,
                    changes_detected=changes_detected,
                    diff_bulk_summary=(decision.kind == "bulk_rotation"),
                    diff_quarantined=not effective_apply_diff,
                    graduation_changed=graduation_changed,
                    previous_graduation_state=current_source.graduation_state,
                    graduation_reason=graduation_reason,
                    pending_brief_id=pending_brief_id,
                    should_enqueue_repair=should_enqueue_repair,
                    repair_trigger_reason=repair_trigger_reason,
                    repair_error_detail=repair_error_detail,
                    events=tuple(stage5_events),
                )

            stage5 = await self._db.run(_commit_stage5)
            run_finalized = True

            # Post-commit: pin & enqueue repair BEFORE pruning so broken_bundle stays intact (D3).
            stage5_updated_source = stage5.updated_source
            stage5_final_run = stage5.final_run
            stage5_transition = stage5.transition
            stage5_run_status = stage5.run_status
            declined_auto_repair = False
            if (
                stage5.should_enqueue_repair
                and stage5.repair_trigger_reason is not None
                and self._repair_service is not None
            ):
                enqueued = self._repair_service.enqueue_repair(
                    source_id=source.source_id,
                    from_spec_version=spec.version,
                    broken_bundle_id=bundle.bundle_id,
                    trigger_reason=stage5.repair_trigger_reason,
                    run_id=run_id,
                    broken_extracted_count=len(validated_records),
                    broken_error_detail=stage5.repair_error_detail,
                    last_healthy_bundle_id=stage5.updated_source.last_healthy_bundle_id,
                )
                if not enqueued and not self._repair_service.is_source_queued_or_repairing(
                    source.source_id
                ):
                    declined_auto_repair = True
                    (
                        settled_src,
                        stage5_final_run,
                        stage5_transition,
                    ) = await self._settle_declined_auto_repair(
                        source_id=source.source_id,
                        run_id=run_id,
                        trigger_reason=stage5.repair_trigger_reason,
                        previous_transition=stage5.transition,
                        final_run=stage5.final_run,
                        finished_at=finished_at,
                    )
                    if settled_src is not None:
                        stage5_updated_source = settled_src
                        if settled_src.health_state == "needs_attention":
                            stage5_run_status = "needs_attention"

            # Post-commit SSE: publish exact committed events (or updated run.finished on decline).
            if not declined_auto_repair:
                for evt in stage5.events:
                    self._safe_publish(evt)
            else:
                for evt in stage5.events:
                    if evt.type in ("extract.completed", "diff.computed", "graduation.changed"):
                        self._safe_publish(evt)
                self._safe_publish(
                    make_run_finished_event(
                        source.source_id,
                        run_id,
                        status=stage5_run_status,
                        records_extracted=len(validated_records),
                        changes_detected=stage5.changes_detected,
                        health_state=stage5_transition.next_state,
                        is_stale=stage5_transition.is_stale,
                        duration_ms=duration_ms,
                        radar_id=stage5_updated_source.radar_id,
                        now=finished_at,
                    )
                )

            # Stage 6: Best-effort post-commit snapshot pruning (never fails committed run).
            await self._best_effort_prune(
                source.source_id,
                now=finished_at,
                last_healthy_bundle_id=stage5_updated_source.last_healthy_bundle_id,
            )
            return stage5_final_run.to_run_result(), stage5.pending_brief_id

        except BaseException as exc:
            if not run_finalized:
                await self._finalize_interrupted_run(
                    source=source,
                    run_id=run_id,
                    spec_version=spec.version,
                    started_at=started_at,
                    exc=exc,
                )
            raise

    async def _commit_no_drift_failure(
        self,
        *,
        source_id: str,
        run_id: str,
        spec_version: int,
        started_at: datetime,
        status: RunStatus,
        error_message: str,
        fetch_error_code: str | None = None,
    ) -> tuple[SourceRow, RunRow, datetime]:
        """Commit a non-drifting failure (fetch_error / sandbox_unavailable) and publish SSE."""
        finished_at = self._effective_finished_at(started_at)
        duration_ms = self._duration_ms(started_at, finished_at)

        def _commit_tx(
            conn: sqlite3.Connection,
        ) -> tuple[SourceRow, RunRow, tuple[SSEEvent, ...]]:
            current_source = SourceRepository.get(conn, source_id)
            if current_source is None:
                raise SourceNotFoundError(source_id)
            # Delegate through health state machine to guarantee non-drifting failures preserve
            # state against the latest persisted source row.
            transition = compute_next_health(
                current_source.health_state,
                current_source.consecutive_suspect_runs,
                outcome="fetch_error",
                suspect_escalation_threshold=self._suspect_escalation_threshold,
            )
            next_fetch_errors, next_run_at = _compute_post_run_schedule_outcome(
                current_source,
                run_status=status,
                finished_at=finished_at,
            )
            updated_at = max(
                finished_at,
                current_source.created_at,
                current_source.updated_at,
            )
            updated_source = current_source.model_copy(
                update={
                    "health_state": transition.next_state,
                    "consecutive_suspect_runs": transition.next_consecutive_suspect,
                    "last_run_at": finished_at,
                    "consecutive_fetch_errors": next_fetch_errors,
                    "next_run_at": next_run_at,
                    "updated_at": updated_at,
                }
            )
            SourceRepository.update(conn, updated_source)
            final_run = RunRow(
                run_id=run_id,
                source_id=current_source.source_id,
                spec_version=spec_version,
                status=status,
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=duration_ms,
                records_extracted=0,
                changes_detected=0,
                llm_calls=0,
                total_tokens=0,
                health_metrics=None,
                error_message=error_message,
            )
            RunRepository.update(conn, final_run)
            no_drift_events: list[SSEEvent] = []
            if fetch_error_code is not None:
                no_drift_events.append(
                    self._persist_event_in_tx(
                        conn,
                        make_fetch_completed_event(
                            source_id,
                            run_id,
                            status="fetch_error",
                            document_count=0,
                            bundle_id=None,
                            error_code=fetch_error_code,
                            radar_id=updated_source.radar_id,
                            now=finished_at,
                        ),
                    )
                )
            no_drift_events.append(
                self._persist_event_in_tx(
                    conn,
                    make_run_finished_event(
                        source_id,
                        run_id,
                        status=status,
                        records_extracted=0,
                        changes_detected=0,
                        health_state=updated_source.health_state,
                        is_stale=updated_source.is_stale,
                        duration_ms=duration_ms,
                        radar_id=updated_source.radar_id,
                        now=finished_at,
                    ),
                )
            )
            return updated_source, final_run, tuple(no_drift_events)

        updated_source, final_run, no_drift_events = await self._db.run(_commit_tx)

        # Post-commit SSE: optional fetch.completed(fetch_error) + terminal run.finished.
        for evt in no_drift_events:
            self._safe_publish(evt)
        return updated_source, final_run, finished_at

    async def _finalize_interrupted_run(
        self,
        *,
        source: SourceRow,
        run_id: str,
        spec_version: int,
        started_at: datetime,
        exc: BaseException,
    ) -> None:
        finished_at = self._effective_finished_at(started_at)
        duration_ms = self._duration_ms(started_at, finished_at)
        error_message = _format_exception_message(exc, secrets=self._secrets)

        def _commit_interrupted(conn: sqlite3.Connection) -> tuple[SourceRow, SSEEvent]:
            interrupted_run = RunRow(
                run_id=run_id,
                source_id=source.source_id,
                spec_version=spec_version,
                status="interrupted",
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=duration_ms,
                records_extracted=0,
                changes_detected=0,
                llm_calls=0,
                total_tokens=0,
                health_metrics=None,
                error_message=error_message,
            )
            RunRepository.update(conn, interrupted_run)
            current_source = SourceRepository.get(conn, source.source_id)
            if current_source is None:
                evt = make_run_finished_event(
                    source.source_id,
                    run_id,
                    status="interrupted",
                    records_extracted=0,
                    changes_detected=0,
                    health_state=source.health_state,
                    is_stale=source.is_stale,
                    duration_ms=duration_ms,
                    radar_id=source.radar_id,
                    now=finished_at,
                )
                return source, evt
            next_fetch_errors, next_run_at = _compute_post_run_schedule_outcome(
                current_source,
                run_status="interrupted",
                finished_at=finished_at,
            )
            updated_at = max(
                finished_at,
                current_source.created_at,
                current_source.updated_at,
            )
            SourceRepository.update_run_schedule_outcome(
                conn,
                current_source.source_id,
                consecutive_fetch_errors=next_fetch_errors,
                next_run_at=next_run_at,
                updated_at=updated_at,
            )
            updated_source = current_source.model_copy(
                update={
                    "consecutive_fetch_errors": next_fetch_errors,
                    "next_run_at": next_run_at,
                    "updated_at": updated_at,
                }
            )
            interrupted_event = self._persist_event_in_tx(
                conn,
                make_run_finished_event(
                    source.source_id,
                    run_id,
                    status="interrupted",
                    records_extracted=0,
                    changes_detected=0,
                    health_state=updated_source.health_state,
                    is_stale=updated_source.is_stale,
                    duration_ms=duration_ms,
                    radar_id=updated_source.radar_id,
                    now=finished_at,
                ),
            )
            return updated_source, interrupted_event

        try:
            _current_source, interrupted_event = await self._db.run(_commit_interrupted)
        except AssertionError:
            raise
        except Exception:
            logger.exception(
                "Failed to persist interrupted status for run %s (source %s)",
                run_id,
                source.source_id,
            )
            return

        # Publish strictly AFTER interrupted status is committed in SQLite.
        self._safe_publish(interrupted_event)

    async def _best_effort_prune(
        self,
        source_id: str,
        *,
        now: datetime,
        last_healthy_bundle_id: str | None,
    ) -> None:
        ephemeral_pins_fn = getattr(self._snapshot_store, "ephemeral_pinned_bundle_ids", None)
        ephemeral_pins: frozenset[str] = (
            ephemeral_pins_fn() if callable(ephemeral_pins_fn) else frozenset()
        )
        protected: frozenset[str] = (
            frozenset({last_healthy_bundle_id})
            if last_healthy_bundle_id is not None
            else frozenset()
        ) | ephemeral_pins
        try:

            def _prune_db_tx(conn: sqlite3.Connection) -> tuple[list[str], frozenset[str]]:
                existing_snapshots = SnapshotRepository.list_for_source(conn, source_id)
                pinned_ids = {row.bundle_id for row in existing_snapshots if row.pinned}
                effective_protected = protected | pinned_ids
                pruned_ids = self._snapshot_store.prune_source_db(
                    conn,
                    source_id,
                    now=now,
                    protected_bundle_ids=effective_protected,
                )
                remaining_ids = {
                    row.bundle_id for row in SnapshotRepository.list_for_source(conn, source_id)
                }
                current_source = SourceRepository.get(conn, source_id)
                if current_source is not None and current_source.last_healthy_bundle_id is not None:
                    remaining_ids.add(current_source.last_healthy_bundle_id)
                remaining_ids.update(effective_protected)
                return pruned_ids, frozenset(remaining_ids)

            pruned_bundle_ids, remaining_bundle_ids = await self._db.run(_prune_db_tx)
            await asyncio.to_thread(
                self._snapshot_store.cleanup_pruned_and_orphan_files,
                source_id,
                pruned_bundle_ids,
                remaining_bundle_ids,
            )
        except AssertionError:
            raise
        except Exception:
            logger.warning(
                "Best-effort snapshot prune failed for source %s",
                source_id,
                exc_info=True,
            )


__all__ = [
    "DEFAULT_MAX_DAILY_INCONCLUSIVE_CANARY_RETRIES",
    "CanaryVerifierProtocol",
    "FetcherProtocol",
    "HealthCanaryProtocol",
    "ManualRepairStartResult",
    "RebaselineConflictError",
    "RebaselineFetchError",
    "RebaselineResult",
    "RebaselineSandboxUnavailableError",
    "RebaselineValidationError",
    "RepairBuiltinUnsupportedError",
    "RepairConflictError",
    "RepairNotConfiguredError",
    "ReplayVerificationResult",
    "RunAlreadyInProgressError",
    "SnapshotNotFoundError",
    "SnapshotStoreProtocol",
    "SourceNotFoundError",
    "SourceNotReadyError",
    "SourceRepairInProgressError",
    "SourceRunOrchestrator",
]
