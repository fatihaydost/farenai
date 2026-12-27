"""Crash-safe ExploreService managing autonomous exploration, approval, Schema Lock, and cleanup.

Implements M2c C9 (global max 1 active running explore session, shared per-source lock with
SourceRunOrchestrator, shutdown cancellation, startup sweep) and D3 (synchronous form/URL/
literal-IP SSRF/LLM pre-flight validation vs asynchronous fetch/explorer failure handling).
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from faren.agent.expectations import build_clamped_fetch_plan, track_goal_fields
from faren.agent.explorer import ExplorerAgent, _EphemeralSnapshotStore
from faren.agent.models import (
    DEFAULT_EXPLORER_TURN_DEADLINE_S,
    MAX_EXPLORER_DEADLINE_S,
    MAX_EXPLORER_TOTAL_TOKENS,
    MAX_EXPLORER_TURNS,
    MAX_USER_NOTE_CHARS,
    ExplorerOutcome,
    sanitize_single_line_summary,
    sanitize_user_note,
)
from faren.events import (
    EventPublisher,
    SSEEvent,
    make_explore_updated_event,
    make_graduation_changed_event,
    persist_sse_event_in_tx,
)
from faren.fetch.http_fetcher import FetchedDocument, FetchError, is_pdf_magic
from faren.fetch.snapshot_store import SAFE_SEGMENT_PATTERN
from faren.fetch.ssrf import FetchPolicy, classify_ip_blocked
from faren.ids import new_ulid
from faren.llm.router import LLMRouter
from faren.radar.models import DEFAULT_APPROVED_SCHEDULE_INTERVAL_S, GraduationState
from faren.records.models import RecordSchema, schemas_match_for_lock
from faren.sandbox.base import SandboxRunner, SnapshotReader
from faren.sources.models import FetchTier, SnapshotBundle, SourceSpec
from faren.storage.db import Database
from faren.storage.repositories import (
    AppSettingsRepository,
    ExploreSessionRepository,
    ExploreSessionRow,
    FeedbackRepository,
    RecordRepository,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.storage.secrets import validate_secret_header_bindings_for_plan
from faren.testing.forbidden_llm import ForbiddenLLM
from faren.time import validate_utc_datetime

if TYPE_CHECKING:
    from faren.sources.orchestrator import (
        FetcherProtocol,
        SnapshotStoreProtocol,
        SourceRunOrchestrator,
    )

logger = logging.getLogger(__name__)

DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET: int = 1_000_000
FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV: str = "FAREN_GLOBAL_DAILY_TOKEN_BUDGET"
MAX_SOURCE_NAME_CHARS: int = 120
DEFAULT_EXPLORE_SHUTDOWN_TIMEOUT_S: float = 5.0
SHUTDOWN_CANCEL_FAILURE_REASON: str = "Exploration cancelled during shutdown"
# The model saw the page and found nothing to extract, unlike a budget or provider failure.
_UNREADABLE_PAGE_REASONS: tuple[str, ...] = (
    "Explorer gave up",
    "Explorer session reached maximum turn limit",
)

_ALLOWED_DNS_HOST_CHARS: frozenset[str] = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-_")
_SAFE_SEGMENT_RE: re.Pattern[str] = re.compile(SAFE_SEGMENT_PATTERN, re.ASCII)
_URL_OR_HOST_PATH_RE: re.Pattern[str] = re.compile(
    r"(?P<url>https?://[^\s'\"<>]+)"
    r"|(?P<winpath>[A-Za-z]:\\(?:[^\s'\"<>\\]+\\)*[^\s'\"<>\\]+)"
    r"|(?P<posixpath>(?<![A-Za-z0-9_<:/])/(?:[A-Za-z0-9_.+-]+/)+[A-Za-z0-9_.+-]*)"
)


class ExploreConflictError(Exception):
    """Raised when exploration state or concurrency rules forbid an action (HTTP 409)."""


class ExploreValidationError(Exception):
    """Raised on synchronous pre-flight input, URL, or literal-IP SSRF rejection (HTTP 422/400)."""


class LLMNotConfiguredError(Exception):
    """Raised when exploration is requested without a configured LLM router (HTTP 503)."""


class ExploreSessionNotFoundError(Exception):
    """Raised when an explore session or target source does not exist (HTTP 404)."""


class _OwnedLock:
    """Single-release ownership wrapper around an acquired ``asyncio.Lock``."""

    __slots__ = ("_lock", "_released")

    def __init__(self, lock: asyncio.Lock) -> None:
        self._lock = lock
        self._released = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            if self._lock.locked():
                self._lock.release()


def _is_llm_configured(llm: Any) -> bool:
    """Return True iff ``llm`` is a usable non-None, non-ForbiddenLLM client."""
    return llm is not None and not isinstance(llm, ForbiddenLLM)


def _has_control_char(value: str) -> bool:
    return any(
        ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F or unicodedata.category(ch) in {"Cc", "Zl", "Zp"}
        for ch in value
    )


def _is_plain_loopback(ip: IPv4Address | IPv6Address) -> bool:
    if isinstance(ip, IPv6Address) and (ip.scope_id is not None or ip.ipv4_mapped is not None):
        return False
    return ip.is_loopback


def _redact_host_paths(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        url = match.group("url")
        if url is not None:
            return url
        return "<path>"

    return _URL_OR_HOST_PATH_RE.sub(_replace, text)


def _validate_source_name(name: str) -> str:
    """Validate source name: non-blank, single-line, <= 120 chars, no control chars."""
    if not isinstance(name, str):
        raise ExploreValidationError(f"name must be a string, got {type(name).__name__}")
    if _has_control_char(name):
        raise ExploreValidationError("name must be a single line without control characters")
    cleaned = name.strip()
    if not cleaned:
        raise ExploreValidationError("name must not be empty or whitespace-only")
    if len(cleaned) > MAX_SOURCE_NAME_CHARS:
        raise ExploreValidationError(
            f"name exceeds maximum length of {MAX_SOURCE_NAME_CHARS} characters "
            f"(got {len(cleaned)})"
        )
    return cleaned


_ALLOWED_FETCH_TIERS: frozenset[str] = frozenset({"static_http", "feed", "pdf", "browser"})


def _validate_fetch_tier(fetch_tier: FetchTier | None) -> FetchTier | None:
    if fetch_tier is None:
        return None
    if not isinstance(fetch_tier, str) or fetch_tier not in _ALLOWED_FETCH_TIERS:
        raise ExploreValidationError(
            f"fetch_tier must be one of {sorted(_ALLOWED_FETCH_TIERS)!r} or None, "
            f"got {fetch_tier!r}"
        )
    return fetch_tier


def _validate_note(value: str | None, *, field_name: str) -> str | None:
    try:
        return sanitize_user_note(value, field_name=field_name, max_chars=MAX_USER_NOTE_CHARS)
    except ValueError as exc:
        raise ExploreValidationError(str(exc)) from exc


def _site_name(url: str) -> str:
    """The name the UI suggests for an address: its host without ``www.``."""
    return (urlsplit(url).hostname or url).removeprefix("www.")


def _validate_seed_url_sync(seed_url: str, *, fetch_policy: FetchPolicy) -> str:
    """Synchronously validate URL syntax, scheme, authority, and literal-IP SSRF without DNS.

    Mirrors ``faren.fetch.ssrf.validate_and_resolve_url`` for URL syntax and IP literals while
    deferring DNS resolution to the asynchronous fetch stage (D3).
    """
    if not isinstance(seed_url, str):
        raise ExploreValidationError(f"seed_url must be a string, got {type(seed_url).__name__}")
    if _has_control_char(seed_url):
        raise ExploreValidationError("seed_url must not contain control characters")
    cleaned = seed_url.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ExploreValidationError("seed_url must not be empty or contain whitespace")

    try:
        build_clamped_fetch_plan(cleaned)
    except ValueError as exc:
        raise ExploreValidationError(str(exc)) from exc

    try:
        parsed = urlsplit(cleaned)
    except ValueError as exc:
        raise ExploreValidationError(f"Malformed seed_url: {exc}") from exc

    scheme = parsed.scheme
    if scheme not in ("http", "https"):
        raise ExploreValidationError(f"Unsupported seed_url scheme {scheme!r}")

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise ExploreValidationError(f"Invalid seed_url port: {exc}") from exc

    default_port = 443 if scheme == "https" else 80
    if explicit_port is not None:
        if not (1 <= explicit_port <= 65535):
            raise ExploreValidationError(f"seed_url port out of range: {explicit_port}")
        effective_port = explicit_port
    else:
        effective_port = default_port

    raw_hostname = parsed.hostname
    if not raw_hostname:
        raise ExploreValidationError("seed_url is missing a hostname")
    if "%" in raw_hostname:
        raise ExploreValidationError("Percent-encoded or scoped host is not allowed in seed_url")

    literal_ip: IPv4Address | IPv6Address | None
    if parsed.netloc.startswith("["):
        try:
            literal_ip = IPv6Address(raw_hostname)
        except ValueError as exc:
            raise ExploreValidationError(
                f"Invalid IPv6 literal in seed_url: {raw_hostname!r}"
            ) from exc
    else:
        if ":" in raw_hostname or "[" in raw_hostname or "]" in raw_hostname:
            raise ExploreValidationError(f"Malformed host in seed_url: {raw_hostname!r}")
        if raw_hostname == "." or raw_hostname.startswith(".") or ".." in raw_hostname:
            raise ExploreValidationError(f"Invalid hostname in seed_url: {raw_hostname!r}")
        try:
            ascii_host = raw_hostname.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ExploreValidationError(
                f"Invalid IDNA hostname in seed_url {raw_hostname!r}: {exc}"
            ) from exc
        if ascii_host == "." or ascii_host.startswith(".") or ".." in ascii_host:
            raise ExploreValidationError(f"Invalid hostname in seed_url: {raw_hostname!r}")
        if ascii_host.endswith("."):
            ascii_host = ascii_host[:-1]
        if not ascii_host or len(ascii_host) > 253:
            raise ExploreValidationError(f"Invalid hostname length in seed_url: {raw_hostname!r}")
        if any(ch not in _ALLOWED_DNS_HOST_CHARS for ch in ascii_host):
            raise ExploreValidationError(
                f"Disallowed character in seed_url hostname: {raw_hostname!r}"
            )
        try:
            literal_ip = IPv4Address(ascii_host)
        except ValueError:
            literal_ip = None

    if literal_ip is not None:
        block_reason = classify_ip_blocked(literal_ip)
        if block_reason is not None:
            if not (
                _is_plain_loopback(literal_ip)
                and (str(literal_ip), effective_port) in fetch_policy.dev_loopback_allow
            ):
                raise ExploreValidationError(
                    f"seed_url IP {literal_ip} is blocked by SSRF policy: {block_reason}"
                )

    return cleaned


def _apply_untracked_fields(spec: SourceSpec, untracked: Sequence[str]) -> SourceSpec:
    """Return ``spec`` with ``track_changes=False`` on the named fields (user approval choice)."""
    known = {field.name for field in spec.record_schema.fields}
    unknown = [name for name in untracked if name not in known]
    if unknown:
        raise ExploreValidationError(
            f"untracked_fields contains fields not in the proposed schema: {unknown!r}"
        )
    wanted = set(untracked)
    fields = [
        field.model_copy(update={"track_changes": False}) if field.name in wanted else field
        for field in spec.record_schema.fields
    ]
    schema = spec.record_schema.model_copy(update={"fields": fields})
    return SourceSpec.model_validate(spec.model_copy(update={"record_schema": schema}).model_dump())


def _collect_llm_secrets(llm: Any, extra_secrets: Sequence[str]) -> tuple[str, ...]:
    collected: list[str] = [s for s in extra_secrets if isinstance(s, str) and s]
    if isinstance(llm, LLMRouter):
        for chain in llm.config.chains.values():
            for target in chain:
                raw = target.api_key.get_secret_value()
                if raw:
                    collected.append(raw)
    return tuple(dict.fromkeys(collected))


def _open_snapshot_reader(
    snapshot_store: SnapshotStoreProtocol,
    bundle: SnapshotBundle,
) -> SnapshotReader:
    open_reader_fn = getattr(snapshot_store, "open_reader", None)
    if not callable(open_reader_fn):
        raise RuntimeError(
            f"Snapshot store {type(snapshot_store).__name__} does not implement open_reader()"
        )
    reader = open_reader_fn(bundle)
    if not isinstance(reader, SnapshotReader):
        raise TypeError(f"Expected SnapshotReader, got {type(reader).__name__}")
    return reader


def _cleanup_source_snapshot_files_confined(
    snapshot_store: SnapshotStoreProtocol,
    source_id: str,
    bundle_ids: Sequence[str],
) -> None:
    """Remove all snapshot bundle dirs and empty confined source dir on disk without symlink follow."""  # noqa: E501
    snapshot_store.cleanup_pruned_and_orphan_files(source_id, bundle_ids, frozenset())

    base_dir = getattr(snapshot_store, "base_dir", None)
    if not isinstance(base_dir, Path):
        return
    if _SAFE_SEGMENT_RE.fullmatch(source_id) is None:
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


def _effective_ts(now: datetime, *floors: datetime | None) -> datetime:
    result = now
    for floor in floors:
        if floor is not None and floor > result:
            result = floor
    return result


class ExploreService:
    """Host service orchestrating bounded autonomous exploration, approval, and cleanup (C9/D3)."""

    def __init__(
        self,
        db: Database,
        fetcher: FetcherProtocol,
        snapshot_store: SnapshotStoreProtocol,
        sandbox_runner: SandboxRunner,
        orchestrator: SourceRunOrchestrator,
        fetch_policy: FetchPolicy,
        event_publisher: EventPublisher | None = None,
        llm: Any = None,
        clock: Callable[[], float] = time.monotonic,
        now_fn: Callable[[], datetime] | None = None,
        secrets: Sequence[str] = (),
        *,
        secrets_provider: Callable[[], Sequence[str]] | None = None,
        daily_token_budget: int | None = None,
        max_turns: int = MAX_EXPLORER_TURNS,
        max_total_tokens: int = MAX_EXPLORER_TOTAL_TOKENS,
        max_deadline_s: float = MAX_EXPLORER_DEADLINE_S,
        turn_deadline_s: float = DEFAULT_EXPLORER_TURN_DEADLINE_S,
        shutdown_timeout_s: float = DEFAULT_EXPLORE_SHUTDOWN_TIMEOUT_S,
        radar_id: str | None = None,
    ) -> None:
        if isinstance(secrets, (str, bytes, bytearray)):
            raise TypeError("secrets must be a sequence of strings, not a bare str or bytes")
        if (
            isinstance(shutdown_timeout_s, bool)
            or not isinstance(shutdown_timeout_s, (int, float))
            or not math.isfinite(shutdown_timeout_s)
            or shutdown_timeout_s <= 0.0
        ):
            raise ValueError(
                f"shutdown_timeout_s must be a positive finite number, got {shutdown_timeout_s!r}"
            )

        self._db = db
        self._fetcher = fetcher
        self._snapshot_store = snapshot_store
        self._sandbox_runner = sandbox_runner
        self._orchestrator = orchestrator
        self._fetch_policy = fetch_policy
        self._event_publisher = event_publisher
        self._llm = llm
        self._clock = clock
        self._now_fn: Callable[[], datetime] = (
            now_fn if now_fn is not None else lambda: datetime.now(UTC)
        )
        self._secrets: tuple[str, ...] = _collect_llm_secrets(llm, secrets)
        self._secrets_provider = secrets_provider
        self._daily_token_budget = daily_token_budget
        self._max_turns = max_turns
        self._max_total_tokens = max_total_tokens
        self._max_deadline_s = max_deadline_s
        self._turn_deadline_s = turn_deadline_s
        self._shutdown_timeout_s = float(shutdown_timeout_s)
        self._radar_id = radar_id

        self._closed: bool = False
        self._starting_explore: bool = False
        self._start_done_event: asyncio.Event | None = None
        self._active_task: asyncio.Task[None] | None = None
        self._active_session_id: str | None = None
        self._active_source_id: str | None = None
        self._active_owned_lock: _OwnedLock | None = None

    def _now(self) -> datetime:
        return validate_utc_datetime(self._now_fn())

    def _has_active_explore(self) -> bool:
        if self._starting_explore:
            return True
        return self._active_task is not None and not self._active_task.done()

    def _safe_publish(self, event: SSEEvent) -> None:
        if self._event_publisher is None:
            return
        try:
            self._event_publisher.publish(event)
        except Exception:
            logger.warning(
                "Failed to publish SSE event %s for source %s",
                event.type,
                event.source_id,
                exc_info=True,
            )

    def _active_secrets(self) -> tuple[str, ...]:
        if self._secrets_provider is None:
            return self._secrets
        try:
            dynamic = tuple(self._secrets_provider())
        except Exception:
            return self._secrets
        if not dynamic:
            return self._secrets
        return tuple(dict.fromkeys((*self._secrets, *dynamic)))

    def _sanitize_failure_reason(self, raw_text: str, *, fallback: str) -> str:
        redacted_paths = _redact_host_paths(raw_text)
        cleaned = sanitize_single_line_summary(
            redacted_paths,
            secrets=self._active_secrets(),
            max_chars=500,
        )
        return cleaned or fallback

    def _record_explore_updated_in_tx(
        self,
        conn: sqlite3.Connection,
        session: ExploreSessionRow,
    ) -> SSEEvent:
        event = make_explore_updated_event(
            session.source_id,
            session_id=session.session_id,
            state=session.state,
            turns_used=session.turns_used,
            total_tokens=session.total_tokens,
            preview_record_count=session.preview_record_count,
            failure_reason=session.failure_reason,
            run_id=None,
            radar_id=self._radar_id,
            now=self._now(),
        )
        persist_sse_event_in_tx(conn, event, secrets=self._active_secrets())
        return event

    def _record_graduation_changed_in_tx(
        self,
        conn: sqlite3.Connection,
        source: SourceRow,
        *,
        previous_state: GraduationState,
        reason: str,
    ) -> SSEEvent:
        event = make_graduation_changed_event(
            source.source_id,
            previous_state=previous_state,
            new_state=source.graduation_state,
            probation_verified_runs=source.probation_verified_runs,
            probation_required_runs=source.probation_required_runs,
            reason=reason,
            run_id=None,
            radar_id=self._radar_id,
            now=self._now(),
        )
        persist_sse_event_in_tx(conn, event, secrets=self._active_secrets())
        return event

    def _spawn_explore_task(
        self,
        *,
        session: ExploreSessionRow,
        owned_lock: _OwnedLock,
        next_spec_version: int,
        locked_schema: RecordSchema | None,
        locked_record_key: list[str] | None,
        requested_fetch_tier: FetchTier | None = None,
    ) -> asyncio.Task[None]:
        task = asyncio.create_task(
            self._run_explore_task(
                session_id=session.session_id,
                source_id=session.source_id,
                seed_url=session.seed_url,
                goal=session.goal,
                feedback_note=session.feedback_note,
                next_spec_version=next_spec_version,
                locked_schema=locked_schema,
                locked_record_key=locked_record_key,
                owned_lock=owned_lock,
                requested_fetch_tier=requested_fetch_tier,
                secret_header_refs=session.secret_header_refs,
            ),
            name=f"faren-explore-{session.session_id}",
        )
        self._active_task = task
        self._active_session_id = session.session_id
        self._active_source_id = session.source_id
        self._active_owned_lock = owned_lock

        def _on_task_done(done_task: asyncio.Task[None]) -> None:
            owned_lock.release()
            if self._active_task is done_task:
                self._active_task = None
                self._active_session_id = None
                self._active_source_id = None
                self._active_owned_lock = None

        task.add_done_callback(_on_task_done)
        return task

    def _check_sign_in_in_tx(
        self,
        conn: sqlite3.Connection,
        seed_url: str,
        tier: FetchTier | None,
        refs: Mapping[str, str],
    ) -> None:
        """Reject a saved sign-in that cannot be sent to ``seed_url`` before the task starts."""
        if not refs:
            return
        if tier == "browser":
            raise ExploreValidationError("A saved sign-in cannot be used with the browser reader")
        try:
            plan = build_clamped_fetch_plan(
                seed_url, tier=tier or "static_http", secret_header_refs=refs
            )
        except ValueError as exc:
            raise ExploreValidationError(str(exc)) from exc
        errors = validate_secret_header_bindings_for_plan(conn, plan, policy=self._fetch_policy)
        if errors:
            raise ExploreValidationError("; ".join(errors))

    async def _cleanup_unspawned_session(
        self,
        session_id: str,
        *,
        failure_reason: str,
    ) -> None:
        """Best-effort shielded cleanup marking an unspawned running session as failed."""
        cleanup_task = asyncio.create_task(
            self._mark_session_failed(session_id, failure_reason=failure_reason),
            name=f"faren-explore-cleanup-{session_id}",
        )

        def _consume_cleanup_result(done: asyncio.Task[ExploreSessionRow | None]) -> None:
            if not done.cancelled():
                exc = done.exception()
                if exc is not None:
                    logger.warning(
                        "Best-effort cleanup of unspawned explore session %s failed: %s",
                        session_id,
                        exc,
                    )

        cleanup_task.add_done_callback(_consume_cleanup_result)
        try:
            await asyncio.wait_for(
                asyncio.shield(cleanup_task),
                timeout=min(2.0, self._shutdown_timeout_s),
            )
        except (TimeoutError, asyncio.CancelledError, Exception):
            pass

    async def start_new_source_explore(
        self,
        *,
        name: str,
        seed_url: str,
        goal: str | None = None,
        fetch_tier: FetchTier | None = None,
        secret_header_refs: Mapping[str, str] | None = None,
    ) -> tuple[SourceRow, ExploreSessionRow]:
        """Validate inputs synchronously (D3), persist exploring source/session, and start task."""
        clean_name = _validate_source_name(name)
        clean_goal = _validate_note(goal, field_name="goal")
        clean_url = _validate_seed_url_sync(seed_url, fetch_policy=self._fetch_policy)
        clean_tier = _validate_fetch_tier(fetch_tier)
        clean_refs = dict(secret_header_refs or {})

        if not _is_llm_configured(self._llm):
            raise LLMNotConfiguredError(
                "No LLM provider is configured; set OPENROUTER_API_KEY or configure model_configs"
            )
        if self._closed:
            raise ExploreConflictError("ExploreService is shutting down")
        if self._has_active_explore():
            raise ExploreConflictError("Another exploration session is already running")

        source_id = f"src_{new_ulid()}"
        session_id = f"exp_{new_ulid()}"
        source_lock = self._orchestrator.get_source_lock(source_id)
        if source_lock.locked():
            raise ExploreConflictError(f"Source {source_id!r} is currently busy")

        start_done = asyncio.Event()
        self._starting_explore = True
        self._start_done_event = start_done
        owned_lock: _OwnedLock | None = None
        task_spawned = False
        cleaned_up = False
        try:
            await source_lock.acquire()
            owned_lock = _OwnedLock(source_lock)

            def _create_tx(
                conn: sqlite3.Connection,
            ) -> tuple[SourceRow, ExploreSessionRow, SSEEvent]:
                if ExploreSessionRepository.has_any_running(conn):
                    raise ExploreConflictError("Another exploration session is already running")
                self._check_sign_in_in_tx(conn, clean_url, clean_tier, clean_refs)
                now = self._now()
                source_row = SourceRow(
                    source_id=source_id,
                    name=clean_name,
                    seed_url=clean_url,
                    active_spec_version=None,
                    graduation_state="exploring",
                    health_state="healthy",
                    baseline_established=False,
                    consecutive_suspect_runs=0,
                    schema_locked=False,
                    probation_verified_runs=0,
                    probation_required_runs=2,
                    created_at=now,
                    updated_at=now,
                )
                session_row = ExploreSessionRow(
                    session_id=session_id,
                    source_id=source_id,
                    state="running",
                    goal=clean_goal,
                    feedback_note=None,
                    seed_url=clean_url,
                    secret_header_refs=clean_refs,
                    confirm_schema_reset=False,
                    created_at=now,
                    updated_at=now,
                )
                SourceRepository.insert(conn, source_row)
                ExploreSessionRepository.insert(conn, session_row)
                created_event = self._record_explore_updated_in_tx(conn, session_row)
                return source_row, session_row, created_event

            source_row, session_row, created_event = await self._db.run(_create_tx)
            if self._closed:
                cleaned_up = True
                await self._cleanup_unspawned_session(
                    session_id,
                    failure_reason=SHUTDOWN_CANCEL_FAILURE_REASON,
                )
                raise ExploreConflictError("ExploreService is shutting down")

            self._safe_publish(created_event)
            self._spawn_explore_task(
                session=session_row,
                owned_lock=owned_lock,
                next_spec_version=1,
                locked_schema=None,
                locked_record_key=None,
                requested_fetch_tier=clean_tier,
            )
            task_spawned = True
            return source_row, session_row
        except BaseException as exc:
            if (
                not task_spawned
                and not cleaned_up
                and not isinstance(
                    exc,
                    (ExploreConflictError, ExploreSessionNotFoundError, ExploreValidationError),
                )
            ):
                await self._cleanup_unspawned_session(
                    session_id,
                    failure_reason=(
                        SHUTDOWN_CANCEL_FAILURE_REASON
                        if isinstance(exc, asyncio.CancelledError)
                        else f"Exploration aborted before start: {type(exc).__name__}: {exc}"
                    ),
                )
            raise
        finally:
            self._starting_explore = False
            if self._start_done_event is start_done:
                self._start_done_event = None
            start_done.set()
            if owned_lock is not None and not task_spawned:
                owned_lock.release()

    async def _fetch_rendered(self, seed_url: str) -> list[FetchedDocument]:
        """Read ``seed_url`` in the browser, or return nothing when that is not possible."""
        try:
            return list(
                await self._fetcher.fetch_plan(build_clamped_fetch_plan(seed_url, tier="browser"))
            )
        except FetchError as exc:
            logger.info("No rendered copy of the page for exploration: %s", exc)
            return []

    async def _mark_session_failed(
        self,
        session_id: str,
        *,
        failure_reason: str,
        duration_ms: float | None = None,
        snapshot_bundle_id: str | None = None,
        explorer_model: str | None = None,
        turns_used: int | None = None,
        total_tokens: int | None = None,
        trace: list[dict[str, Any]] | None = None,
    ) -> ExploreSessionRow | None:
        clean_reason = self._sanitize_failure_reason(failure_reason, fallback="Exploration failed")

        def _update_tx(conn: sqlite3.Connection) -> tuple[ExploreSessionRow, SSEEvent] | None:
            current = ExploreSessionRepository.get(conn, session_id)
            if current is None or current.state != "running":
                return None
            now = self._now()
            finished_at = _effective_ts(now, current.created_at)
            updated_at = _effective_ts(now, current.created_at, current.updated_at, finished_at)
            resolved_duration = (
                max(0.0, duration_ms)
                if duration_ms is not None
                else max(0.0, (finished_at - current.created_at).total_seconds() * 1000.0)
            )
            updated = current.model_copy(
                update={
                    "state": "failed",
                    "snapshot_bundle_id": (
                        snapshot_bundle_id
                        if snapshot_bundle_id is not None
                        else current.snapshot_bundle_id
                    ),
                    "candidate_spec": None,
                    "preview_records": None,
                    "preview_record_count": 0,
                    "explorer_model": (
                        explorer_model if explorer_model is not None else current.explorer_model
                    ),
                    "turns_used": turns_used if turns_used is not None else current.turns_used,
                    "total_tokens": (
                        total_tokens if total_tokens is not None else current.total_tokens
                    ),
                    "duration_ms": resolved_duration,
                    "failure_reason": clean_reason,
                    "trace": trace if trace is not None else current.trace,
                    "updated_at": updated_at,
                    "finished_at": finished_at,
                }
            )
            saved = ExploreSessionRepository.update(conn, updated)
            failed_event = self._record_explore_updated_in_tx(conn, saved)
            return saved, failed_event

        updated_pair = await self._db.run(_update_tx)
        if updated_pair is None:
            return None
        updated_row, failed_event = updated_pair
        self._safe_publish(failed_event)
        return updated_row

    async def _run_explore_task(
        self,
        *,
        session_id: str,
        source_id: str,
        seed_url: str,
        goal: str | None,
        feedback_note: str | None,
        next_spec_version: int,
        locked_schema: RecordSchema | None,
        locked_record_key: list[str] | None,
        owned_lock: _OwnedLock,
        requested_fetch_tier: FetchTier | None = None,
        secret_header_refs: Mapping[str, str] | None = None,
    ) -> None:
        started_mono = self._clock()
        bundle_id: str | None = None
        try:
            # Step 1: Fetch single-page seed URL under full SSRF policy (auto-detecting PDF).
            initial_tier: FetchTier = (
                requested_fetch_tier if requested_fetch_tier is not None else "static_http"
            )
            sign_in = dict(secret_header_refs or {})
            fetch_plan = build_clamped_fetch_plan(
                seed_url, tier=initial_tier, secret_header_refs=sign_in
            )
            try:
                documents = await self._fetcher.fetch_plan(fetch_plan)
            except FetchError as fetch_exc:
                duration_ms = max(0.0, (self._clock() - started_mono) * 1000.0)
                await self._mark_session_failed(
                    session_id,
                    failure_reason=str(fetch_exc),
                    duration_ms=duration_ms,
                )
                return

            if not documents:
                duration_ms = max(0.0, (self._clock() - started_mono) * 1000.0)
                await self._mark_session_failed(
                    session_id,
                    failure_reason="Fetcher returned no documents for seed URL",
                    duration_ms=duration_ms,
                )
                return

            resolved_tier: FetchTier = initial_tier
            if requested_fetch_tier is None and is_pdf_magic(documents[0].raw_bytes):
                resolved_tier = "pdf"

            # Step 2: Persist snapshot bundle on disk & in SQLite, then open SnapshotReader.
            fetched_at = self._now()
            bundle = await asyncio.to_thread(
                self._snapshot_store.save_bundle,
                source_id,
                documents,
                fetched_at=fetched_at,
            )

            def _persist_snapshot_tx(conn: sqlite3.Connection) -> None:
                SnapshotRepository.insert(conn, bundle, pinned=False)
                current = ExploreSessionRepository.get(conn, session_id)
                if current is not None and current.state == "running":
                    now = self._now()
                    ExploreSessionRepository.update(
                        conn,
                        current.model_copy(
                            update={
                                "snapshot_bundle_id": bundle.bundle_id,
                                "updated_at": _effective_ts(
                                    now, current.created_at, current.updated_at
                                ),
                            }
                        ),
                    )

            await self._db.run(_persist_snapshot_tx)
            bundle_id = bundle.bundle_id
            reader = await asyncio.to_thread(_open_snapshot_reader, self._snapshot_store, bundle)

            # Step 3: Execute bounded ExplorerAgent with post-commit progress updates.
            async def _on_progress(turns_used: int, total_tokens: int) -> None:
                def _progress_tx(
                    conn: sqlite3.Connection,
                ) -> tuple[ExploreSessionRow, SSEEvent] | None:
                    current = ExploreSessionRepository.get(conn, session_id)
                    if current is None or current.state != "running":
                        return None
                    now = self._now()
                    saved = ExploreSessionRepository.update(
                        conn,
                        current.model_copy(
                            update={
                                "turns_used": turns_used,
                                "total_tokens": total_tokens,
                                "updated_at": _effective_ts(
                                    now, current.created_at, current.updated_at
                                ),
                            }
                        ),
                    )
                    progressed_event = self._record_explore_updated_in_tx(conn, saved)
                    return saved, progressed_event

                progressed_pair = await self._db.run(_progress_tx)
                if progressed_pair is not None:
                    self._safe_publish(progressed_pair[1])

            ephemeral_store: _EphemeralSnapshotStore | None = (
                self._snapshot_store
                if isinstance(self._snapshot_store, _EphemeralSnapshotStore)
                else None
            )
            ui_locale: str | None
            try:
                ui_locale = await self._db.run(AppSettingsRepository.get_ui_locale)
            except Exception:
                ui_locale = None
            agent = ExplorerAgent(
                llm=self._llm,
                sandbox_runner=self._sandbox_runner,
                fetcher=self._fetcher,
                snapshot_store=ephemeral_store,
                clock=self._clock,
                max_turns=self._max_turns,
                max_total_tokens=self._max_total_tokens,
                max_deadline_s=self._max_deadline_s,
                turn_deadline_s=self._turn_deadline_s,
                daily_token_budget=self._daily_token_budget,
                secrets=self._active_secrets(),
            )

            async def _explore_page() -> ExplorerOutcome:
                return await agent.explore(
                    source_id=source_id,
                    seed_url=seed_url,
                    bundle=bundle,
                    reader=reader,
                    budget_key=f"source:{source_id}",
                    fetch_tier=resolved_tier,
                    goal=goal,
                    feedback_note=feedback_note,
                    locked_schema=locked_schema,
                    locked_record_key=locked_record_key,
                    next_spec_version=next_spec_version,
                    on_progress=_on_progress,
                    ui_locale=ui_locale,
                )

            outcome = await _explore_page()

            if (
                requested_fetch_tier is None
                and resolved_tier == "static_http"
                and not sign_in
                and outcome.state != "awaiting_approval"
                and (outcome.failure_reason or "").startswith(_UNREADABLE_PAGE_REASONS)
            ):
                # The plain page held no records; many sites draw them with JavaScript.
                rendered = await self._fetch_rendered(seed_url)
                if rendered:
                    bundle = await asyncio.to_thread(
                        self._snapshot_store.save_bundle,
                        source_id,
                        rendered,
                        fetched_at=self._now(),
                    )
                    await self._db.run(_persist_snapshot_tx)
                    bundle_id = bundle.bundle_id
                    reader = await asyncio.to_thread(
                        _open_snapshot_reader, self._snapshot_store, bundle
                    )
                    resolved_tier = "browser"
                    outcome = await _explore_page()

            if outcome.candidate_spec is not None and sign_in:
                signed_plan = outcome.candidate_spec.fetch_plan.model_copy(
                    update={"secret_header_refs": sign_in}
                )
                outcome = outcome.model_copy(
                    update={
                        "candidate_spec": outcome.candidate_spec.model_copy(
                            update={"fetch_plan": signed_plan}
                        )
                    }
                )

            if outcome.candidate_spec is not None and goal and locked_schema is None:
                outcome = outcome.model_copy(
                    update={"candidate_spec": track_goal_fields(outcome.candidate_spec, goal)}
                )

            duration_ms = max(0.0, (self._clock() - started_mono) * 1000.0)
            trace_dicts = [t.model_dump() for t in outcome.traces]

            # Step 4: awaiting_approval -> atomically pin snapshot & save candidate spec + preview.
            if outcome.state == "awaiting_approval":
                candidate_spec = outcome.candidate_spec
                if candidate_spec is None:
                    await self._mark_session_failed(
                        session_id,
                        failure_reason="Explorer returned awaiting_approval without candidate_spec",
                        duration_ms=duration_ms,
                        snapshot_bundle_id=bundle.bundle_id,
                        explorer_model=outcome.explorer_model,
                        turns_used=outcome.turns_used,
                        total_tokens=outcome.total_tokens,
                        trace=trace_dicts,
                    )
                    return

                def _awaiting_tx(
                    conn: sqlite3.Connection,
                ) -> tuple[ExploreSessionRow, SSEEvent] | None:
                    current = ExploreSessionRepository.get(conn, session_id)
                    if current is None or current.state != "running":
                        return None
                    SnapshotRepository.pin(conn, bundle.bundle_id)
                    now = self._now()
                    finished_at = _effective_ts(now, current.created_at)
                    updated_at = _effective_ts(
                        now, current.created_at, current.updated_at, finished_at
                    )
                    updated = current.model_copy(
                        update={
                            "state": "awaiting_approval",
                            "snapshot_bundle_id": bundle.bundle_id,
                            "candidate_spec": candidate_spec,
                            "preview_records": list(outcome.preview_records),
                            "preview_record_count": outcome.preview_record_count,
                            "explorer_model": outcome.explorer_model,
                            "turns_used": outcome.turns_used,
                            "total_tokens": outcome.total_tokens,
                            "duration_ms": duration_ms,
                            "failure_reason": None,
                            "trace": trace_dicts,
                            "updated_at": updated_at,
                            "finished_at": finished_at,
                        }
                    )
                    saved = ExploreSessionRepository.update(conn, updated)
                    awaiting_event = self._record_explore_updated_in_tx(conn, saved)
                    return saved, awaiting_event

                awaiting_pair = await self._db.run(_awaiting_tx)
                if awaiting_pair is not None:
                    self._safe_publish(awaiting_pair[1])
                return

            # Step 5: failed -> persist failure_reason with zero candidate spec.
            await self._mark_session_failed(
                session_id,
                failure_reason=outcome.failure_reason or "Exploration failed",
                duration_ms=duration_ms,
                snapshot_bundle_id=bundle.bundle_id,
                explorer_model=outcome.explorer_model,
                turns_used=outcome.turns_used,
                total_tokens=outcome.total_tokens,
                trace=trace_dicts,
            )
        except asyncio.CancelledError:
            # Step 6: Graceful shutdown cancellation -> mark session failed cleanly.
            duration_ms = max(0.0, (self._clock() - started_mono) * 1000.0)
            try:
                await asyncio.wait_for(
                    self._mark_session_failed(
                        session_id,
                        failure_reason=SHUTDOWN_CANCEL_FAILURE_REASON,
                        duration_ms=duration_ms,
                        snapshot_bundle_id=bundle_id,
                    ),
                    timeout=min(2.0, self._shutdown_timeout_s),
                )
            except Exception:
                logger.warning(
                    "Best-effort failed state update during cancellation failed for session %s",
                    session_id,
                    exc_info=True,
                )
            raise
        except Exception as exc:
            # Step 7: Unexpected error -> never crash the event loop; persist sanitized failure.
            logger.warning(
                "Unexpected error during explore session %s for source %s",
                session_id,
                source_id,
                exc_info=True,
            )
            duration_ms = max(0.0, (self._clock() - started_mono) * 1000.0)
            try:
                await self._mark_session_failed(
                    session_id,
                    failure_reason=f"{type(exc).__name__}: {exc}",
                    duration_ms=duration_ms,
                    snapshot_bundle_id=bundle_id,
                )
            except Exception:
                logger.warning(
                    "Failed to persist unexpected explore failure for session %s",
                    session_id,
                    exc_info=True,
                )
        finally:
            owned_lock.release()

    async def approve_session(
        self,
        session_id: str,
        *,
        untracked_fields: Sequence[str] | None = None,
        schedule_enabled: bool = True,
        schedule_interval_s: int = DEFAULT_APPROVED_SCHEDULE_INTERVAL_S,
    ) -> tuple[SourceRow, ExploreSessionRow, SourceSpec]:
        """Atomically approve an ``awaiting_approval`` session, lock schema, and enter probation.

        ``untracked_fields`` turns ``track_changes`` off for the named proposed fields before the
        schema is locked; unknown names raise ``ExploreValidationError``.

        The first approval also turns the automatic checks on and makes the first one due now.
        A source that was approved before keeps the schedule its owner chose.
        """
        untracked = list(dict.fromkeys(untracked_fields or ()))
        initial_session = await self._db.run(
            lambda conn: ExploreSessionRepository.get(conn, session_id)
        )
        if initial_session is None:
            raise ExploreSessionNotFoundError(f"Explore session not found: {session_id!r}")

        source_lock = self._orchestrator.get_source_lock(initial_session.source_id)
        if source_lock.locked():
            raise ExploreConflictError(
                f"Source {initial_session.source_id!r} is currently busy with an active operation"
            )

        async with source_lock:

            def _approve_tx(
                conn: sqlite3.Connection,
            ) -> tuple[SourceRow, ExploreSessionRow, SourceSpec, list[SSEEvent]]:
                session = ExploreSessionRepository.get(conn, session_id)
                if session is None:
                    raise ExploreSessionNotFoundError(f"Explore session not found: {session_id!r}")
                if session.state != "awaiting_approval" or session.candidate_spec is None:
                    raise ExploreConflictError(
                        f"Explore session {session_id!r} is in state {session.state!r} "
                        "and cannot be approved"
                    )

                source = SourceRepository.get(conn, session.source_id)
                if source is None:
                    raise ExploreSessionNotFoundError(f"Source not found: {session.source_id!r}")

                candidate_spec = SourceSpec.model_validate(session.candidate_spec.model_dump())
                if untracked:
                    candidate_spec = _apply_untracked_fields(candidate_spec, untracked)

                if source.schema_locked and not session.confirm_schema_reset:
                    active_spec = SourceSpecRepository.get_active(conn, source.source_id)
                    if active_spec is None:
                        raise ExploreConflictError(
                            f"Cannot verify Schema Lock for source {source.source_id!r}: "
                            "active SourceSpec is missing"
                        )
                    if not schemas_match_for_lock(
                        active_spec.record_schema,
                        candidate_spec.record_schema,
                        active_spec.record_key,
                        candidate_spec.record_key,
                    ):
                        raise ExploreConflictError(
                            f"Candidate spec for session {session_id!r} violates Schema Lock "
                            "(record_schema or record_key changed without confirm_schema_reset)"
                        )

                now = self._now()
                next_version = (
                    SourceSpecRepository.latest_version(conn, source.source_id) or 0
                ) + 1
                spec_to_save = candidate_spec.model_copy(update={"version": next_version})
                SourceSpecRepository.insert(conn, source.source_id, spec_to_save, created_at=now)

                if session.snapshot_bundle_id is not None:
                    SnapshotRepository.pin(conn, session.snapshot_bundle_id)

                prev_graduation = source.graduation_state
                source_updates: dict[str, Any] = {
                    "active_spec_version": next_version,
                    "schema_locked": True,
                    "graduation_state": "probation",
                    "probation_verified_runs": 0,
                    "repair_attempts_for_incident": 0,
                    "updated_at": _effective_ts(now, source.created_at, source.updated_at),
                }
                if source.active_spec_version is None:
                    source_updates.update(
                        {
                            "schedule_enabled": schedule_enabled,
                            "schedule_interval_s": schedule_interval_s,
                            "next_run_at": now if schedule_enabled else None,
                        }
                    )
                if session.confirm_schema_reset:
                    # Explicit baseline reset: clear records, stale feedback (D5), and
                    # last_run_at/last_healthy_at (m10) while keeping change_events history intact.
                    RecordRepository.delete_all_for_source(conn, source.source_id)
                    FeedbackRepository.delete_for_source(conn, source.source_id)
                    source_updates.update(
                        {
                            "baseline_established": False,
                            "consecutive_suspect_runs": 0,
                            "health_state": "healthy",
                            "last_run_at": None,
                            "last_healthy_at": None,
                            "last_healthy_bundle_id": None,
                        }
                    )

                updated_source = SourceRepository.update(
                    conn,
                    source.model_copy(update=source_updates),
                )
                finished_at = _effective_ts(now, session.created_at)
                updated_session = ExploreSessionRepository.update(
                    conn,
                    session.model_copy(
                        update={
                            "state": "approved",
                            "updated_at": _effective_ts(
                                now, session.created_at, session.updated_at, finished_at
                            ),
                            "finished_at": finished_at,
                        }
                    ),
                )
                approved_events = [
                    self._record_explore_updated_in_tx(conn, updated_session),
                    self._record_graduation_changed_in_tx(
                        conn,
                        updated_source,
                        previous_state=prev_graduation,
                        reason="explore_approved",
                    ),
                ]
                return updated_source, updated_session, spec_to_save, approved_events

            updated_source, updated_session, saved_spec, approved_events = await self._db.run(
                _approve_tx
            )

        for evt in approved_events:
            self._safe_publish(evt)
        return updated_source, updated_session, saved_spec

    async def reject_session(
        self,
        session_id: str,
        *,
        feedback_note: str | None = None,
        retry: bool = False,
    ) -> tuple[ExploreSessionRow, ExploreSessionRow | None]:
        """Reject an ``awaiting_approval`` session and optionally start a follow-up session."""
        if not isinstance(retry, bool):
            raise ExploreValidationError(f"retry must be a bool, got {type(retry).__name__}")
        clean_feedback = _validate_note(feedback_note, field_name="feedback_note")

        initial_session = await self._db.run(
            lambda conn: ExploreSessionRepository.get(conn, session_id)
        )
        if initial_session is None:
            raise ExploreSessionNotFoundError(f"Explore session not found: {session_id!r}")
        if initial_session.state != "awaiting_approval":
            raise ExploreConflictError(
                f"Explore session {session_id!r} is in state {initial_session.state!r} "
                "and cannot be rejected"
            )

        source_id = initial_session.source_id
        source_lock = self._orchestrator.get_source_lock(source_id)

        if not retry:
            if source_lock.locked():
                raise ExploreConflictError(f"Source {source_id!r} is currently busy")
            async with source_lock:

                def _reject_only_tx(
                    conn: sqlite3.Connection,
                ) -> tuple[ExploreSessionRow, SSEEvent]:
                    current = ExploreSessionRepository.get(conn, session_id)
                    if current is None:
                        raise ExploreSessionNotFoundError(
                            f"Explore session not found: {session_id!r}"
                        )
                    if current.state != "awaiting_approval":
                        raise ExploreConflictError(
                            f"Explore session {session_id!r} is in state {current.state!r} "
                            "and cannot be rejected"
                        )
                    now = self._now()
                    finished_at = _effective_ts(now, current.created_at)
                    saved = ExploreSessionRepository.update(
                        conn,
                        current.model_copy(
                            update={
                                "state": "rejected",
                                "feedback_note": clean_feedback,
                                "updated_at": _effective_ts(
                                    now, current.created_at, current.updated_at, finished_at
                                ),
                                "finished_at": finished_at,
                            }
                        ),
                    )
                    rejected_event = self._record_explore_updated_in_tx(conn, saved)
                    return saved, rejected_event

                rejected_row, rejected_event = await self._db.run(_reject_only_tx)
            self._safe_publish(rejected_event)
            return rejected_row, None

        if not _is_llm_configured(self._llm):
            raise LLMNotConfiguredError(
                "No LLM provider is configured; set OPENROUTER_API_KEY or configure model_configs"
            )
        if self._closed:
            raise ExploreConflictError("ExploreService is shutting down")
        if self._has_active_explore():
            raise ExploreConflictError("Another exploration session is already running")
        if source_lock.locked():
            raise ExploreConflictError(f"Source {source_id!r} is currently busy")

        new_session_id = f"exp_{new_ulid()}"
        start_done = asyncio.Event()
        self._starting_explore = True
        self._start_done_event = start_done
        owned_lock: _OwnedLock | None = None
        task_spawned = False
        cleaned_up = False
        try:
            await source_lock.acquire()
            owned_lock = _OwnedLock(source_lock)

            def _reject_and_retry_tx(
                conn: sqlite3.Connection,
            ) -> tuple[
                SourceRow,
                GraduationState,
                ExploreSessionRow,
                ExploreSessionRow,
                int,
                RecordSchema | None,
                list[str] | None,
                FetchTier | None,
                list[SSEEvent],
                SSEEvent,
            ]:
                if ExploreSessionRepository.has_any_running(conn):
                    raise ExploreConflictError("Another exploration session is already running")
                current = ExploreSessionRepository.get(conn, session_id)
                if current is None:
                    raise ExploreSessionNotFoundError(f"Explore session not found: {session_id!r}")
                if current.state != "awaiting_approval":
                    raise ExploreConflictError(
                        f"Explore session {session_id!r} is in state {current.state!r} "
                        "and cannot be rejected"
                    )
                source = SourceRepository.get(conn, current.source_id)
                if source is None:
                    raise ExploreSessionNotFoundError(f"Source not found: {current.source_id!r}")

                locked_schema: RecordSchema | None = None
                locked_key: list[str] | None = None
                inherited_tier: FetchTier | None = (
                    current.candidate_spec.fetch_plan.tier
                    if current.candidate_spec is not None
                    else None
                )
                active_spec = SourceSpecRepository.get_active(conn, source.source_id)
                if inherited_tier is None and active_spec is not None:
                    inherited_tier = active_spec.fetch_plan.tier
                if source.schema_locked and not current.confirm_schema_reset:
                    if active_spec is None:
                        raise ExploreConflictError(
                            f"Cannot enforce Schema Lock for source {source.source_id!r}: "
                            "active SourceSpec is missing"
                        )
                    locked_schema = active_spec.record_schema
                    locked_key = list(active_spec.record_key)

                now = self._now()
                finished_at = _effective_ts(now, current.created_at)
                rejected = ExploreSessionRepository.update(
                    conn,
                    current.model_copy(
                        update={
                            "state": "rejected",
                            "feedback_note": clean_feedback,
                            "updated_at": _effective_ts(
                                now, current.created_at, current.updated_at, finished_at
                            ),
                            "finished_at": finished_at,
                        }
                    ),
                )
                prev_graduation = source.graduation_state
                updated_source = source
                if source.graduation_state != "exploring":
                    updated_source = SourceRepository.update(
                        conn,
                        source.model_copy(
                            update={
                                "graduation_state": "exploring",
                                "probation_verified_runs": 0,
                                "updated_at": _effective_ts(
                                    now, source.created_at, source.updated_at
                                ),
                            }
                        ),
                    )

                new_session = ExploreSessionRow(
                    session_id=new_session_id,
                    source_id=source.source_id,
                    state="running",
                    goal=current.goal,
                    feedback_note=clean_feedback,
                    seed_url=source.seed_url,
                    secret_header_refs=current.secret_header_refs,
                    confirm_schema_reset=current.confirm_schema_reset,
                    target_schema=locked_schema,
                    target_record_key=locked_key,
                    created_at=now,
                    updated_at=now,
                )
                ExploreSessionRepository.insert(conn, new_session)
                next_ver = (SourceSpecRepository.latest_version(conn, source.source_id) or 0) + 1
                pre_spawn_events: list[SSEEvent] = [
                    self._record_explore_updated_in_tx(conn, rejected),
                ]
                if prev_graduation != "exploring":
                    pre_spawn_events.append(
                        self._record_graduation_changed_in_tx(
                            conn,
                            updated_source,
                            previous_state=prev_graduation,
                            reason="reexplore_started",
                        )
                    )
                new_session_event = self._record_explore_updated_in_tx(conn, new_session)
                return (
                    updated_source,
                    prev_graduation,
                    rejected,
                    new_session,
                    next_ver,
                    locked_schema,
                    locked_key,
                    inherited_tier,
                    pre_spawn_events,
                    new_session_event,
                )

            (
                updated_source,
                prev_graduation,
                rejected_row,
                new_session_row,
                next_version,
                locked_schema,
                locked_key,
                inherited_tier,
                pre_spawn_events,
                new_session_event,
            ) = await self._db.run(_reject_and_retry_tx)

            for evt in pre_spawn_events:
                self._safe_publish(evt)
            if self._closed:
                cleaned_up = True
                await self._cleanup_unspawned_session(
                    new_session_id,
                    failure_reason=SHUTDOWN_CANCEL_FAILURE_REASON,
                )
                raise ExploreConflictError("ExploreService is shutting down")

            self._safe_publish(new_session_event)
            self._spawn_explore_task(
                session=new_session_row,
                owned_lock=owned_lock,
                next_spec_version=next_version,
                locked_schema=locked_schema,
                locked_record_key=locked_key,
                requested_fetch_tier=inherited_tier,
            )
            task_spawned = True
            return rejected_row, new_session_row
        except BaseException as exc:
            if (
                not task_spawned
                and not cleaned_up
                and not isinstance(
                    exc,
                    (ExploreConflictError, ExploreSessionNotFoundError, ExploreValidationError),
                )
            ):
                await self._cleanup_unspawned_session(
                    new_session_id,
                    failure_reason=(
                        SHUTDOWN_CANCEL_FAILURE_REASON
                        if isinstance(exc, asyncio.CancelledError)
                        else f"Exploration aborted before start: {type(exc).__name__}: {exc}"
                    ),
                )
            raise
        finally:
            self._starting_explore = False
            if self._start_done_event is start_done:
                self._start_done_event = None
            start_done.set()
            if owned_lock is not None and not task_spawned:
                owned_lock.release()

    async def start_reexplore(
        self,
        source_id: str,
        *,
        feedback_note: str | None = None,
        confirm_schema_reset: bool = False,
        fetch_tier: FetchTier | None = None,
        seed_url: str | None = None,
        secret_header_refs: Mapping[str, str] | None = None,
    ) -> ExploreSessionRow:
        """Start a new exploration session for an existing source (with or without schema reset).

        ``seed_url`` corrects the address of a source that was never approved.
        """
        clean_url = (
            _validate_seed_url_sync(seed_url, fetch_policy=self._fetch_policy)
            if seed_url is not None
            else None
        )
        if not isinstance(confirm_schema_reset, bool):
            raise ExploreValidationError(
                f"confirm_schema_reset must be a bool, got {type(confirm_schema_reset).__name__}"
            )
        clean_feedback = _validate_note(feedback_note, field_name="feedback_note")
        clean_tier = _validate_fetch_tier(fetch_tier)

        if not _is_llm_configured(self._llm):
            raise LLMNotConfiguredError(
                "No LLM provider is configured; set OPENROUTER_API_KEY or configure model_configs"
            )
        if self._closed:
            raise ExploreConflictError("ExploreService is shutting down")
        if self._has_active_explore():
            raise ExploreConflictError("Another exploration session is already running")

        source_lock = self._orchestrator.get_source_lock(source_id)
        if source_lock.locked():
            raise ExploreConflictError(f"Source {source_id!r} is currently busy")

        new_session_id = f"exp_{new_ulid()}"
        start_done = asyncio.Event()
        self._starting_explore = True
        self._start_done_event = start_done
        owned_lock: _OwnedLock | None = None
        task_spawned = False
        cleaned_up = False
        try:
            await source_lock.acquire()
            owned_lock = _OwnedLock(source_lock)

            def _reexplore_tx(
                conn: sqlite3.Connection,
            ) -> tuple[
                SourceRow,
                GraduationState,
                list[ExploreSessionRow],
                ExploreSessionRow,
                int,
                RecordSchema | None,
                list[str] | None,
                FetchTier | None,
                list[SSEEvent],
                SSEEvent,
            ]:
                if ExploreSessionRepository.has_any_running(conn):
                    raise ExploreConflictError("Another exploration session is already running")

                source = SourceRepository.get(conn, source_id)
                if source is None:
                    raise ExploreSessionNotFoundError(f"Source not found: {source_id!r}")
                if source.health_state in ("confirmed_drift", "repairing"):
                    raise ExploreConflictError(
                        f"Source {source.source_id!r} cannot be re-explored while automatic "
                        f"repair is active ({source.health_state!r})"
                    )

                now = self._now()
                if clean_url is not None and clean_url != source.seed_url:
                    if source.active_spec_version is not None:
                        raise ExploreConflictError(
                            f"The address of approved source {source.source_id!r} cannot change"
                        )
                    source = SourceRepository.update(
                        conn,
                        source.model_copy(
                            update={
                                "seed_url": clean_url,
                                # A name taken from the mistyped site moves along with it.
                                **(
                                    {"name": _site_name(clean_url)}
                                    if source.name == _site_name(source.seed_url)
                                    else {}
                                ),
                                "updated_at": _effective_ts(
                                    now, source.created_at, source.updated_at
                                ),
                            }
                        ),
                    )
                inherited_goal = ExploreSessionRepository.latest_goal(conn, source_id)
                refs = (
                    dict(secret_header_refs)
                    if secret_header_refs is not None
                    else ExploreSessionRepository.latest_secret_header_refs(conn, source_id)
                )

                locked_schema: RecordSchema | None = None
                locked_key: list[str] | None = None
                inherited_tier: FetchTier | None = clean_tier
                active_spec = SourceSpecRepository.get_active(conn, source.source_id)
                if inherited_tier is None and active_spec is not None:
                    inherited_tier = active_spec.fetch_plan.tier
                if source.schema_locked and not confirm_schema_reset:
                    if active_spec is None:
                        raise ExploreConflictError(
                            f"Cannot enforce Schema Lock for source {source.source_id!r}: "
                            "active SourceSpec is missing"
                        )
                    locked_schema = active_spec.record_schema
                    locked_key = list(active_spec.record_key)

                self._check_sign_in_in_tx(conn, source.seed_url, inherited_tier, refs)

                rejected_priors: list[ExploreSessionRow] = []
                while True:
                    prior_awaiting = ExploreSessionRepository.latest_for_source(
                        conn,
                        source_id,
                        state="awaiting_approval",
                    )
                    if prior_awaiting is None:
                        break
                    finished_at = _effective_ts(now, prior_awaiting.created_at)
                    rejected_prior = ExploreSessionRepository.update(
                        conn,
                        prior_awaiting.model_copy(
                            update={
                                "state": "rejected",
                                "updated_at": _effective_ts(
                                    now,
                                    prior_awaiting.created_at,
                                    prior_awaiting.updated_at,
                                    finished_at,
                                ),
                                "finished_at": finished_at,
                            }
                        ),
                    )
                    rejected_priors.append(rejected_prior)

                prev_graduation = source.graduation_state
                updated_source = source
                if source.graduation_state != "exploring":
                    updated_source = SourceRepository.update(
                        conn,
                        source.model_copy(
                            update={
                                "graduation_state": "exploring",
                                "probation_verified_runs": 0,
                                "updated_at": _effective_ts(
                                    now, source.created_at, source.updated_at
                                ),
                            }
                        ),
                    )

                new_session = ExploreSessionRow(
                    session_id=new_session_id,
                    source_id=source.source_id,
                    state="running",
                    goal=inherited_goal,
                    feedback_note=clean_feedback,
                    seed_url=source.seed_url,
                    secret_header_refs=refs,
                    confirm_schema_reset=confirm_schema_reset,
                    target_schema=locked_schema,
                    target_record_key=locked_key,
                    created_at=now,
                    updated_at=now,
                )
                ExploreSessionRepository.insert(conn, new_session)
                next_ver = (SourceSpecRepository.latest_version(conn, source.source_id) or 0) + 1
                pre_spawn_events: list[SSEEvent] = [
                    self._record_explore_updated_in_tx(conn, rejected_prior)
                    for rejected_prior in rejected_priors
                ]
                if prev_graduation != "exploring":
                    pre_spawn_events.append(
                        self._record_graduation_changed_in_tx(
                            conn,
                            updated_source,
                            previous_state=prev_graduation,
                            reason="reexplore_started",
                        )
                    )
                new_session_event = self._record_explore_updated_in_tx(conn, new_session)
                return (
                    updated_source,
                    prev_graduation,
                    rejected_priors,
                    new_session,
                    next_ver,
                    locked_schema,
                    locked_key,
                    inherited_tier,
                    pre_spawn_events,
                    new_session_event,
                )

            (
                updated_source,
                prev_graduation,
                rejected_priors,
                session_row,
                next_version,
                locked_schema,
                locked_key,
                inherited_tier,
                pre_spawn_events,
                new_session_event,
            ) = await self._db.run(_reexplore_tx)

            for evt in pre_spawn_events:
                self._safe_publish(evt)
            if self._closed:
                cleaned_up = True
                await self._cleanup_unspawned_session(
                    new_session_id,
                    failure_reason=SHUTDOWN_CANCEL_FAILURE_REASON,
                )
                raise ExploreConflictError("ExploreService is shutting down")

            self._safe_publish(new_session_event)
            self._spawn_explore_task(
                session=session_row,
                owned_lock=owned_lock,
                next_spec_version=next_version,
                locked_schema=locked_schema,
                locked_record_key=locked_key,
                requested_fetch_tier=inherited_tier,
            )
            task_spawned = True
            return session_row
        except BaseException as exc:
            if (
                not task_spawned
                and not cleaned_up
                and not isinstance(
                    exc,
                    (ExploreConflictError, ExploreSessionNotFoundError, ExploreValidationError),
                )
            ):
                await self._cleanup_unspawned_session(
                    new_session_id,
                    failure_reason=(
                        SHUTDOWN_CANCEL_FAILURE_REASON
                        if isinstance(exc, asyncio.CancelledError)
                        else f"Exploration aborted before start: {type(exc).__name__}: {exc}"
                    ),
                )
            raise
        finally:
            self._starting_explore = False
            if self._start_done_event is start_done:
                self._start_done_event = None
            start_done.set()
            if owned_lock is not None and not task_spawned:
                owned_lock.release()

    async def delete_unapproved_source(self, source_id: str) -> None:
        """Delete an unapproved exploring source and remove its snapshot files on disk."""
        await self.delete_source(source_id, allow_approved=False)

    async def delete_source(self, source_id: str, *, allow_approved: bool) -> None:
        """Delete a source with all of its history and remove its snapshot files on disk.

        Approved sources (records, specs, runs, briefs, feedback) are deleted only with
        ``allow_approved=True``, the API's explicit ``confirm=true``. A source that is busy, being
        repaired or being explored is never deleted.
        """
        source_lock = self._orchestrator.get_source_lock(source_id)
        if source_lock.locked():
            raise ExploreConflictError(f"Source {source_id!r} is currently busy")

        async with source_lock:

            def _delete_tx(conn: sqlite3.Connection) -> list[str]:
                source = SourceRepository.get(conn, source_id)
                if source is None:
                    raise ExploreSessionNotFoundError(f"Source not found: {source_id!r}")
                if source.health_state in ("confirmed_drift", "repairing"):
                    raise ExploreConflictError(
                        f"Source {source.source_id!r} cannot be re-explored while automatic "
                        f"repair is active ({source.health_state!r})"
                    )
                is_draft = (
                    source.graduation_state == "exploring" and source.active_spec_version is None
                )
                if not is_draft and not allow_approved:
                    raise ExploreConflictError(
                        f"Source {source_id!r} has already been approved or is not exploring "
                        "and cannot be deleted as an unapproved draft"
                    )
                if ExploreSessionRepository.latest_for_source(conn, source_id, state="running"):
                    raise ExploreConflictError(
                        f"Source {source_id!r} has an active running explore session"
                    )
                bundle_ids = SnapshotRepository.list_bundle_ids_for_source(conn, source_id)
                SourceRepository.delete(conn, source_id)
                return bundle_ids

            bundle_ids = await self._db.run(_delete_tx)

        try:
            await asyncio.to_thread(
                _cleanup_source_snapshot_files_confined,
                self._snapshot_store,
                source_id,
                bundle_ids,
            )
        except Exception:
            logger.warning(
                "Best-effort snapshot disk cleanup failed after deleting source %s",
                source_id,
                exc_info=True,
            )

    async def wait_for_session(
        self,
        session_id: str,
        *,
        timeout_s: float = 30.0,
    ) -> ExploreSessionRow:
        """Wait for an active explore session task to finish and return its persisted row."""
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s)
            or timeout_s <= 0.0
        ):
            raise ValueError(f"timeout_s must be a positive finite number, got {timeout_s!r}")

        task = self._active_task if self._active_session_id == session_id else None
        if task is not None and not task.done():
            done, _ = await asyncio.wait({task}, timeout=float(timeout_s))
            if task not in done:
                raise TimeoutError(
                    f"Explore session {session_id!r} did not complete within {timeout_s}s"
                )
            with suppress(BaseException):
                task.result()

        row = await self._db.run(lambda conn: ExploreSessionRepository.get(conn, session_id))
        if row is None:
            raise ExploreSessionNotFoundError(f"Explore session not found: {session_id!r}")
        return row

    async def close(self) -> None:
        """Cancel any active explore task on shutdown and ensure DB session is marked failed."""
        self._closed = True
        start_done = self._start_done_event
        if start_done is not None and not start_done.is_set():
            with suppress(TimeoutError):
                await asyncio.wait_for(start_done.wait(), timeout=self._shutdown_timeout_s)

        task = self._active_task
        session_id = self._active_session_id
        owned_lock = self._active_owned_lock

        if task is not None and not task.done():
            task.cancel()
            done, _ = await asyncio.wait({task}, timeout=self._shutdown_timeout_s)
            if task in done:
                with suppress(BaseException):
                    task.result()
            else:
                logger.warning(
                    "Explore task for session %s did not exit within %.1fs during shutdown",
                    session_id,
                    self._shutdown_timeout_s,
                )

        if session_id is not None:
            try:
                await asyncio.wait_for(
                    self._mark_session_failed(
                        session_id,
                        failure_reason=SHUTDOWN_CANCEL_FAILURE_REASON,
                    ),
                    timeout=min(2.0, self._shutdown_timeout_s),
                )
            except Exception:
                logger.warning(
                    "Shutdown fallback failed-transition for explore session %s failed",
                    session_id,
                    exc_info=True,
                )

        if owned_lock is not None and (task is None or task.done()):
            owned_lock.release()


__all__ = [
    "DEFAULT_EXPLORE_SHUTDOWN_TIMEOUT_S",
    "DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET",
    "FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV",
    "MAX_SOURCE_NAME_CHARS",
    "SHUTDOWN_CANCEL_FAILURE_REASON",
    "ExploreConflictError",
    "ExploreService",
    "ExploreSessionNotFoundError",
    "ExploreValidationError",
    "LLMNotConfiguredError",
]
