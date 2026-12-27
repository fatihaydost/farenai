"""Zero-mock L4 end-to-end fixture integration suite over real loopback TCP sockets and SQLite WAL.

Every test in this module is marked ``@pytest.mark.fixture`` and runs the complete real stack:
- Standalone breakable scholarship fixture uvicorn server (``start_fixture_server``).
- Real FarenAI FastAPI + ``_FarenUvicornServer`` bound to a pre-bound ephemeral loopback TCP socket
  with ``ForbiddenLLM()`` injected to prove zero LLM access in M1a.
- Real ``httpx.AsyncClient(trust_env=False)`` over loopback TCP (both REST and live SSE).
- Real SQLite WAL file and real on-disk ``SnapshotStore`` directory.
- Dynamic ``Origin: http://127.0.0.1:{actual_port}`` + ``Content-Type: application/json`` writes.
"""

from __future__ import annotations

import asyncio
import socket
import sqlite3
from collections.abc import AsyncIterator, Callable
from collections.abc import Set as AbstractSet
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
import uvicorn

from faren.__main__ import _FarenUvicornServer
from faren.api.app import create_app
from faren.api.dto import (
    ChangeEventsListResponse,
    HealthResponse,
    RecordsListResponse,
    RunTriggerResponse,
    SourceDetailDTO,
    SourceRebaselineResponse,
    SourceSummaryDTO,
)
from faren.events import (
    DiffComputedEvent,
    ExtractCompletedEvent,
    FetchCompletedEvent,
    HealthChangedEvent,
    RunFinishedEvent,
    SSEEvent,
    SystemHeartbeatEvent,
    parse_sse_event,
)
from faren.fetch.ssrf import FetchPolicy
from faren.sources.builtin_extractors import build_fixture_announcements_spec
from faren.storage.db import Database
from faren.storage.repositories import SourceRepository, SourceRow, SourceSpecRepository
from faren.testing.fixture_app import FixtureMode, FixtureServerHandle, start_fixture_server
from faren.testing.forbidden_llm import ForbiddenLLM

_STARTUP_TIMEOUT_S: float = 5.0
_SHUTDOWN_TIMEOUT_S: float = 5.0
_SSE_TIMEOUT_S: float = 5.0
_UNSET: object = object()


class _NoSignalFarenServer(_FarenUvicornServer):
    """FarenAI uvicorn server subclass skipping process-wide signal handlers inside pytest."""

    def install_signal_handlers(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class FarenServerHandle:
    """Connection metadata for a running real FarenAI uvicorn instance."""

    host: str
    port: int
    base_url: str

    @property
    def write_headers(self) -> dict[str, str]:
        """Return Origin + JSON Content-Type headers using FarenAI's actual dynamic bind_port."""
        return {
            "Origin": f"http://{self.host}:{self.port}",
            "Content-Type": "application/json",
        }


@asynccontextmanager
async def start_faren_server(
    *,
    db_path: Path,
    fetch_policy: FetchPolicy | Callable[[int], FetchPolicy],
    snapshot_dir: Path | None = None,
    heartbeat_interval_s: float = 5.0,
    analyst_llm: Any = _UNSET,
) -> AsyncIterator[FarenServerHandle]:
    """Serve FarenAI's real FastAPI app on a pre-bound ephemeral loopback TCP socket (C2).

    Binds ``("127.0.0.1", 0)`` first, passes the OS-assigned ``actual_port`` into
    ``create_app(bind_port=actual_port, llm=ForbiddenLLM(), ...)``, serves via
    ``_NoSignalFarenServer`` with ``sockets=[sock]``, waits until ``GET /api/health``
    returns 200, and tears down SSE streams, uvicorn, and the listening socket cleanly.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        actual_port = int(sock.getsockname()[1])
        resolved_policy = fetch_policy(actual_port) if callable(fetch_policy) else fetch_policy
        app_kwargs: dict[str, Any] = {
            "db_path": db_path,
            "bind_port": actual_port,
            "fetch_policy": resolved_policy,
            "snapshot_dir": snapshot_dir,
            "llm": ForbiddenLLM(),
            "heartbeat_interval_s": heartbeat_interval_s,
        }
        if analyst_llm is not _UNSET:
            app_kwargs["analyst_llm"] = analyst_llm
        app = create_app(**app_kwargs)
    except Exception:
        sock.close()
        raise

    base_url = f"http://127.0.0.1:{actual_port}"
    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=actual_port,
        log_level="error",
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=1,
    )
    server = _NoSignalFarenServer(config)
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))

    try:
        async with httpx.AsyncClient(base_url=base_url, trust_env=False, timeout=1.0) as probe:
            deadline = asyncio.get_running_loop().time() + _STARTUP_TIMEOUT_S
            while True:
                if serve_task.done():
                    serve_task.result()
                    raise RuntimeError("FarenAI uvicorn server exited before becoming healthy")
                if server.started:
                    try:
                        resp = await probe.get("/api/health")
                        if resp.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                if asyncio.get_running_loop().time() > deadline:
                    raise TimeoutError(
                        f"Timed out waiting for FarenAI server on {base_url}/api/health"
                    )
                await asyncio.sleep(0.02)

        yield FarenServerHandle(host="127.0.0.1", port=actual_port, base_url=base_url)
    finally:
        server._close_event_streams()
        server.should_exit = True
        try:
            if not serve_task.done():
                try:
                    await asyncio.wait_for(serve_task, timeout=_SHUTDOWN_TIMEOUT_S)
                except TimeoutError:
                    server.force_exit = True
                    serve_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await serve_task
            else:
                with suppress(Exception):
                    serve_task.result()
        finally:
            sock.close()


class _LiveSSECollector:
    """Real TCP SSE subscriber for ``GET /api/events`` validating wire framing and envelopes."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url
        self._ready = asyncio.Event()
        self._changed = asyncio.Condition()
        self._events: list[SSEEvent] = []
        self._reader_error: BaseException | None = None
        self._client: httpx.AsyncClient | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    async def start(self, *, timeout_s: float = _SSE_TIMEOUT_S) -> None:
        """Open ``GET /api/events`` and wait until the initial ``system.heartbeat`` arrives."""
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            trust_env=False,
            timeout=httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=5.0),
        )
        self._task = asyncio.create_task(self._read_loop())
        ready_wait = asyncio.create_task(self._ready.wait())
        try:
            done, _ = await asyncio.wait(
                {ready_wait, self._task},
                timeout=timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if ready_wait not in done:
                if self._task.done():
                    self._task.result()
                raise TimeoutError("Timed out waiting for initial SSE system.heartbeat")
        finally:
            if not ready_wait.done():
                ready_wait.cancel()
                with suppress(asyncio.CancelledError):
                    await ready_wait

    async def aclose(self) -> None:
        """Stop reading and close the real HTTP streaming client cleanly."""
        self._stopping = True
        task = self._task
        self._task = None
        client = self._client
        self._client = None
        if task is not None:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            else:
                with suppress(Exception):
                    task.result()
        if client is not None:
            await client.aclose()

    async def _read_loop(self) -> None:
        assert self._client is not None
        try:
            async with self._client.stream("GET", "/api/events") as response:
                if response.status_code != 200:
                    raise AssertionError(f"Expected 200 on /api/events, got {response.status_code}")
                content_type = response.headers.get("content-type", "")
                if not content_type.startswith("text/event-stream"):
                    raise AssertionError(f"Expected text/event-stream, got {content_type!r}")

                current: dict[str, str] = {}
                data_lines: list[str] = []
                async for line in response.aiter_lines():
                    if line == "":
                        if current or data_lines:
                            if data_lines:
                                current["data"] = "\n".join(data_lines)
                            parsed = parse_sse_event(current.get("data", ""))
                            if current.get("event") != parsed.type:
                                raise AssertionError(
                                    f"SSE event header {current.get('event')!r} != payload type "
                                    f"{parsed.type!r}"
                                )
                            if current.get("id") != parsed.event_id:
                                raise AssertionError(
                                    f"SSE id header {current.get('id')!r} != payload event_id "
                                    f"{parsed.event_id!r}"
                                )
                            async with self._changed:
                                self._events.append(parsed)
                                if isinstance(parsed, SystemHeartbeatEvent):
                                    self._ready.set()
                                self._changed.notify_all()
                            current = {}
                            data_lines = []
                        continue
                    if line.startswith(":"):
                        continue
                    field, _, value = line.partition(":")
                    if value.startswith(" "):
                        value = value[1:]
                    if field == "data":
                        data_lines.append(value)
                    else:
                        current[field] = value
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            if not self._stopping:
                self._reader_error = exc
                async with self._changed:
                    self._changed.notify_all()
                raise

    def domain_events_for_run(self, run_id: str) -> list[SSEEvent]:
        """Return all non-heartbeat SSE events received for ``run_id`` in wire order."""
        return [
            evt
            for evt in self._events
            if not isinstance(evt, SystemHeartbeatEvent) and evt.run_id == run_id
        ]

    async def wait_for_run_finished(
        self,
        *,
        source_id: str,
        exclude_run_ids: AbstractSet[str] = frozenset(),
        expected_run_id: str | None = None,
        timeout_s: float = _SSE_TIMEOUT_S,
    ) -> RunFinishedEvent:
        """Wait until a matching ``run.finished`` event arrives over the live TCP SSE stream."""

        def _find() -> RunFinishedEvent | None:
            for evt in self._events:
                if not isinstance(evt, RunFinishedEvent):
                    continue
                if evt.source_id != source_id:
                    continue
                if expected_run_id is not None and evt.run_id != expected_run_id:
                    continue
                if evt.run_id in exclude_run_ids:
                    continue
                return evt
            return None

        async def _wait() -> RunFinishedEvent:
            async with self._changed:
                while True:
                    found = _find()
                    if found is not None:
                        return found
                    if self._reader_error is not None:
                        raise self._reader_error
                    await self._changed.wait()

        return await asyncio.wait_for(_wait(), timeout=timeout_s)


@asynccontextmanager
async def _open_live_sse(base_url: str) -> AsyncIterator[_LiveSSECollector]:
    """Open and cleanly close a live ``GET /api/events`` SSE collector."""
    collector = _LiveSSECollector(base_url)
    try:
        await collector.start()
        yield collector
    finally:
        await collector.aclose()


async def _seed_fixture_source(
    db_path: Path,
    *,
    source_id: str,
    seed_url: str,
    name: str = "Scholarship Announcements Fixture",
) -> None:
    """Create a real SQLite WAL database and seed one fixture source and active SourceSpec."""
    now = datetime.now(UTC)
    spec = build_fixture_announcements_spec(seed_url)
    db = Database(db_path)
    await db.initialize()
    try:

        def _insert(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id=source_id,
                    name=name,
                    seed_url=seed_url,
                    active_spec_version=1,
                    graduation_state="scripted",
                    created_at=now,
                    updated_at=now,
                ),
            )
            SourceSpecRepository.insert(conn, source_id, spec, created_at=now)

        await db.run(_insert)
    finally:
        await db.close()


