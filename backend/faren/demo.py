"""Local M1 demo launcher (`uv run faren demo`) and idempotent fixture source seeder."""

from __future__ import annotations

import asyncio
import logging
import math
import signal
import socket
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import TextIO

import uvicorn

from faren.__main__ import (
    DEFAULT_FIXTURE_PORT,
    DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S,
    DEFAULT_HEARTBEAT_INTERVAL_S,
    DEFAULT_HOST,
    DEFAULT_PORT,
    _FarenUvicornServer,
    validate_bind_host,
)
from faren.api.app import create_app
from faren.fetch.ssrf import FetchPolicy
from faren.sources.builtin_extractors import build_fixture_announcements_spec
from faren.sources.models import MAX_SUMMARY_LENGTH, SourceSpec
from faren.storage.db import Database, resolve_default_db_path
from faren.storage.instance_lock import INSTANCE_LOCK_FILENAME, DataDirInstanceLock
from faren.storage.repositories import SourceRepository, SourceRow, SourceSpecRepository
from faren.testing.fixture_app import create_fixture_app

logger = logging.getLogger(__name__)

DEMO_SOURCE_ID: str = "src_scholarships_demo"
DEMO_SOURCE_NAME: str = "University Scholarships — Demo"

_DEMO_SHUTDOWN_WAIT_TIMEOUT_S: float = 5.0
_DEMO_FIXTURE_MODES: tuple[tuple[str, str], ...] = (
    ("v1", "baseline / recovery (6 stable scholarship announcements)"),
    ("v2", "normal diff (new, changed stipend/deadline, gone, untracked views_text)"),
    ("v3_keydrift", "re-keyed records (quarantined -> immediate needs_attention incident)"),
    ("bulk_rotation", "legitimate cohort rotation (bulk_summary change event, stays healthy)"),
    ("v3_empty", "zero records (quarantined -> suspect; 3 consecutive -> needs_attention)"),
    ("v3_layout", "broken DOM layout (extract_error -> suspect; 3 consecutive -> needs_attention)"),
    (
        "fetch_error_403",
        "HTTP 403 error (fetch_error; preserves health_state, never triggers drift)",
    ),
)


def _handled_exit_signals() -> tuple[signal.Signals, ...]:
    signals: list[signal.Signals] = [signal.SIGINT, signal.SIGTERM]
    sigbreak = getattr(signal, "SIGBREAK", None)
    if isinstance(sigbreak, signal.Signals):
        signals.append(sigbreak)
    return tuple(signals)


def _validate_port(port: int, *, label: str) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"Invalid {label} {port!r}; expected integer in 1..65535")
    return port


def _validate_heartbeat_interval(value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0.0
    ):
        raise ValueError(f"heartbeat_interval_s must be a positive finite number, got {value!r}")
    return float(value)


def normalize_demo_fixture_ip(host: str) -> str:
    """Normalize a validated loopback host to a literal IP accepted by ``FetchPolicy``."""
    normalized = validate_bind_host(host)
    if normalized == "::1":
        return "::1"
    return "127.0.0.1"


def format_loopback_base_url(host: str, port: int) -> str:
    """Format an ``http://`` loopback base URL, bracketing IPv6 literals."""
    normalized = validate_bind_host(host)
    valid_port = _validate_port(port, label="port")
    if normalized == "::1":
        return f"http://[::1]:{valid_port}"
    return f"http://{normalized}:{valid_port}"


def build_demo_fetch_policy(*, host: str, port: int, fixture_port: int) -> FetchPolicy:
    """Build the narrow SSRF ``FetchPolicy`` allowing only the local demo fixture origin."""
    valid_port = _validate_port(port, label="port")
    valid_fixture_port = _validate_port(fixture_port, label="fixture_port")
    if valid_port == valid_fixture_port:
        raise ValueError(
            f"Demo port ({valid_port}) and fixture_port ({valid_fixture_port}) must be distinct."
        )
    fixture_ip = normalize_demo_fixture_ip(host)
    return FetchPolicy(dev_loopback_allow=frozenset({(fixture_ip, valid_fixture_port)}))


