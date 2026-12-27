"""Non-blocking manual multi-source Radar batch runner (C4, C9, n2).

Enforces at most 1 in-flight manual batch per ``radar_id``, skips ``exploring``,
``confirmed_drift``, ``repairing``, and currently locked member sources, bounds member execution
with the shared concurrency semaphore (<= 2), and consolidates member ``pending``
briefs into a single cross-source ``RadarBrief`` + Web alert via ``AnalystService``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from faren.radar.models import ScheduledRunExecutor
from faren.storage import repositories as _repositories
from faren.time import validate_utc_datetime

if TYPE_CHECKING:
    from faren.agent.analyst import AnalystService
    from faren.storage.db import Database
    from faren.storage.repositories import SourceRow

logger = logging.getLogger(__name__)


class RadarNotFoundError(Exception):
    """Raised when a requested Radar does not exist."""

    def __init__(self, radar_id: str, message: str | None = None) -> None:
        self.radar_id = radar_id
        super().__init__(message or f"Radar not found: {radar_id!r}")


class RadarBatchAlreadyRunningError(Exception):
    """Raised when a Radar batch run is already in flight or the service is shutting down."""

    def __init__(self, radar_id: str, message: str | None = None) -> None:
        self.radar_id = radar_id
        super().__init__(
            message or f"Radar batch run is already in progress for radar {radar_id!r}"
        )


@dataclass(frozen=True, slots=True)
class RadarBatchStartResult:
    """Synchronous acceptance result returned for ``POST /api/radars/{radar_id}/run`` (202)."""

    radar_id: str
    accepted_source_ids: tuple[str, ...]
    skipped_source_ids: tuple[str, ...]
    started_at: datetime


def _default_now() -> datetime:
    return datetime.now(UTC)


def _validate_positive_finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number > 0, got {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{name} must be a finite number > 0, got {value!r}")
    return numeric


@functools.cache
def _clean_skip_exception_types() -> tuple[type[BaseException], ...]:
    """Resolve exceptions that represent clean per-member skips during batch execution."""
    from faren.sources.orchestrator import (
        RunAlreadyInProgressError,
        SourceNotFoundError,
        SourceRepairInProgressError,
    )
    from faren.sources.probation import SourceNotReadyError

    return (
        RunAlreadyInProgressError,
        SourceNotReadyError,
        SourceNotFoundError,
        SourceRepairInProgressError,
    )


def _is_member_eligible(source: SourceRow, *, executor: ScheduledRunExecutor) -> bool:
    """Return True iff a Radar member source can be launched in a manual batch run."""
    if source.graduation_state == "exploring" or source.active_spec_version is None:
        return False
    if source.health_state in ("confirmed_drift", "repairing"):
        return False
    return not executor.get_source_lock(source.source_id).locked()


class RadarBatchService:
    """Tracks non-blocking manual Radar batch runs (max 1 in-flight per ``radar_id``)."""

    def __init__(
        self,
        *,
        db: Database,
        executor: ScheduledRunExecutor,
        analyst_service: AnalystService | None = None,
        concurrency_semaphore: asyncio.Semaphore | None = None,
        max_concurrent_runs: int = 2,
        now_fn: Callable[[], datetime] = _default_now,
    ) -> None:
        if (
            isinstance(max_concurrent_runs, bool)
            or not isinstance(max_concurrent_runs, int)
            or max_concurrent_runs < 1
        ):
            raise ValueError(
                f"max_concurrent_runs must be an int >= 1, got {max_concurrent_runs!r}"
            )
        self._db = db
        self._executor = executor
        self._analyst_service = analyst_service
        self._concurrency_semaphore = (
            concurrency_semaphore
            if concurrency_semaphore is not None
            else asyncio.Semaphore(max_concurrent_runs)
        )
        self._now_fn = now_fn
        # Maps active radar_id -> background task (None while pre-spawn DB check is in flight).
        self._active_by_radar: dict[str, asyncio.Task[None] | None] = {}
        self._tasks: dict[asyncio.Task[None], str] = {}
        self._background_errors: list[BaseException] = []
        self._closed = False

    @property
    def closed(self) -> bool:
        """Return True once ``close()`` has been called."""
        return self._closed

    @property
    def active_radar_ids(self) -> frozenset[str]:
        """Immutable snapshot of Radar IDs that currently have an active batch."""
        return frozenset(self._active_by_radar.keys())

    def is_batch_running(self, radar_id: str) -> bool:
        """Return True iff ``radar_id`` currently has an in-flight manual batch run."""
        return radar_id in self._active_by_radar

    async def start_batch(self, radar_id: str) -> RadarBatchStartResult:
        """Validate Radar, classify members, and launch a background batch (C4, n2)."""
        if not isinstance(radar_id, str) or not radar_id.strip():
            raise RadarNotFoundError(str(radar_id))
        if radar_id in self._active_by_radar:
            raise RadarBatchAlreadyRunningError(radar_id)
        if self._closed:
            raise RadarBatchAlreadyRunningError(
                radar_id,
                f"Radar batch service is shutting down for radar {radar_id!r}",
            )

        # Mark active synchronously BEFORE awaiting SQLite to close TOCTOU overlap windows.
        self._active_by_radar[radar_id] = None
        handed_off = False
        try:

            def _load_members(conn: sqlite3.Connection) -> list[SourceRow] | None:
                radar = _repositories.RadarRepository.get(conn, radar_id)
                if radar is None:
                    return None
                return _repositories.SourceRepository.list_by_radar(conn, radar_id)

            members = await self._db.run(_load_members)
            if members is None:
                raise RadarNotFoundError(radar_id)
            if self._closed:
                raise RadarBatchAlreadyRunningError(
                    radar_id,
                    f"Radar batch service is shutting down for radar {radar_id!r}",
                )

            eligible_ids: list[str] = []
            skipped_ids: list[str] = []
            for member in members:
                if _is_member_eligible(member, executor=self._executor):
                    eligible_ids.append(member.source_id)
                else:
                    skipped_ids.append(member.source_id)

            started_at = validate_utc_datetime(self._now_fn())
            if not eligible_ids:
                return RadarBatchStartResult(
                    radar_id=radar_id,
                    accepted_source_ids=(),
                    skipped_source_ids=tuple(skipped_ids),
                    started_at=started_at,
                )

            task = asyncio.create_task(
                self._execute_batch(radar_id, tuple(eligible_ids)),
                name=f"faren-radar-batch:{radar_id}",
            )
            self._active_by_radar[radar_id] = task
            self._tasks[task] = radar_id
            task.add_done_callback(self._on_task_done)
            handed_off = True

            return RadarBatchStartResult(
                radar_id=radar_id,
                accepted_source_ids=tuple(eligible_ids),
                skipped_source_ids=tuple(skipped_ids),
                started_at=started_at,
            )
        finally:
            if not handed_off and self._active_by_radar.get(radar_id) is None:
                self._active_by_radar.pop(radar_id, None)

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        radar_id = self._tasks.pop(task, None)
        if radar_id is not None and self._active_by_radar.get(radar_id) is task:
            self._active_by_radar.pop(radar_id, None)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            self._background_errors.append(exc)
            if not isinstance(exc, AssertionError):
                logger.error(
                    "Radar batch task %s failed (%s): %s",
                    task.get_name(),
                    type(exc).__name__,
                    exc,
                )

    async def _execute_batch(self, radar_id: str, source_ids: Sequence[str]) -> None:
        completed_run_ids: list[str] = []
        current = asyncio.current_task()
        try:

            async def _run_member(source_id: str) -> None:
                async with self._concurrency_semaphore:
                    if self._closed:
                        return
                    if self._executor.get_source_lock(source_id).locked():
                        logger.debug(
                            "Radar batch %s skipping locked member source %s",
                            radar_id,
                            source_id,
                        )
                        return
                    try:
                        result = await self._executor.run_source(
                            source_id,
                            trigger="manual",
                            defer_analyst_dispatch=True,
                        )
                    except asyncio.CancelledError:
                        raise
                    except AssertionError:
                        raise
                    except _clean_skip_exception_types() as exc:
                        logger.debug(
                            "Radar batch %s skipped member source %s cleanly: %s",
                            radar_id,
                            source_id,
                            exc,
                        )
                        return
                    except Exception:
                        logger.exception(
                            "Radar batch %s member source %s failed unexpectedly",
                            radar_id,
                            source_id,
                        )
                        return
                    completed_run_ids.append(result.run_id)

            outcomes = await asyncio.gather(
                *(_run_member(sid) for sid in source_ids),
                return_exceptions=True,
            )
            for outcome in outcomes:
                if isinstance(outcome, AssertionError):
                    raise outcome
            for outcome in outcomes:
                if isinstance(outcome, asyncio.CancelledError):
                    raise outcome
            for outcome in outcomes:
                if isinstance(outcome, BaseException):
                    raise outcome

            if self._closed or self._analyst_service is None or not completed_run_ids:
                return

            run_ids_snapshot = tuple(completed_run_ids)

            def _collect_pending_brief_ids(conn: sqlite3.Connection) -> list[str]:
                brief_ids: list[str] = []
                for rid in run_ids_snapshot:
                    row = _repositories.RadarBriefRepository.get_by_run_id(conn, rid)
                    if (
                        row is not None
                        and row.status == "pending"
                        and (row.radar_id is None or row.radar_id == radar_id)
                    ):
                        brief_ids.append(row.brief_id)
                return brief_ids

            pending_brief_ids = await self._db.run(_collect_pending_brief_ids)
            if not pending_brief_ids or self._closed:
                return

            await self._analyst_service.consolidate_radar_batch_pending_briefs(
                radar_id=radar_id,
                pending_brief_ids=pending_brief_ids,
            )
        finally:
            if current is not None and self._active_by_radar.get(radar_id) is current:
                self._active_by_radar.pop(radar_id, None)

    async def wait_idle(self) -> None:
        """Await all tracked Radar batch tasks and propagate uncaught failures (C6)."""
        collected: list[BaseException] = []
        seen_ids: set[int] = set()

        def _record_error(exc: BaseException) -> None:
            if isinstance(exc, asyncio.CancelledError):
                return
            exc_id = id(exc)
            if exc_id not in seen_ids:
                seen_ids.add(exc_id)
                collected.append(exc)

        while self._tasks:
            batch = list(self._tasks)
            results = await asyncio.gather(*batch, return_exceptions=True)
            for item in results:
                if isinstance(item, BaseException):
                    _record_error(item)

        while self._background_errors:
            _record_error(self._background_errors.pop(0))

        if collected:
            for err in collected:
                if isinstance(err, AssertionError):
                    raise err
            raise collected[0]

    async def close(self, timeout_s: float = 5.0) -> None:
        """Cancel/await active Radar batch tasks within one deadline; never swallow AssertionError (C9)."""  # noqa: E501
        timeout = _validate_positive_finite(timeout_s, "timeout_s")
        self._closed = True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        collected: list[BaseException] = []
        seen_ids: set[int] = set()

        def _record_error(exc: BaseException) -> None:
            if isinstance(exc, asyncio.CancelledError):
                return
            exc_id = id(exc)
            if exc_id not in seen_ids:
                seen_ids.add(exc_id)
                collected.append(exc)

        pending = list(self._tasks)
        if pending:
            for task in pending:
                if not task.done():
                    task.cancel()
            remaining = max(0.0, deadline - loop.time())
            done, still_pending = await asyncio.wait(pending, timeout=remaining)
            for task in done:
                try:
                    task.result()
                except asyncio.CancelledError:
                    pass
                except BaseException as exc:
                    _record_error(exc)
            if still_pending:
                logger.warning(
                    "RadarBatchService shutdown timed out with %d task(s) still pending "
                    "after %.1fs",
                    len(still_pending),
                    timeout,
                )

        # Yield once so done callbacks drain _background_errors cleanly.
        await asyncio.sleep(0)
        while self._background_errors:
            _record_error(self._background_errors.pop(0))

        for err in collected:
            if isinstance(err, AssertionError):
                raise err


__all__ = [
    "RadarBatchAlreadyRunningError",
    "RadarBatchService",
    "RadarBatchStartResult",
    "RadarNotFoundError",
]