async def _set_fixture_mode(
    client: httpx.AsyncClient,
    fixture: FixtureServerHandle,
    mode: FixtureMode,
) -> None:
    resp = await client.post(f"{fixture.base_url}/_fixture/mode", json={"mode": mode})
    assert resp.status_code == 200, f"POST /_fixture/mode failed ({resp.status_code}): {resp.text}"
    assert resp.json() == {"mode": mode}


async def _trigger_run(
    client: httpx.AsyncClient,
    faren: FarenServerHandle,
    source_id: str,
) -> RunTriggerResponse:
    resp = await client.post(
        f"{faren.base_url}/api/sources/{source_id}/run",
        headers=faren.write_headers,
        content=b"{}",
    )
    assert resp.status_code == 200, f"POST /run failed ({resp.status_code}): {resp.text}"
    return RunTriggerResponse.model_validate(resp.json())


async def _get_health(client: httpx.AsyncClient, faren: FarenServerHandle) -> HealthResponse:
    resp = await client.get(f"{faren.base_url}/api/health")
    assert resp.status_code == 200
    return HealthResponse.model_validate(resp.json())


async def _get_source_detail(
    client: httpx.AsyncClient,
    faren: FarenServerHandle,
    source_id: str,
) -> SourceDetailDTO:
    resp = await client.get(f"{faren.base_url}/api/sources/{source_id}")
    assert resp.status_code == 200
    return SourceDetailDTO.model_validate(resp.json())


async def _get_records(
    client: httpx.AsyncClient,
    faren: FarenServerHandle,
    source_id: str,
    *,
    status: Literal["active", "gone", "all"] = "all",
) -> RecordsListResponse:
    resp = await client.get(
        f"{faren.base_url}/api/sources/{source_id}/records",
        params={"status": status},
    )
    assert resp.status_code == 200
    return RecordsListResponse.model_validate(resp.json())


async def _get_change_events(
    client: httpx.AsyncClient,
    faren: FarenServerHandle,
    source_id: str,
) -> ChangeEventsListResponse:
    resp = await client.get(f"{faren.base_url}/api/sources/{source_id}/change-events")
    assert resp.status_code == 200
    return ChangeEventsListResponse.model_validate(resp.json())