async def seed_demo_source(db: Database, *, fixture_base_url: str) -> str:
    """Idempotently seed ``src_scholarships_demo`` and keep its fixture seed URL in sync.

    Inserts the demo source (``graduation_state='scripted'``, ``health_state='healthy'``)
    and active ``SourceSpec`` v1 inside a single ``await db.run(...)`` transaction if
    absent. When already present with the same fixture seed URL, leaves existing persisted
    state untouched. When invoked with a different ``--fixture-port`` / base URL, appends a
    new immutable ``SourceSpec`` version (``vN+1``, ``author='manual'``) and advances
    ``active_spec_version`` while preserving prior spec versions and all runtime state.
    """
    seed_url = f"{fixture_base_url.rstrip('/')}/announcements"
    spec = build_fixture_announcements_spec(seed_url)

    def _seed_tx(conn: sqlite3.Connection) -> tuple[str, str | None, int]:
        existing = SourceRepository.get(conn, DEMO_SOURCE_ID)
        if existing is not None:
            active_spec = SourceSpecRepository.get_active(conn, DEMO_SOURCE_ID)
            existing_seed_url = (
                active_spec.fetch_plan.seed_urls[0] if active_spec is not None else None
            )
            if active_spec is not None and existing_seed_url == seed_url:
                return "unchanged", existing_seed_url, active_spec.version

            now = datetime.now(UTC)
            existing_specs = SourceSpecRepository.list_for_source(conn, DEMO_SOURCE_ID)
            next_version = (
                max(
                    (row.version for row in existing_specs),
                    default=existing.active_spec_version or 0,
                )
                + 1
            )
            base_spec = active_spec if active_spec is not None else spec
            summary_text = f"Updated demo fixture seed URL to {seed_url}"[:MAX_SUMMARY_LENGTH]
            next_spec = SourceSpec.model_validate(
                base_spec.model_copy(
                    update={
                        "version": next_version,
                        "fetch_plan": base_spec.fetch_plan.model_copy(
                            update={"seed_urls": [seed_url]}
                        ),
                        "author": "manual",
                        "summary": summary_text,
                    }
                ).model_dump()
            )
            SourceSpecRepository.insert(conn, DEMO_SOURCE_ID, next_spec, created_at=now)
            updated_source = existing.model_copy(
                update={
                    "seed_url": seed_url,
                    "active_spec_version": next_version,
                    "updated_at": max(now, existing.created_at, existing.updated_at),
                }
            )
            SourceRepository.update(conn, updated_source)
            return "updated", existing_seed_url, next_version

        now = datetime.now(UTC)
        source = SourceRow(
            source_id=DEMO_SOURCE_ID,
            name=DEMO_SOURCE_NAME,
            seed_url=seed_url,
            active_spec_version=1,
            graduation_state="scripted",
            health_state="healthy",
            baseline_established=False,
            consecutive_suspect_runs=0,
            schema_locked=True,
            created_at=now,
            updated_at=now,
        )
        SourceRepository.insert(conn, source)
        SourceSpecRepository.insert(conn, DEMO_SOURCE_ID, spec, created_at=now)
        return "created", seed_url, 1

    action, previous_seed_url, active_version = await db.run(_seed_tx)
    if action == "updated":
        logger.warning(
            "Demo source %s fixture seed URL changed (%s -> %s); appended immutable "
            "SourceSpec v%d and updated active_spec_version.",
            DEMO_SOURCE_ID,
            previous_seed_url,
            seed_url,
            active_version,
        )
    return DEMO_SOURCE_ID


def _format_image_pin_hints(db_path: Path) -> str:
    """Warn when the data directory has no sandbox/browser Image ID pin (fail-closed tiers)."""
    from faren.browser.config import BROWSER_IMAGE_ID_FILENAME
    from faren.sandbox.image_builder import SANDBOX_IMAGE_ID_FILENAME

    if str(db_path) == ":memory:":
        return ""
    data_dir = db_path.expanduser().parent
    db_flag = f" --db-path {db_path}" if db_path != resolve_default_db_path() else ""
    hints = []
    if not (data_dir / SANDBOX_IMAGE_ID_FILENAME).is_file():
        hints.append(
            "  Sandbox image is not pinned for this data directory; extractor runs fall back\n"
            "  to the unpinned tag. Pin it with:\n"
            f"    uv run faren{db_flag} sandbox build\n"
        )
    if not (data_dir / BROWSER_IMAGE_ID_FILENAME).is_file():
        hints.append(
            "  Browser tier (dynamic pages) is off: no faren-browser pin for this data\n"
            "  directory. Enable it with:\n"
            f"    uv run faren{db_flag} browser build\n"
        )
    if not hints:
        return ""
    return "Image pins:\n" + "".join(hints) + "\n"