@pytest.mark.fixture
async def test_l4_baseline_and_v1_to_v2_live_diff_and_sse(tmp_path: Path) -> None:
    """Baseline v1 -> live v2 diff over real TCP sockets, SQLite WAL, and live SSE refetch."""
    source_id = "src_l4_baseline_v2"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        await _seed_fixture_source(
            db_path,
            source_id=source_id,
            seed_url=f"{fixture.base_url}/announcements",
        )
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture.port)}))

        async with (
            start_faren_server(
                db_path=db_path,
                fetch_policy=policy,
                snapshot_dir=snapshot_dir,
                analyst_llm=None,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=5.0) as client,
            _open_live_sse(faren.base_url) as sse,
        ):
            # Health confirms SQLite WAL mode and exact dev_loopback_allow entry.
            health = await _get_health(client, faren)
            assert health.status == "ok"
            assert health.db_journal_mode == "wal"
            assert health.schema_version is not None
            assert health.dev_loopback_allow == [f"127.0.0.1:{fixture.port}"]

            # Sources listing reflects seeded pre-baseline source.
            list_resp = await client.get(f"{faren.base_url}/api/sources")
            assert list_resp.status_code == 200
            summaries = [SourceSummaryDTO.model_validate(item) for item in list_resp.json()]
            assert [s.source_id for s in summaries] == [source_id]
            assert summaries[0].baseline_established is False
            assert summaries[0].active_record_count == 0
            assert summaries[0].health_state == "healthy"
            assert summaries[0].is_stale is False

            # Dynamic bind_port Origin guard rejects disallowed ports over real TCP.
            disallowed_port = next(
                candidate for candidate in (9999, 9998, 9997) if candidate not in (faren.port, 5173)
            )
            rejected = await client.post(
                f"{faren.base_url}/api/sources/{source_id}/run",
                headers={
                    "Origin": f"http://127.0.0.1:{disallowed_port}",
                    "Content-Type": "application/json",
                },
                content=b"{}",
            )
            assert rejected.status_code == 403

            # --- Run 1: v1 baseline (SSE subscriber already connected before trigger) ---
            v1_post_task = asyncio.create_task(_trigger_run(client, faren, source_id))
            try:
                v1_finished_sse = await sse.wait_for_run_finished(source_id=source_id)
                v1_detail = await _get_source_detail(client, faren, source_id)
                v1_records_page = await _get_records(client, faren, source_id, status="active")
                v1_events_page = await _get_change_events(client, faren, source_id)
                v1_run = await v1_post_task
            except BaseException as err:
                if not v1_post_task.done():
                    v1_post_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await v1_post_task
                elif isinstance(err, TimeoutError) and not v1_post_task.cancelled():
                    v1_post_task.result()
                raise

            assert v1_run.run_id == v1_finished_sse.run_id
            assert v1_run.source_id == source_id
            assert v1_run.status == "ok"
            assert v1_run.records_extracted == 6
            assert v1_run.changes_detected == 0
            assert v1_run.health_state == "healthy"
            assert v1_run.is_stale is False

            v1_sse_events = sse.domain_events_for_run(v1_run.run_id)
            assert [evt.type for evt in v1_sse_events] == [
                "run.started",
                "fetch.completed",
                "extract.completed",
                "diff.computed",
                "run.finished",
            ]
            assert all(evt.source_id == source_id for evt in v1_sse_events)
            assert all(evt.run_id == v1_run.run_id for evt in v1_sse_events)

            v1_fetch_evt = v1_sse_events[1]
            assert isinstance(v1_fetch_evt, FetchCompletedEvent)
            assert v1_fetch_evt.payload.status == "ok"
            assert v1_fetch_evt.payload.document_count == 1
            assert v1_fetch_evt.payload.bundle_id is not None

            v1_extract_evt = v1_sse_events[2]
            assert isinstance(v1_extract_evt, ExtractCompletedEvent)
            assert v1_extract_evt.payload.status == "ok"
            assert v1_extract_evt.payload.record_count == 6
            assert v1_extract_evt.payload.fill_rate == 1.0

            v1_diff_evt = v1_sse_events[3]
            assert isinstance(v1_diff_evt, DiffComputedEvent)
            assert v1_diff_evt.payload.baseline is True
            assert v1_diff_evt.payload.new_count == 0
            assert v1_diff_evt.payload.changed_count == 0
            assert v1_diff_evt.payload.gone_count == 0
            assert v1_diff_evt.payload.bulk_summary is False
            assert v1_diff_evt.payload.quarantined is False

            assert v1_finished_sse.payload.status == "ok"
            assert v1_finished_sse.payload.records_extracted == 6
            assert v1_finished_sse.payload.changes_detected == 0
            assert v1_finished_sse.payload.health_state == "healthy"
            assert v1_finished_sse.payload.is_stale is False

            # REST state immediately visible upon v1 run.finished: 6 active records, 0 events.
            assert v1_detail.baseline_established is True
            assert v1_detail.active_record_count == 6
            assert v1_detail.health_state == "healthy"
            assert v1_detail.is_stale is False
            assert v1_detail.consecutive_suspect_runs == 0
            assert v1_detail.last_run_status == "ok"

            assert v1_records_page.total_count == 6
            assert v1_records_page.is_stale is False
            v1_by_key = {rec.record_key: rec for rec in v1_records_page.records}
            assert sorted(v1_by_key.keys()) == [f"SCH-2026-0{i}" for i in range(1, 7)]
            assert v1_by_key["SCH-2026-01"].data["views_text"] == "142 views"
            assert v1_by_key["SCH-2026-02"].data["stipend"] == 1500
            assert v1_by_key["SCH-2026-04"].data["deadline"] == "2026-11-15"
            sch06_first_seen = v1_by_key["SCH-2026-06"].first_seen
            sch06_last_seen = v1_by_key["SCH-2026-06"].last_seen

            assert v1_events_page.total_count == 0
            assert v1_events_page.events == []
            assert db_path.exists()
            assert any(snapshot_dir.rglob("*"))

            # --- Run 2: Switch fixture to v2, trigger run, refetch REST upon SSE run.finished ---
            await _set_fixture_mode(client, fixture, "v2")

            v2_post_task = asyncio.create_task(_trigger_run(client, faren, source_id))
            try:
                v2_finished_sse = await sse.wait_for_run_finished(
                    source_id=source_id,
                    exclude_run_ids={v1_run.run_id},
                )
                # Commit-before-publish check: refetch REST immediately on run.finished arrival.
                v2_detail = await _get_source_detail(client, faren, source_id)
                v2_all_page = await _get_records(client, faren, source_id, status="all")
                v2_active_page = await _get_records(client, faren, source_id, status="active")
                v2_gone_page = await _get_records(client, faren, source_id, status="gone")
                v2_events_page = await _get_change_events(client, faren, source_id)
                v2_run = await v2_post_task
            except BaseException as err:
                if not v2_post_task.done():
                    v2_post_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await v2_post_task
                elif isinstance(err, TimeoutError) and not v2_post_task.cancelled():
                    v2_post_task.result()
                raise

            assert v2_run.run_id == v2_finished_sse.run_id
            assert v2_run.run_id != v1_run.run_id
            assert v2_run.status == "ok"
            assert v2_run.records_extracted == 6
            assert v2_run.changes_detected == 3
            assert v2_run.health_state == "healthy"
            assert v2_run.is_stale is False

            v2_all_sse_events = sse.domain_events_for_run(v2_run.run_id)
            v2_sse_events = [evt for evt in v2_all_sse_events if evt.type != "analyst.completed"]
            assert [evt.type for evt in v2_sse_events] == [
                "run.started",
                "fetch.completed",
                "extract.completed",
                "diff.computed",
                "run.finished",
            ]
            # Async M3 analyst.completed (if already arrived) must trail run.finished with 0 LLM.
            for async_evt in v2_all_sse_events[len(v2_sse_events) :]:
                assert async_evt.type == "analyst.completed"
                assert async_evt.payload.status == "fallback_host"
                assert async_evt.payload.llm_calls == 0
                assert async_evt.payload.total_tokens == 0
            assert all(evt.source_id == source_id for evt in v2_sse_events)
            assert all(evt.run_id == v2_run.run_id for evt in v2_sse_events)

            v2_diff_evt = v2_sse_events[3]
            assert isinstance(v2_diff_evt, DiffComputedEvent)
            assert v2_diff_evt.payload.baseline is False
            assert v2_diff_evt.payload.new_count == 1
            assert v2_diff_evt.payload.changed_count == 2
            assert v2_diff_evt.payload.gone_count == 1
            assert v2_diff_evt.payload.bulk_summary is False
            assert v2_diff_evt.payload.quarantined is False

            assert v2_finished_sse.payload.status == "ok"
            assert v2_finished_sse.payload.records_extracted == 6
            assert v2_finished_sse.payload.changes_detected == 3
            assert v2_finished_sse.payload.health_state == "healthy"
            assert v2_finished_sse.payload.is_stale is False

            # Verify exact REST state refetched upon run.finished.
            assert v2_detail.health_state == "healthy"
            assert v2_detail.is_stale is False
            assert v2_detail.active_record_count == 6
            assert v2_detail.last_run_status == "ok"

            assert v2_all_page.total_count == 7
            assert v2_all_page.is_stale is False
            assert v2_active_page.total_count == 6
            assert v2_active_page.is_stale is False
            v2_active_by_key = {rec.record_key: rec for rec in v2_active_page.records}
            assert sorted(v2_active_by_key.keys()) == [
                "SCH-2026-01",
                "SCH-2026-02",
                "SCH-2026-03",
                "SCH-2026-04",
                "SCH-2026-05",
                "SCH-2026-07",
            ]
            for retained_key in (
                "SCH-2026-01",
                "SCH-2026-02",
                "SCH-2026-03",
                "SCH-2026-04",
                "SCH-2026-05",
            ):
                assert (
                    v2_active_by_key[retained_key].first_seen == v1_by_key[retained_key].first_seen
                )
            # Volatile views_text updated silently on SCH-2026-01.
            assert v2_active_by_key["SCH-2026-01"].data["views_text"] == "209 views"
            # Tracked changes applied on SCH-2026-02 and SCH-2026-04.
            assert v2_active_by_key["SCH-2026-02"].data["stipend"] == 1850
            assert v2_active_by_key["SCH-2026-04"].data["deadline"] == "2026-12-01"
            # New record SCH-2026-07 persisted with resolved URL.
            assert v2_active_by_key["SCH-2026-07"].data["title"] == "Quantum Networking Fellowship"
            assert v2_active_by_key["SCH-2026-07"].data["stipend"] == 2600
            assert v2_active_by_key["SCH-2026-07"].data["deadline"] == "2026-12-15"
            assert (
                v2_active_by_key["SCH-2026-07"].data["url"]
                == f"{fixture.base_url}/announcements/SCH-2026-07"
            )

            # Gone record SCH-2026-06 marked gone while preserving first_seen & last_seen.
            assert v2_gone_page.total_count == 1
            assert [rec.record_key for rec in v2_gone_page.records] == ["SCH-2026-06"]
            gone_rec = v2_gone_page.records[0]
            assert gone_rec.status == "gone"
            assert gone_rec.first_seen == sch06_first_seen
            assert gone_rec.last_seen == sch06_last_seen

            # Exact 3 change events: 1 new + 2 changed (0 gone alert, 0 volatile views_text event).
            assert v2_events_page.total_count == 3
            events_by_key = {evt.record_key: evt for evt in v2_events_page.events}
            assert set(events_by_key.keys()) == {"SCH-2026-07", "SCH-2026-02", "SCH-2026-04"}

            new_evt = events_by_key["SCH-2026-07"]
            assert new_evt.kind == "new"
            assert new_evt.run_id == v2_run.run_id
            assert new_evt.quarantined is False
            assert new_evt.changed_fields == []
            assert new_evt.before is None
            assert new_evt.after is not None
            assert new_evt.after["id"] == "SCH-2026-07"
            assert new_evt.after["stipend"] == 2600

            stipend_evt = events_by_key["SCH-2026-02"]
            assert stipend_evt.kind == "changed"
            assert stipend_evt.run_id == v2_run.run_id
            assert stipend_evt.quarantined is False
            assert stipend_evt.changed_fields == ["stipend"]
            assert stipend_evt.before is not None
            assert stipend_evt.after is not None
            assert stipend_evt.before["stipend"] == 1500
            assert stipend_evt.after["stipend"] == 1850

            deadline_evt = events_by_key["SCH-2026-04"]
            assert deadline_evt.kind == "changed"
            assert deadline_evt.run_id == v2_run.run_id
            assert deadline_evt.quarantined is False
            assert deadline_evt.changed_fields == ["deadline"]
            assert deadline_evt.before is not None
            assert deadline_evt.after is not None
            assert deadline_evt.before["deadline"] == "2026-11-15"
            assert deadline_evt.after["deadline"] == "2026-12-01"


@pytest.mark.fixture
async def test_l4_key_drift_quarantine_incident_and_recovery_to_healthy(tmp_path: Path) -> None:
    """Key drift quarantines diff with 1 incident, suppresses duplicates, and recovers on v1."""
    source_id = "src_l4_keydrift"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        await _seed_fixture_source(
            db_path,
            source_id=source_id,
            seed_url=f"{fixture.base_url}/announcements",
        )
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture.port)}))

        async with (
            start_faren_server(
                db_path=db_path,
                fetch_policy=policy,
                snapshot_dir=snapshot_dir,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=5.0) as client,
            _open_live_sse(faren.base_url) as sse,
        ):
            # Baseline v1.
            baseline = await _trigger_run(client, faren, source_id)
            assert baseline.status == "ok"
            assert baseline.records_extracted == 6
            assert baseline.health_state == "healthy"
            assert baseline.is_stale is False
            await sse.wait_for_run_finished(source_id=source_id, expected_run_id=baseline.run_id)

            # Switch to v3_keydrift (LEGACY-01..06 with identical non-key fields).
            await _set_fixture_mode(client, fixture, "v3_keydrift")

            drift_1 = await _trigger_run(client, faren, source_id)
            assert drift_1.status == "needs_attention"
            assert drift_1.records_extracted == 6
            assert drift_1.changes_detected == 0
            assert drift_1.health_state == "needs_attention"
            assert drift_1.is_stale is True
            await sse.wait_for_run_finished(source_id=source_id, expected_run_id=drift_1.run_id)

            drift_1_sse = sse.domain_events_for_run(drift_1.run_id)
            health_evts_1 = [e for e in drift_1_sse if isinstance(e, HealthChangedEvent)]
            assert len(health_evts_1) == 1
            assert health_evts_1[0].payload.previous_state == "healthy"
            assert health_evts_1[0].payload.new_state == "needs_attention"

            detail_1 = await _get_source_detail(client, faren, source_id)
            assert detail_1.health_state == "needs_attention"
            assert detail_1.is_stale is True
            assert detail_1.consecutive_suspect_runs == 1
            assert detail_1.active_record_count == 6
            assert detail_1.last_run_status == "needs_attention"

            # Diff MUST NOT be applied: prior 6 SCH-2026-* records remain active.
            recs_1 = await _get_records(client, faren, source_id, status="all")
            assert recs_1.is_stale is True
            assert recs_1.total_count == 6
            assert [rec.record_key for rec in recs_1.records] == [
                f"SCH-2026-0{i}" for i in range(1, 7)
            ]
            assert all(rec.status == "active" for rec in recs_1.records)

            # Exactly 1 quarantined incident event (zero alert storm).
            events_1 = await _get_change_events(client, faren, source_id)
            assert events_1.total_count == 1
            incident = events_1.events[0]
            assert incident.kind == "incident"
            assert incident.quarantined is True
            assert incident.record_key is None
            assert incident.run_id == drift_1.run_id
            assert incident.after is not None
            assert incident.after["reason"] == "key_drift"

            # Second v3_keydrift run must emit 0 duplicate incident events.
            drift_2 = await _trigger_run(client, faren, source_id)
            assert drift_2.status == "needs_attention"
            assert drift_2.changes_detected == 0
            assert drift_2.health_state == "needs_attention"
            assert drift_2.is_stale is True
            await sse.wait_for_run_finished(source_id=source_id, expected_run_id=drift_2.run_id)

            drift_2_sse = sse.domain_events_for_run(drift_2.run_id)
            assert [e for e in drift_2_sse if isinstance(e, HealthChangedEvent)] == []

            detail_2 = await _get_source_detail(client, faren, source_id)
            assert detail_2.health_state == "needs_attention"
            assert detail_2.is_stale is True
            assert detail_2.consecutive_suspect_runs == 2

            events_2 = await _get_change_events(client, faren, source_id)
            assert events_2.total_count == 1
            assert events_2.events[0].event_id == incident.event_id

            recs_2 = await _get_records(client, faren, source_id, status="active")
            assert [rec.record_key for rec in recs_2.records] == [
                f"SCH-2026-0{i}" for i in range(1, 7)
            ]

            # Switch back to v1 -> recovers cleanly to healthy.
            await _set_fixture_mode(client, fixture, "v1")
            recovery = await _trigger_run(client, faren, source_id)
            assert recovery.status == "ok"
            assert recovery.records_extracted == 6
            assert recovery.changes_detected == 0
            assert recovery.health_state == "healthy"
            assert recovery.is_stale is False
            await sse.wait_for_run_finished(source_id=source_id, expected_run_id=recovery.run_id)

            recovery_sse = sse.domain_events_for_run(recovery.run_id)
            health_evts_rec = [e for e in recovery_sse if isinstance(e, HealthChangedEvent)]
            assert len(health_evts_rec) == 1
            assert health_evts_rec[0].payload.previous_state == "needs_attention"
            assert health_evts_rec[0].payload.new_state == "healthy"
            assert health_evts_rec[0].payload.consecutive_suspect_runs == 0

            detail_rec = await _get_source_detail(client, faren, source_id)
            assert detail_rec.health_state == "healthy"
            assert detail_rec.is_stale is False
            assert detail_rec.consecutive_suspect_runs == 0
            assert detail_rec.active_record_count == 6
            assert detail_rec.last_run_status == "ok"

            recs_rec = await _get_records(client, faren, source_id, status="active")
            assert recs_rec.is_stale is False
            assert [rec.record_key for rec in recs_rec.records] == [
                f"SCH-2026-0{i}" for i in range(1, 7)
            ]
            # Historical incident preserved, no spurious recovery events added.
            events_rec = await _get_change_events(client, faren, source_id)
            assert events_rec.total_count == 1
            assert events_rec.events[0].event_id == incident.event_id