def format_demo_instructions(
    *,
    api_base_url: str,
    fixture_base_url: str,
    db_path: Path,
    source_id: str = DEMO_SOURCE_ID,
) -> str:
    """Format crisp startup instructions and exact ``curl`` commands for ``faren demo``."""
    mode_lines = [
        f"  # {mode}: {description}\n"
        f"  curl -sS -X POST '{fixture_base_url}/_fixture/mode' "
        f"-H 'Content-Type: application/json' "
        f'-d \'{{"mode":"{mode}"}}\''
        for mode, description in _DEMO_FIXTURE_MODES
    ]
    modes_block = "\n\n".join(mode_lines)
    return (
        "\n"
        "FarenAI Demo is running\n"
        "=====================\n"
        f"  FarenAI API:    {api_base_url} (health: {api_base_url}/api/health)\n"
        f"  SSE stream:   {api_base_url}/api/events\n"
        f"  Fixture app:  {fixture_base_url}/announcements\n"
        f"  Fixture mode: {fixture_base_url}/_fixture/mode\n"
        f"  Demo source:  {source_id} ({DEMO_SOURCE_NAME})\n"
        f"  SQLite DB:    {db_path}\n"
        "  Web UI:       cd frontend && npm run dev  (http://127.0.0.1:5173)\n"
        "\n"
        "Trigger a run:\n"
        f"  curl -sS -X POST '{api_base_url}/api/sources/{source_id}/run' \\\n"
        f"    -H 'Origin: {api_base_url}' \\\n"
        "    -H 'Content-Type: application/json' \\\n"
        "    -d '{}'\n"
        "\n"
        "Toggle fixture modes:\n"
        f"{modes_block}\n"
        "\n"
        "Note (key-drift recovery): After testing v3_keydrift, either switch the fixture back\n"
        "to v1 and trigger a run, or accept the new record keys with a manual rebaseline\n"
        "(the source's Rebaseline action in the web UI, or POST /api/sources/<id>/rebaseline).\n"
        "\n"
        f"{_format_image_pin_hints(db_path)}"
        "Press Ctrl-C (SIGINT) or send SIGTERM to shut down both servers cleanly.\n"
    )


class _SharedSignalFarenServer(_FarenUvicornServer):
    """FarenAI uvicorn server whose signal handling is coordinated with the fixture server."""

    def __init__(self, config: uvicorn.Config, *, started_event: asyncio.Event) -> None:
        super().__init__(config)
        self._started_event = started_event

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield

    def install_signal_handlers(self) -> None:
        return None

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self.started:
            self._started_event.set()

    def request_shutdown(self) -> None:
        """Request graceful exit and close any open SSE streams."""
        self.should_exit = True
        self._close_event_streams()


class _SharedSignalFixtureServer(uvicorn.Server):
    """Standalone fixture uvicorn server coordinated with FarenAI's shutdown signals."""

    def __init__(self, config: uvicorn.Config, *, started_event: asyncio.Event) -> None:
        super().__init__(config)
        self._started_event = started_event

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield

    def install_signal_handlers(self) -> None:
        return None

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self.started:
            self._started_event.set()


@contextmanager
def _capture_shared_signals(
    handler: Callable[[int, FrameType | None], None],
    *,
    enabled: bool,
) -> Iterator[None]:
    """Install one process-wide exit signal handler shared by both demo uvicorn servers."""
    if not enabled or threading.current_thread() is not threading.main_thread():
        yield
        return

    original_handlers = {sig: signal.signal(sig, handler) for sig in _handled_exit_signals()}
    try:
        yield
    finally:
        for sig, previous in original_handlers.items():
            signal.signal(sig, previous)


def _acquire_demo_seed_lock(resolved_db_path: Path) -> DataDirInstanceLock | None:
    if str(resolved_db_path) == ":memory:":
        return None
    lock = DataDirInstanceLock(
        resolved_db_path.expanduser().resolve().parent / INSTANCE_LOCK_FILENAME
    )
    lock.acquire()
    return lock