@pytest.mark.fixture
async def test_l4_bulk_rotation_single_summary_event(tmp_path: Path) -> None:
    """Genuine seasonal bulk_rotation applies diff cleanly with 1 bulk_summary event."""
    source_id = "src_l4_bulk_rotation"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        await _seed_fixture_source(
            db_path,
            source_id=source_id,
            seed_url=f"{fixture.base_url}/announcements",
        )
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture.port)}))

        async with (
            start_faren_server(
                db_path=db_path,
                fetch_policy=policy,
                snapshot_dir=snapshot_dir,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=5.0) as client,
        ):
            baseline = await _trigger_run(client, faren, source_id)
            assert baseline.status == "ok"
            assert baseline.records_extracted == 6
            assert baseline.changes_detected == 0

            await _set_fixture_mode(client, fixture, "bulk_rotation")
            rotation = await _trigger_run(client, faren, source_id)
            assert rotation.status == "ok"
            assert rotation.records_extracted == 6
            assert rotation.changes_detected == 1
            assert rotation.health_state == "healthy"
            assert rotation.is_stale is False

            detail = await _get_source_detail(client, faren, source_id)
            assert detail.health_state == "healthy"
            assert detail.is_stale is False
            assert detail.consecutive_suspect_runs == 0
            assert detail.active_record_count == 6
            assert detail.last_run_status == "ok"

            events = await _get_change_events(client, faren, source_id)
            assert events.total_count == 1
            summary_evt = events.events[0]
            assert summary_evt.kind == "bulk_summary"
            assert summary_evt.quarantined is False
            assert summary_evt.record_key is None
            assert summary_evt.run_id == rotation.run_id
            assert summary_evt.after is not None
            assert summary_evt.after["reason"] == "bulk_rotation"
            assert summary_evt.after["new_count"] == 6
            assert summary_evt.after["gone_count"] == 6

            active_page = await _get_records(client, faren, source_id, status="active")
            assert active_page.is_stale is False
            assert active_page.total_count == 6
            assert [rec.record_key for rec in active_page.records] == [
                f"AUTUMN-0{i}" for i in range(1, 7)
            ]

            gone_page = await _get_records(client, faren, source_id, status="gone")
            assert gone_page.total_count == 6
            assert [rec.record_key for rec in gone_page.records] == [
                f"SCH-2026-0{i}" for i in range(1, 7)
            ]


@pytest.mark.fixture
async def test_l4_v3_empty_and_v3_layout_three_suspect_escalation_and_recovery(
    tmp_path: Path,
) -> None:
    """Mixed v3_empty and v3_layout suspect runs escalate at N=3 with 1 incident and recover."""
    source_id = "src_l4_suspect_escalation"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        await _seed_fixture_source(
            db_path,
            source_id=source_id,
            seed_url=f"{fixture.base_url}/announcements",
        )
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture.port)}))

        async with (
            start_faren_server(
                db_path=db_path,
                fetch_policy=policy,
                snapshot_dir=snapshot_dir,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=5.0) as client,
        ):
            # Baseline v1: 6 active records, healthy.
            baseline = await _trigger_run(client, faren, source_id)
            assert baseline.status == "ok"
            assert baseline.records_extracted == 6
            assert baseline.health_state == "healthy"
            assert baseline.is_stale is False

            expected_keys = [f"SCH-2026-0{i}" for i in range(1, 7)]

            # Suspect run #1: v3_empty -> low_record_suspect (diff skipped, 0 incidents).
            await _set_fixture_mode(client, fixture, "v3_empty")
            run_1 = await _trigger_run(client, faren, source_id)
            assert run_1.status == "quarantined"
            assert run_1.records_extracted == 0
            assert run_1.changes_detected == 0
            assert run_1.health_state == "suspect"
            assert run_1.is_stale is True

            detail_1 = await _get_source_detail(client, faren, source_id)
            assert detail_1.health_state == "suspect"
            assert detail_1.is_stale is True
            assert detail_1.consecutive_suspect_runs == 1
            assert detail_1.active_record_count == 6
            assert detail_1.last_run_status == "quarantined"

            recs_1 = await _get_records(client, faren, source_id, status="active")
            assert recs_1.is_stale is True
            assert [r.record_key for r in recs_1.records] == expected_keys
            assert (await _get_change_events(client, faren, source_id)).total_count == 0

            # Suspect run #2: v3_layout -> extractor_error (consecutive_suspect_runs=2, 0 incidents)
            await _set_fixture_mode(client, fixture, "v3_layout")
            run_2 = await _trigger_run(client, faren, source_id)
            assert run_2.status == "extract_error"
            assert run_2.records_extracted == 0
            assert run_2.changes_detected == 0
            assert run_2.health_state == "suspect"
            assert run_2.is_stale is True

            detail_2 = await _get_source_detail(client, faren, source_id)
            assert detail_2.health_state == "suspect"
            assert detail_2.is_stale is True
            assert detail_2.consecutive_suspect_runs == 2
            assert detail_2.active_record_count == 6
            assert detail_2.last_run_status == "extract_error"
            assert detail_2.last_error_message is not None
            assert "announcements-list" in detail_2.last_error_message
            recs_2 = await _get_records(client, faren, source_id, status="active")
            assert recs_2.is_stale is True
            assert [r.record_key for r in recs_2.records] == expected_keys
            assert (await _get_change_events(client, faren, source_id)).total_count == 0

            # Suspect run #3: v3_empty -> escalates to needs_attention with exactly 1 incident.
            await _set_fixture_mode(client, fixture, "v3_empty")
            run_3 = await _trigger_run(client, faren, source_id)
            assert run_3.status == "needs_attention"
            assert run_3.records_extracted == 0
            assert run_3.changes_detected == 0
            assert run_3.health_state == "needs_attention"
            assert run_3.is_stale is True

            detail_3 = await _get_source_detail(client, faren, source_id)
            assert detail_3.health_state == "needs_attention"
            assert detail_3.is_stale is True
            assert detail_3.consecutive_suspect_runs == 3
            assert detail_3.active_record_count == 6
            assert detail_3.last_run_status == "needs_attention"

            events_3 = await _get_change_events(client, faren, source_id)
            assert events_3.total_count == 1
            escalation_evt = events_3.events[0]
            assert escalation_evt.kind == "incident"
            assert escalation_evt.quarantined is True
            assert escalation_evt.record_key is None
            assert escalation_evt.run_id == run_3.run_id
            assert escalation_evt.after is not None
            assert escalation_evt.after["reason"] == "consecutive_suspect_escalation"
            assert escalation_evt.after["consecutive_suspect_runs"] == 3

            recs_3 = await _get_records(client, faren, source_id, status="active")
            assert [r.record_key for r in recs_3.records] == expected_keys

            # Suspect run #4: v3_layout -> remains needs_attention, 0 duplicate incidents!
            await _set_fixture_mode(client, fixture, "v3_layout")
            run_4 = await _trigger_run(client, faren, source_id)
            assert run_4.status == "needs_attention"
            assert run_4.records_extracted == 0
            assert run_4.changes_detected == 0
            assert run_4.health_state == "needs_attention"
            assert run_4.is_stale is True

            detail_4 = await _get_source_detail(client, faren, source_id)
            assert detail_4.health_state == "needs_attention"
            assert detail_4.is_stale is True
            assert detail_4.consecutive_suspect_runs == 4
            assert detail_4.last_run_status == "needs_attention"

            events_4 = await _get_change_events(client, faren, source_id)
            assert events_4.total_count == 1
            assert events_4.events[0].event_id == escalation_evt.event_id

            recs_4 = await _get_records(client, faren, source_id, status="active")
            assert [r.record_key for r in recs_4.records] == expected_keys

            # Run #5: Switch back to v1 -> recovers cleanly to healthy with consecutive_suspect=0.
            await _set_fixture_mode(client, fixture, "v1")
            run_5 = await _trigger_run(client, faren, source_id)
            assert run_5.status == "ok"
            assert run_5.records_extracted == 6
            assert run_5.changes_detected == 0
            assert run_5.health_state == "healthy"
            assert run_5.is_stale is False

            detail_5 = await _get_source_detail(client, faren, source_id)
            assert detail_5.health_state == "healthy"
            assert detail_5.is_stale is False
            assert detail_5.consecutive_suspect_runs == 0
            assert detail_5.active_record_count == 6
            assert detail_5.last_run_status == "ok"
            assert detail_5.last_error_message is None

            recs_5 = await _get_records(client, faren, source_id, status="active")
            assert recs_5.is_stale is False
            assert [r.record_key for r in recs_5.records] == expected_keys

            events_5 = await _get_change_events(client, faren, source_id)
            assert events_5.total_count == 1
            assert events_5.events[0].event_id == escalation_evt.event_id