async def serve_demo(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    fixture_port: int = DEFAULT_FIXTURE_PORT,
    db_path: Path | None = None,
    heartbeat_interval_s: float = DEFAULT_HEARTBEAT_INTERVAL_S,
    output: TextIO | None = None,
    install_signals: bool = True,
    api_sockets: list[socket.socket] | None = None,
    fixture_sockets: list[socket.socket] | None = None,
    on_ready: Callable[[_FarenUvicornServer, uvicorn.Server], None] | None = None,
) -> None:
    """Seed the demo database and run FarenAI API + scholarship fixture servers concurrently."""
    normalized_host = validate_bind_host(host)
    valid_port = _validate_port(port, label="port")
    valid_fixture_port = _validate_port(fixture_port, label="fixture_port")
    valid_heartbeat = _validate_heartbeat_interval(heartbeat_interval_s)
    fetch_policy = build_demo_fetch_policy(
        host=normalized_host,
        port=valid_port,
        fixture_port=valid_fixture_port,
    )

    fixture_ip = normalize_demo_fixture_ip(normalized_host)
    api_base_url = format_loopback_base_url(normalized_host, valid_port)
    fixture_base_url = format_loopback_base_url(fixture_ip, valid_fixture_port)
    resolved_db_path = db_path if db_path is not None else resolve_default_db_path()

    # Initialize, seed idempotently, and close the seeding DB handle before FastAPI lifespan
    # opens its own single-writer connection (avoiding dual-writer contention). Acquire the
    # data-dir instance lock before seeding so a second `faren demo` fails fast without mutating
    # a live instance's DB.
    seed_lock = _acquire_demo_seed_lock(resolved_db_path)
    try:
        seed_db = Database(resolved_db_path)
        await seed_db.initialize()
        try:
            source_id = await seed_demo_source(seed_db, fixture_base_url=fixture_base_url)
        finally:
            await seed_db.close()
    finally:
        if seed_lock is not None:
            seed_lock.release()

    api_app = create_app(
        db_path=resolved_db_path,
        heartbeat_interval_s=valid_heartbeat,
        bind_port=valid_port,
        fetch_policy=fetch_policy,
        enable_scheduler=True,
    )
    fixture_app = create_fixture_app(initial_mode="v1")
    fixture_shutdown_event = asyncio.Event()
    fixture_app.state.shutdown_event = fixture_shutdown_event

    api_started = asyncio.Event()
    fixture_started = asyncio.Event()

    api_config = uvicorn.Config(
        api_app,
        host=normalized_host,
        port=valid_port,
        timeout_graceful_shutdown=DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S,
    )
    fixture_config = uvicorn.Config(
        fixture_app,
        host=fixture_ip,
        port=valid_fixture_port,
        timeout_graceful_shutdown=DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S,
    )
    api_server = _SharedSignalFarenServer(api_config, started_event=api_started)
    fixture_server = _SharedSignalFixtureServer(fixture_config, started_event=fixture_started)

    loop = asyncio.get_running_loop()

    def _wake_fixture_shutdown() -> None:
        if not loop.is_closed():
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(fixture_shutdown_event.set)

    def _stop_api() -> None:
        api_server.request_shutdown()

    def _stop_fixture() -> None:
        _wake_fixture_shutdown()
        fixture_server.should_exit = True

    def _handle_shared_exit(sig: int, frame: FrameType | None) -> None:
        _wake_fixture_shutdown()
        api_server.handle_exit(sig, frame)
        fixture_server.handle_exit(sig, frame)

    async def _serve_with_peer_stop(
        server: uvicorn.Server,
        *,
        stop_peer: Callable[[], None],
        sockets: list[socket.socket] | None,
    ) -> None:
        try:
            await server.serve(sockets=sockets)
        finally:
            stop_peer()

    async def _announce_when_ready() -> None:
        await asyncio.gather(api_started.wait(), fixture_started.wait())
        banner = format_demo_instructions(
            api_base_url=api_base_url,
            fixture_base_url=fixture_base_url,
            db_path=resolved_db_path,
            source_id=source_id,
        )
        target_stream = sys.stdout if output is None else output
        print(banner, file=target_stream, flush=True)
        if on_ready is not None:
            on_ready(api_server, fixture_server)

    with _capture_shared_signals(_handle_shared_exit, enabled=install_signals):
        api_task = asyncio.create_task(
            _serve_with_peer_stop(api_server, stop_peer=_stop_fixture, sockets=api_sockets)
        )
        fixture_task = asyncio.create_task(
            _serve_with_peer_stop(
                fixture_server,
                stop_peer=_stop_api,
                sockets=fixture_sockets,
            )
        )
        ready_task = asyncio.create_task(_announce_when_ready())
        try:
            await asyncio.gather(api_task, fixture_task)
        finally:
            if not ready_task.done():
                ready_task.cancel()
                with suppress(asyncio.CancelledError):
                    await ready_task
            else:
                with suppress(Exception):
                    ready_task.result()

            for task, stop_fn, srv in (
                (api_task, _stop_api, api_server),
                (fixture_task, _stop_fixture, fixture_server),
            ):
                if not task.done():
                    stop_fn()
                    try:
                        await asyncio.wait_for(task, timeout=_DEMO_SHUTDOWN_WAIT_TIMEOUT_S)
                    except TimeoutError:
                        srv.force_exit = True
                        task.cancel()
                        with suppress(BaseException):
                            await task
                    except BaseException:
                        pass


def run_demo(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    fixture_port: int = DEFAULT_FIXTURE_PORT,
    db_path: Path | None = None,
    heartbeat_interval_s: float = DEFAULT_HEARTBEAT_INTERVAL_S,
) -> None:
    """Synchronously launch the seeded M1 demo (FarenAI API + scholarship fixture server)."""
    asyncio.run(
        serve_demo(
            host=host,
            port=port,
            fixture_port=fixture_port,
            db_path=db_path,
            heartbeat_interval_s=heartbeat_interval_s,
        )
    )


__all__ = [
    "DEFAULT_FIXTURE_PORT",
    "DEMO_SOURCE_ID",
    "DEMO_SOURCE_NAME",
    "build_demo_fetch_policy",
    "format_demo_instructions",
    "format_loopback_base_url",
    "normalize_demo_fixture_ip",
    "run_demo",
    "seed_demo_source",
    "serve_demo",
]