@pytest.mark.fixture
async def test_l4_fetch_errors_403_429_timeout_never_trigger_drift(tmp_path: Path) -> None:
    """HTTP 403, HTTP 429, and read/total timeout never cause health drift or alter records."""
    source_id = "src_l4_fetch_errors"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"

    async with start_fixture_server(
        initial_mode="v1",
        host="127.0.0.1",
        port=0,
        timeout_delay_s=0.4,
    ) as fixture:
        await _seed_fixture_source(
            db_path,
            source_id=source_id,
            seed_url=f"{fixture.base_url}/announcements",
        )
        policy = FetchPolicy(
            dev_loopback_allow=frozenset({("127.0.0.1", fixture.port)}),
            read_timeout_s=0.15,
            total_doc_timeout_s=0.2,
        )

        async with (
            start_faren_server(
                db_path=db_path,
                fetch_policy=policy,
                snapshot_dir=snapshot_dir,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=5.0) as client,
        ):
            baseline = await _trigger_run(client, faren, source_id)
            assert baseline.status == "ok"
            assert baseline.records_extracted == 6
            assert baseline.health_state == "healthy"
            assert baseline.is_stale is False

            baseline_detail = await _get_source_detail(client, faren, source_id)
            baseline_records = await _get_records(client, faren, source_id, status="all")
            assert baseline_records.total_count == 6

            error_cases: tuple[tuple[FixtureMode, tuple[str, ...]], ...] = (
                ("fetch_error_403", ("http_status", "403")),
                ("fetch_error_429", ("http_status", "429")),
                ("fetch_error_timeout", ("timeout",)),
            )
            for mode, expected_tokens in error_cases:
                await _set_fixture_mode(client, fixture, mode)
                err_run = await _trigger_run(client, faren, source_id)
                assert err_run.status == "fetch_error"
                assert err_run.records_extracted == 0
                assert err_run.changes_detected == 0
                assert err_run.health_state == "healthy"
                assert err_run.is_stale is False

                detail = await _get_source_detail(client, faren, source_id)
                assert detail.health_state == "healthy"
                assert detail.is_stale is False
                assert detail.consecutive_suspect_runs == 0
                assert detail.active_record_count == 6
                assert detail.last_run_status == "fetch_error"
                assert detail.last_healthy_at == baseline_detail.last_healthy_at
                assert detail.last_error_message is not None
                for token in expected_tokens:
                    assert token in detail.last_error_message

                records_after = await _get_records(client, faren, source_id, status="all")
                assert records_after.is_stale is False
                assert records_after.total_count == 6
                assert records_after.records == baseline_records.records

                events_after = await _get_change_events(client, faren, source_id)
                assert events_after.total_count == 0
                assert events_after.events == []


@pytest.mark.fixture
async def test_l4_ssrf_fixture_redirect_and_missing_allowlist_blocked(tmp_path: Path) -> None:
    """SSRF blocks 302->169.254.169.254 redirect, empty allowlist, and wrong-port allowlist."""
    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        seed_url = f"{fixture.base_url}/announcements"
        async with httpx.AsyncClient(trust_env=False, timeout=5.0) as client:
            # (a) Fixture allowlisted, then redirected to AWS IMDS 169.254.169.254 -> blocked.
            source_a = "src_l4_ssrf_redirect"
            db_a = tmp_path / "case_a.db"
            await _seed_fixture_source(db_a, source_id=source_a, seed_url=seed_url)
            allow_policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture.port)}))

            async with start_faren_server(
                db_path=db_a,
                fetch_policy=allow_policy,
                snapshot_dir=tmp_path / "snapshots_a",
            ) as faren_a:
                ok_run = await _trigger_run(client, faren_a, source_a)
                assert ok_run.status == "ok"
                assert ok_run.records_extracted == 6

                await _set_fixture_mode(client, fixture, "redirect_ssrf")
                redirect_run = await _trigger_run(client, faren_a, source_a)
                assert redirect_run.status == "fetch_error"
                assert redirect_run.records_extracted == 0
                assert redirect_run.changes_detected == 0
                assert redirect_run.health_state == "healthy"
                assert redirect_run.is_stale is False

                detail_a = await _get_source_detail(client, faren_a, source_a)
                assert detail_a.last_run_status == "fetch_error"
                assert detail_a.last_error_message is not None
                assert "ssrf_blocked" in detail_a.last_error_message
                assert "169.254.169.254" in detail_a.last_error_message
                assert detail_a.active_record_count == 6

            # Restore fixture to healthy HTML mode for cases (b) and (c).
            await _set_fixture_mode(client, fixture, "v1")

            # (b) Default empty FetchPolicy() blocks loopback fetch to 127.0.0.1:{fixture.port}.
            source_b = "src_l4_ssrf_empty_allowlist"
            db_b = tmp_path / "case_b.db"
            await _seed_fixture_source(db_b, source_id=source_b, seed_url=seed_url)

            async with start_faren_server(
                db_path=db_b,
                fetch_policy=FetchPolicy(),
                snapshot_dir=tmp_path / "snapshots_b",
            ) as faren_b:
                health_b = await _get_health(client, faren_b)
                assert health_b.dev_loopback_allow == []

                blocked_b = await _trigger_run(client, faren_b, source_b)
                assert blocked_b.status == "fetch_error"
                assert blocked_b.records_extracted == 0
                assert blocked_b.health_state == "healthy"
                assert blocked_b.is_stale is False

                detail_b = await _get_source_detail(client, faren_b, source_b)
                assert detail_b.last_run_status == "fetch_error"
                assert detail_b.last_error_message is not None
                assert "ssrf_blocked" in detail_b.last_error_message
                assert "loopback" in detail_b.last_error_message
                assert detail_b.active_record_count == 0
                assert detail_b.baseline_established is False

            # (c) Wrong-port allowlist {("127.0.0.1", wrong_port)} (avoiding self-port) is blocked.
            source_c = "src_l4_ssrf_wrong_port"
            db_c = tmp_path / "case_c.db"
            await _seed_fixture_source(db_c, source_id=source_c, seed_url=seed_url)
            chosen_wrong_port: list[int] = []

            def _wrong_port_policy(faren_port: int) -> FetchPolicy:
                candidate = next(
                    port
                    for port in (
                        fixture.port + 1,
                        fixture.port - 1,
                        fixture.port + 2,
                        fixture.port - 2,
                    )
                    if 1 <= port <= 65535 and port not in (fixture.port, faren_port)
                )
                chosen_wrong_port.append(candidate)
                return FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", candidate)}))

            async with start_faren_server(
                db_path=db_c,
                fetch_policy=_wrong_port_policy,
                snapshot_dir=tmp_path / "snapshots_c",
            ) as faren_c:
                assert len(chosen_wrong_port) == 1
                wrong_port = chosen_wrong_port[0]
                assert wrong_port != fixture.port
                assert wrong_port != faren_c.port

                health_c = await _get_health(client, faren_c)
                assert health_c.dev_loopback_allow == [f"127.0.0.1:{wrong_port}"]

                blocked_c = await _trigger_run(client, faren_c, source_c)
                assert blocked_c.status == "fetch_error"
                assert blocked_c.records_extracted == 0
                assert blocked_c.health_state == "healthy"
                assert blocked_c.is_stale is False

                detail_c = await _get_source_detail(client, faren_c, source_c)
                assert detail_c.last_run_status == "fetch_error"
                assert detail_c.last_error_message is not None
                assert "ssrf_blocked" in detail_c.last_error_message
                assert "loopback" in detail_c.last_error_message
                assert detail_c.active_record_count == 0
                assert detail_c.baseline_established is False


@pytest.mark.fixture
async def test_l4_v1_to_v3_keydrift_manual_rebaseline_recovers_with_zero_llm(
    tmp_path: Path,
) -> None:
    """L4 fixture test: v1 -> v3_keydrift (needs_attention) -> POST /rebaseline -> healthy (0 LLM)."""  # noqa: E501
    source_id = "src_l4_rebaseline"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        await _seed_fixture_source(
            db_path,
            source_id=source_id,
            seed_url=f"{fixture.base_url}/announcements",
        )
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture.port)}))

        async with (
            start_faren_server(
                db_path=db_path,
                fetch_policy=policy,
                snapshot_dir=snapshot_dir,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=5.0) as client,
            _open_live_sse(faren.base_url) as sse,
        ):
            # 1. Baseline v1 (6 active records SCH-2026-01..06, 0 LLM calls via ForbiddenLLM).
            baseline = await _trigger_run(client, faren, source_id)
            assert baseline.status == "ok"
            assert baseline.records_extracted == 6
            assert baseline.health_state == "healthy"
            await sse.wait_for_run_finished(source_id=source_id, expected_run_id=baseline.run_id)

            # 2. Switch fixture to v3_keydrift -> needs_attention (diff quarantined, 0 LLM calls).
            await _set_fixture_mode(client, fixture, "v3_keydrift")
            drift = await _trigger_run(client, faren, source_id)
            assert drift.status == "needs_attention"
            assert drift.health_state == "needs_attention"
            assert drift.is_stale is True
            await sse.wait_for_run_finished(source_id=source_id, expected_run_id=drift.run_id)

            # 3. Invoke manual rebaseline over real TCP under ForbiddenLLM (0 LLM calls).
            rebaseline_resp = await client.post(
                f"{faren.base_url}/api/sources/{source_id}/rebaseline",
                headers=faren.write_headers,
                json={"confirm": True},
            )
            assert rebaseline_resp.status_code == 200, rebaseline_resp.text
            rebased = SourceRebaselineResponse.model_validate(rebaseline_resp.json())
            assert rebased.archived_count == 6
            assert rebased.new_baseline_count == 6
            assert rebased.source.health_state == "healthy"
            assert rebased.source.is_stale is False
            assert rebased.source.consecutive_suspect_runs == 0
            assert rebased.source.active_record_count == 6
            assert rebased.source.last_run_status == "ok"
            assert rebased.source.last_error_message is None

            # Verify live SSE received health.changed + run.finished for the rebaseline run.
            rebased_finished_sse = await sse.wait_for_run_finished(
                source_id=source_id,
                expected_run_id=rebased.run_id,
            )
            assert rebased_finished_sse.payload.status == "ok"
            assert rebased_finished_sse.payload.records_extracted == 6
            assert rebased_finished_sse.payload.changes_detected == 0
            assert rebased_finished_sse.payload.health_state == "healthy"
            assert rebased_finished_sse.payload.is_stale is False

            rebased_sse = sse.domain_events_for_run(rebased.run_id)
            assert [evt.type for evt in rebased_sse] == ["health.changed", "run.finished"]
            health_evt = rebased_sse[0]
            assert isinstance(health_evt, HealthChangedEvent)
            assert health_evt.payload.previous_state == "needs_attention"
            assert health_evt.payload.new_state == "healthy"
            assert health_evt.payload.reason == "manual_rebaseline"
            assert health_evt.payload.consecutive_suspect_runs == 0

            # Active records are now LEGACY-01..06; prior SCH-2026-01..06 archived as gone.
            active_page = await _get_records(client, faren, source_id, status="active")
            assert active_page.is_stale is False
            assert active_page.total_count == 6
            assert [rec.record_key for rec in active_page.records] == [
                f"LEGACY-0{i}" for i in range(1, 7)
            ]

            gone_page = await _get_records(client, faren, source_id, status="gone")
            assert gone_page.total_count == 6
            assert [rec.record_key for rec in gone_page.records] == [
                f"SCH-2026-0{i}" for i in range(1, 7)
            ]

            # Audit ChangeEvent(kind="incident", quarantined=False, reason="manual_rebaseline").
            events_page = await _get_change_events(client, faren, source_id)
            assert events_page.total_count == 2
            rebased_evt = next(evt for evt in events_page.events if evt.run_id == rebased.run_id)
            assert rebased_evt.kind == "incident"
            assert rebased_evt.quarantined is False
            assert rebased_evt.record_key is None
            assert rebased_evt.after == {
                "reason": "manual_rebaseline",
                "archived_count": 6,
                "new_baseline_count": 6,
            }

            # Zero briefs by manual rebaseline; the only alert announced the key drift.
            briefs_resp = await client.get(f"{faren.base_url}/api/briefs")
            assert briefs_resp.status_code == 200
            assert briefs_resp.json()["items"] == []
            alerts_resp = await client.get(f"{faren.base_url}/api/alerts")
            assert alerts_resp.status_code == 200
            drift_alerts = alerts_resp.json()["items"]
            assert [a["brief_id"] for a in drift_alerts] == [None]
            assert "ilgilenmeniz gerekiyor" in drift_alerts[0]["title"]

            # Follow-up normal run on v3_keydrift stays healthy with 0 changes & 0 LLM calls.
            followup = await _trigger_run(client, faren, source_id)
            assert followup.status == "ok"
            assert followup.records_extracted == 6
            assert followup.changes_detected == 0
            assert followup.health_state == "healthy"
            assert followup.is_stale is False
