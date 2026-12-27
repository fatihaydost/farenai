"""L4 M4a-2 self-healing suites: Health Canary + patch-based Repairer + manual repair/rebaseline.

Every test runs FarenAI's real stack over real loopback TCP sockets: the breakable scholarship
fixture server (``start_fixture_server``), real ``Tier1HttpFetcher`` behind a narrow
``FetchPolicy(dev_loopback_allow=...)``, real SQLite WAL, real on-disk ``SnapshotStore``, real
FastAPI + ``LocalhostGuardMiddleware`` (dynamic ``Origin``), the real ``SourceRunOrchestrator``,
real ``HealthCanary`` and real ``RepairerService`` wired by ``create_app``, and a live
``GET /api/events`` SSE stream. LLM access is either ``ForbiddenLLM`` (raises on any use) or a
deterministic ``LLMRouter`` over ``FakeLLM`` (zero external network).

1. ``@pytest.mark.fixture`` (CI ``Backend``): code extractors run through ``LocalTestRunner``
   bound to pre-authored host callables that mirror each extractor source string exactly
   (zero host dynamic code evaluation).
   - ``v1 -> v3_redesign``: Health Canary ``confirmed_drift`` -> Repairer Attempt 1
     ``patch_extractor_blocks`` -> Replay Shadow Run passes -> ``v2`` (``author="repair"``) in
     ``probation`` -> live run ``healthy`` -> steady state at ``$0.00`` under ``ForbiddenLLM``.
   - ``v1 -> v3_empty``: Health Canary ``empty_ok`` applies the ``gone`` diff respecting
     ``notify_on_gone`` and the second run reuses the 24h DOM-fingerprint cache (0 LLM calls).
   - ``v1 -> v3_layout``: unfixable break exhausts both attempts -> ``needs_attention`` with stale
     records preserved, ``n6`` short-circuit, manual ``POST /repair`` fresh incident, daily cap.
2. ``@pytest.mark.docker`` (CI ``L3 Docker Security``): the same ``v1 -> v3_redesign`` self-healing
   with every extractor (baseline, shadow, live) executed in real ``--network=none``
   ``DockerSandboxRunner`` containers, plus the ``Opus W5`` real-Docker
   ``v1 -> v3_keydrift -> POST /rebaseline -> healthy`` round trip at 0 LLM calls.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin

import httpx
import pytest
import uvicorn
from bs4 import BeautifulSoup, Tag
from fastapi import FastAPI
from pydantic import BaseModel

from faren.__main__ import _FarenUvicornServer
from faren.agent.canary import CanaryExtractionResponse
from faren.agent.health_canary import HealthCanaryVerdict
from faren.agent.repairer import (
    MAX_DAILY_REPAIR_ATTEMPTS,
    MAX_REPAIR_ATTEMPTS_PER_INCIDENT,
    RepairActionEnvelope,
    RepairGiveUpAction,
    RepairProposePatchAction,
)
from faren.api.app import create_app
from faren.api.dto import (
    ChangeEventsListResponse,
    HealthResponse,
    RecordsListResponse,
    RunTriggerResponse,
    SourceDetailDTO,
    SourceRebaselineResponse,
    SourceRepairStartResponse,
)
from faren.events import (
    HealthChangedEvent,
    RepairCompletedEvent,
    RepairStartedEvent,
    SSEEvent,
    SystemHeartbeatEvent,
    parse_sse_event,
)
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FetchPolicy
from faren.llm.fake import FakeLLM, FakeStep
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import SandboxRunner, SnapshotReader
from faren.sandbox.docker_config import (
    DEFAULT_DOCKER_BIN,
    DEFAULT_SANDBOX_IMAGE_REF,
    FAREN_DOCKER_BIN_ENV,
    SANDBOX_INSTANCE_LABEL_KEY,
    SANDBOX_LABEL_KEY,
    SANDBOX_LABEL_VALUE,
    DockerSandboxConfig,
    validate_image_id,
)
from faren.sandbox.docker_runner import DockerSandboxRunner
from faren.sandbox.image_builder import (
    FAREN_SANDBOX_IMAGE_DIGEST_ENV,
    FAREN_SANDBOX_IMAGE_ENV,
    SANDBOX_IMAGE_ID_FILENAME,
    write_persisted_sandbox_image_id,
)
from faren.sources.models import ExtractorCode, FetchPlan, SourceSpec
from faren.sources.patch import (
    PatchExtractorBlocksOp,
    ReplaceExtractorCodeOp,
    SearchReplaceBlock,
    SourceSpecPatch,
    apply_patch_operations,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    FeedbackRepository,
    HealthCanaryCheckRepository,
    RepairAttemptRepository,
    RepairAttemptRow,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.fixture_app import FixtureMode, FixtureServerHandle, start_fixture_server
from faren.testing.forbidden_llm import ForbiddenLLM
from faren.testing.local_runner import LocalTestRunner, LogCallback


@pytest.fixture(autouse=True)
def _pages_without_a_reading(unreadable_pages: None) -> None:
    """These tests cover sources the model cannot read (PDF, JSON, paged): stored records decide."""


_STARTUP_TIMEOUT_S: float = 5.0
_SHUTDOWN_TIMEOUT_S: float = 5.0
_FIXTURE_WAIT_TIMEOUT_S: float = 15.0
_DOCKER_WAIT_TIMEOUT_S: float = 90.0
_DOCKER_CLI_TIMEOUT_S: float = 15.0
_UNSET: object = object()

_CANARY_TARGET: str = "fake-canary"
_CANARY_MODEL: str = "fake/canary-v1"
_REPAIRER_TARGET: str = "fake-repairer"
_REPAIRER_MODEL: str = "fake/repairer-v1"

_V1_KEYS: list[str] = [f"SCH-2026-0{i}" for i in range(1, 7)]
_KEYDRIFT_KEYS: list[str] = [f"LEGACY-0{i}" for i in range(1, 7)]
_V1_TITLES: tuple[str, ...] = (
    "Graduate Robotics Fellowship",
    "Clean Energy Research Grant",
    "Computational Biology Scholarship",
    "Distributed Systems Doctoral Award",
    "Applied Mathematics Stipend",
    "Urban Sustainability Bursary",
)
_V1_DEADLINES: tuple[str, ...] = (
    "2026-10-15",
    "2026-10-30",
    "2026-11-05",
    "2026-11-15",
    "2026-11-20",
    "2026-11-25",
)
_V1_STIPENDS: tuple[int, ...] = (2200, 1500, 1750, 2400, 1600, 1400)


# =============================================================================
# Extractor source strings (executed for real inside Docker) + exact host mirrors
# =============================================================================

# Tolerant v1 extractor: on the redesigned table it silently yields 0 records, so the
# orchestrator routes the anomaly through the Health Canary (``empty_drift`` trigger).
_V1_CODE: str = """\
from bs4 import BeautifulSoup
from urllib.parse import urljoin


def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    rows = []
    for card in soup.select("article.announcement-card"):
        code = card.get("data-id")
        link = card.select_one("a.announcement-link")
        deadline = card.select_one("span.announcement-deadline")
        stipend = card.select_one("span.announcement-stipend")
        if not (code and link and deadline and stipend):
            continue
        rows.append({
            "id": str(code),
            "title": link.get_text(strip=True),
            "deadline": deadline.get_text(strip=True),
            "stipend": int(stipend.get_text(strip=True)),
            "url": urljoin(doc.url, str(link.get("href", ""))),
        })
    return rows
"""

_REDESIGN_PATCH_SEARCH: str = (
    '    for card in soup.select("article.announcement-card"):\n'
    '        code = card.get("data-id")\n'
    '        link = card.select_one("a.announcement-link")\n'
    '        deadline = card.select_one("span.announcement-deadline")\n'
    '        stipend = card.select_one("span.announcement-stipend")'
)
_REDESIGN_PATCH_REPLACE: str = (
    '    for card in soup.select("article.announcement-card, tr.grant-row"):\n'
    '        code = card.get("data-id") or card.get("data-grant-code")\n'
    "        link = (\n"
    '            card.select_one("a.announcement-link")\n'
    '            or card.select_one("td.grant-title a")\n'
    "        )\n"
    "        deadline = (\n"
    '            card.select_one("span.announcement-deadline")\n'
    '            or card.select_one("td.grant-deadline")\n'
    "        )\n"
    "        stipend = (\n"
    '            card.select_one("span.announcement-stipend")\n'
    '            or card.select_one("td.grant-stipend")\n'
    "        )"
)

# Strict v1 extractor: raises on a missing container (``extract_error`` trigger on v3_layout).
_V1_STRICT_CODE: str = """\
from bs4 import BeautifulSoup
from urllib.parse import urljoin


def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    container = soup.select_one("#announcements-list")
    if container is None:
        raise ValueError("Missing required container #announcements-list")
    rows = []
    for card in container.select("article.announcement-card"):
        code = card.get("data-id")
        link = card.select_one("a.announcement-link")
        deadline = card.select_one("span.announcement-deadline")
        stipend = card.select_one("span.announcement-stipend")
        if not (code and link and deadline and stipend):
            continue
        rows.append({
            "id": str(code),
            "title": link.get_text(strip=True),
            "deadline": deadline.get_text(strip=True),
            "stipend": int(stipend.get_text(strip=True)),
            "url": urljoin(doc.url, str(link.get("href", ""))),
        })
    return rows
"""

_LAYOUT_PATCH_SEARCH: str = (
    '    container = soup.select_one("#announcements-list")\n'
    "    if container is None:\n"
    '        raise ValueError("Missing required container #announcements-list")'
)
_LAYOUT_PATCH_REPLACE: str = (
    '    container = soup.select_one("div.redesigned-broken")\n'
    "    if container is None:\n"
    '        raise ValueError("Missing required container div.redesigned-broken")'
)

_LAYOUT_REPLACE_CODE: str = """\
from bs4 import BeautifulSoup
from urllib.parse import urljoin


def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    rows = []
    for item in soup.select("main [data-grant-code], main [data-id]"):
        code = item.get("data-grant-code") or item.get("data-id")
        link = item.select_one("a[href]")
        deadline = item.select_one(".grant-deadline, .announcement-deadline")
        stipend = item.select_one(".grant-stipend, .announcement-stipend")
        if not (code and link and deadline and stipend):
            continue
        rows.append({
            "id": str(code),
            "title": link.get_text(strip=True),
            "deadline": deadline.get_text(strip=True),
            "stipend": int(stipend.get_text(strip=True)),
            "url": urljoin(doc.url, str(link.get("href", ""))),
        })
    return rows
"""


def _row_from_nodes(
    doc_url: str,
    code: object,
    link: Tag | None,
    deadline: Tag | None,
    stipend: Tag | None,
) -> dict[str, Any] | None:
    if not (code and link and deadline and stipend):
        return None
    return {
        "id": str(code),
        "title": link.get_text(strip=True),
        "deadline": deadline.get_text(strip=True),
        "stipend": int(stipend.get_text(strip=True)),
        "url": urljoin(doc_url, str(link.get("href", ""))),
    }


def _soup_and_url(reader: SnapshotReader) -> tuple[BeautifulSoup, str]:
    doc = reader.bundle.documents[0]
    return BeautifulSoup(reader.read_text(doc), "lxml"), doc.url


def _local_v1(reader: SnapshotReader, log: LogCallback) -> list[dict[str, Any]]:
    """Host mirror of ``_V1_CODE``."""
    soup, doc_url = _soup_and_url(reader)
    rows: list[dict[str, Any]] = []
    for card in soup.select("article.announcement-card"):
        row = _row_from_nodes(
            doc_url,
            card.get("data-id"),
            card.select_one("a.announcement-link"),
            card.select_one("span.announcement-deadline"),
            card.select_one("span.announcement-stipend"),
        )
        if row is not None:
            rows.append(row)
    log("info", f"v1 extracted {len(rows)} row(s)")
    return rows


def _local_v2_redesign(reader: SnapshotReader, log: LogCallback) -> list[dict[str, Any]]:
    """Host mirror of ``_V1_CODE`` after the Attempt 1 ``patch_extractor_blocks`` patch."""
    soup, doc_url = _soup_and_url(reader)
    rows: list[dict[str, Any]] = []
    for card in soup.select("article.announcement-card, tr.grant-row"):
        row = _row_from_nodes(
            doc_url,
            card.get("data-id") or card.get("data-grant-code"),
            card.select_one("a.announcement-link") or card.select_one("td.grant-title a"),
            card.select_one("span.announcement-deadline") or card.select_one("td.grant-deadline"),
            card.select_one("span.announcement-stipend") or card.select_one("td.grant-stipend"),
        )
        if row is not None:
            rows.append(row)
    log("info", f"v2 extracted {len(rows)} row(s)")
    return rows


def _strict_rows(reader: SnapshotReader, container_selector: str) -> list[dict[str, Any]]:
    soup, doc_url = _soup_and_url(reader)
    container = soup.select_one(container_selector)
    if container is None:
        raise ValueError(f"Missing required container {container_selector}")
    rows: list[dict[str, Any]] = []
    for card in container.select("article.announcement-card"):
        row = _row_from_nodes(
            doc_url,
            card.get("data-id"),
            card.select_one("a.announcement-link"),
            card.select_one("span.announcement-deadline"),
            card.select_one("span.announcement-stipend"),
        )
        if row is not None:
            rows.append(row)
    return rows


def _local_v1_strict(reader: SnapshotReader, log: LogCallback) -> list[dict[str, Any]]:
    """Host mirror of ``_V1_STRICT_CODE``."""
    _ = log
    return _strict_rows(reader, "#announcements-list")


def _local_layout_patched(reader: SnapshotReader, log: LogCallback) -> list[dict[str, Any]]:
    """Host mirror of ``_V1_STRICT_CODE`` after the (doomed) v3_layout container patch."""
    _ = log
    return _strict_rows(reader, "div.redesigned-broken")


def _local_layout_replaced(reader: SnapshotReader, log: LogCallback) -> list[dict[str, Any]]:
    """Host mirror of ``_LAYOUT_REPLACE_CODE``."""
    _ = log
    soup, doc_url = _soup_and_url(reader)
    rows: list[dict[str, Any]] = []
    for item in soup.select("main [data-grant-code], main [data-id]"):
        row = _row_from_nodes(
            doc_url,
            item.get("data-grant-code") or item.get("data-id"),
            item.select_one("a[href]"),
            item.select_one(".grant-deadline, .announcement-deadline"),
            item.select_one(".grant-stipend, .announcement-stipend"),
        )
        if row is not None:
            rows.append(row)
    return rows


# =============================================================================
# Spec, patches, and scripted LLM steps
# =============================================================================


def _build_schema() -> RecordSchema:
    return RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=False),
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(name="deadline", type="date", required=True, track_changes=True),
            FieldDef(name="stipend", type="int", required=True, track_changes=True),
            FieldDef(name="url", type="url", required=True, track_changes=False),
        ]
    )


def _build_spec(seed_url: str, code: str) -> SourceSpec:
    return SourceSpec(
        version=1,
        fetch_plan=FetchPlan(tier="static_http", seed_urls=[seed_url], max_pages=1),
        extractor=ExtractorCode(source=code),
        record_schema=_build_schema(),
        record_key=["id"],
        expectations=Expectations(min_records=3, can_be_empty=False),
        author="explore",
        summary="Scholarship announcement extractor",
    )


def _redesign_patch() -> SourceSpecPatch:
    return SourceSpecPatch(
        summary="Support the redesigned grant table rows",
        operations=[
            PatchExtractorBlocksOp(
                blocks=[
                    SearchReplaceBlock(
                        search=_REDESIGN_PATCH_SEARCH,
                        replace=_REDESIGN_PATCH_REPLACE,
                    )
                ]
            )
        ],
    )


def _layout_patch() -> SourceSpecPatch:
    return SourceSpecPatch(
        summary="Point the container lookup at the redesigned wrapper",
        operations=[
            PatchExtractorBlocksOp(
                blocks=[
                    SearchReplaceBlock(
                        search=_LAYOUT_PATCH_SEARCH,
                        replace=_LAYOUT_PATCH_REPLACE,
                    )
                ]
            )
        ],
    )


def _layout_replace() -> SourceSpecPatch:
    return SourceSpecPatch(
        summary="Rewrite extractor around generic data attributes",
        operations=[ReplaceExtractorCodeOp(code=_LAYOUT_REPLACE_CODE)],
    )


def _patched_source(seed_url: str, base_code: str, patch: SourceSpecPatch) -> str:
    candidate = apply_patch_operations(_build_spec(seed_url, base_code), patch, author="repair")
    assert isinstance(candidate.extractor, ExtractorCode)
    return candidate.extractor.source


def _raw(model: BaseModel, *, prompt_tokens: int, completion_tokens: int) -> RawLLMOutcome:
    return RawLLMOutcome(
        text=model.model_dump_json(),
        finish_reason="stop",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )


def _empty_verdict() -> RawLLMOutcome:
    return _raw(
        HealthCanaryVerdict(
            items_present=False,
            estimated_item_count=0,
            sample_evidence=[],
            reason="The announcements section is genuinely empty.",
        ),
        prompt_tokens=600,
        completion_tokens=60,
    )


def _probation_canary_v1_records() -> RawLLMOutcome:
    records = [
        {
            "id": key,
            "title": title,
            "deadline": deadline,
            "stipend": stipend,
            "url": f"/announcements/{key}",
        }
        for key, title, deadline, stipend in zip(
            _V1_KEYS, _V1_TITLES, _V1_DEADLINES, _V1_STIPENDS, strict=True
        )
    ]
    return _raw(
        CanaryExtractionResponse(records=records),
        prompt_tokens=850,
        completion_tokens=260,
    )


def _propose(patch: SourceSpecPatch) -> RawLLMOutcome:
    return _raw(
        RepairActionEnvelope(action=RepairProposePatchAction(patch=patch)),
        prompt_tokens=1_400,
        completion_tokens=300,
    )


def _give_up(reason: str) -> RawLLMOutcome:
    return _raw(
        RepairActionEnvelope(action=RepairGiveUpAction(reason=reason)),
        prompt_tokens=1_500,
        completion_tokens=40,
    )


def _make_router(
    *,
    canary_steps: Sequence[FakeStep] = (),
    repairer_steps: Sequence[FakeStep] = (),
) -> tuple[LLMRouter, FakeLLM]:
    """Deterministic ``LLMRouter`` + ``FakeLLM`` with dedicated ``canary``/``repairer`` targets."""
    canary = ModelTarget(name=_CANARY_TARGET, provider="fake", model=_CANARY_MODEL)
    repairer = ModelTarget(name=_REPAIRER_TARGET, provider="fake", model=_REPAIRER_MODEL)
    config = RouterConfig(
        chains={"canary": [canary], "repairer": [repairer]},
        pass_backoff_s=0.0,
    )
    fake_llm = FakeLLM(
        responses={_CANARY_TARGET: list(canary_steps), _REPAIRER_TARGET: list(repairer_steps)}
    )
    return LLMRouter(config, fake_llm), fake_llm


# =============================================================================
# Loopback FarenAI server, live SSE collector, REST and DB helpers
# =============================================================================


class _NoSignalFarenServer(_FarenUvicornServer):
    """FarenAI uvicorn server subclass skipping process-wide signal handlers inside pytest."""

    def install_signal_handlers(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class _FarenHandle:
    host: str
    port: int
    base_url: str
    app: FastAPI

    @property
    def write_headers(self) -> dict[str, str]:
        return {
            "Origin": f"http://{self.host}:{self.port}",
            "Content-Type": "application/json",
        }


@asynccontextmanager
async def _start_faren(
    *,
    db_path: Path,
    fixture_port: int,
    snapshot_dir: Path,
    llm: Any,
    docker_runner: SandboxRunner | None = None,
    sandbox_run_base_dir: Path | None = None,
    enable_self_healing: bool | None = None,
    docker_bin: str | None = None,
) -> AsyncIterator[_FarenHandle]:
    """Serve FarenAI's real FastAPI app on a pre-bound ephemeral loopback TCP socket.

    The Analyst is wired with ``analyst_llm=None`` (host fallback only) so every scripted LLM
    step below belongs to the Health Canary, the probation Canary, or the Repairer.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        actual_port = int(sock.getsockname()[1])
        app = create_app(
            db_path=db_path,
            bind_port=actual_port,
            fetch_policy=FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture_port)})),
            snapshot_dir=snapshot_dir,
            sandbox_run_base_dir=sandbox_run_base_dir,
            docker_runner=docker_runner,
            docker_bin=docker_bin,
            llm=llm,
            analyst_llm=None,
            enable_self_healing=enable_self_healing,
            heartbeat_interval_s=5.0,
        )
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
        async with httpx.AsyncClient(base_url=base_url, trust_env=False, timeout=2.0) as probe:
            deadline = asyncio.get_running_loop().time() + _STARTUP_TIMEOUT_S
            while True:
                if serve_task.done():
                    serve_task.result()
                    raise RuntimeError("FarenAI uvicorn server exited before becoming healthy")
                if server.started:
                    with suppress(httpx.HTTPError):
                        if (await probe.get("/api/health")).status_code == 200:
                            break
                if asyncio.get_running_loop().time() > deadline:
                    raise TimeoutError(f"Timed out waiting for FarenAI on {base_url}/api/health")
                await asyncio.sleep(0.02)
        yield _FarenHandle(host="127.0.0.1", port=actual_port, base_url=base_url, app=app)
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
                serve_task.result()
        finally:
            sock.close()


@dataclass(slots=True)
class _SSECollector:
    """Live TCP subscriber for ``GET /api/events`` collecting typed SSE envelopes in order."""

    base_url: str
    events: list[SSEEvent] = field(default_factory=list)
    _changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    _ready: asyncio.Event = field(default_factory=asyncio.Event)
    _error: BaseException | None = None
    _task: asyncio.Task[None] | None = None

    async def _read_loop(self) -> None:
        timeout = httpx.Timeout(connect=5.0, read=60.0, write=5.0, pool=5.0)
        try:
            async with (
                httpx.AsyncClient(base_url=self.base_url, trust_env=False, timeout=timeout) as c,
                c.stream("GET", "/api/events") as response,
            ):
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")
                data_lines: list[str] = []
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        data_lines.append(line[5:].lstrip(" "))
                        continue
                    if line != "" or not data_lines:
                        continue
                    parsed = parse_sse_event("\n".join(data_lines))
                    data_lines = []
                    async with self._changed:
                        self.events.append(parsed)
                        if isinstance(parsed, SystemHeartbeatEvent):
                            self._ready.set()
                        self._changed.notify_all()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            self._error = exc
            async with self._changed:
                self._changed.notify_all()
            raise

    async def wait_for(
        self,
        predicate: Callable[[SSEEvent], bool],
        *,
        timeout_s: float,
        after: int = 0,
    ) -> SSEEvent:
        """Wait for the first event at index ``>= after`` that satisfies ``predicate``."""

        async def _wait() -> SSEEvent:
            async with self._changed:
                while True:
                    for evt in self.events[after:]:
                        if predicate(evt):
                            return evt
                    if self._error is not None:
                        raise self._error
                    await self._changed.wait()

        return await asyncio.wait_for(_wait(), timeout=timeout_s)


@asynccontextmanager
async def _open_sse(base_url: str) -> AsyncIterator[_SSECollector]:
    collector = _SSECollector(base_url=base_url)
    collector._task = asyncio.create_task(collector._read_loop())
    try:
        await asyncio.wait_for(collector._ready.wait(), timeout=_STARTUP_TIMEOUT_S)
        yield collector
    finally:
        task = collector._task
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


def _is_health_change(source_id: str, new_state: str) -> Callable[[SSEEvent], bool]:
    def _pred(evt: SSEEvent) -> bool:
        return (
            isinstance(evt, HealthChangedEvent)
            and evt.source_id == source_id
            and evt.payload.new_state == new_state
        )

    return _pred


async def _seed_code_source(
    db_path: Path,
    *,
    source_id: str,
    seed_url: str,
    code: str,
    notify_on_gone: bool = True,
) -> None:
    """Seed one scripted ``code`` source (no baseline yet) and its active ``SourceSpec v1``."""
    now = datetime.now(UTC)
    db = Database(db_path)
    await db.initialize()
    try:

        def _insert(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id=source_id,
                    name="Scholarship Portal",
                    seed_url=seed_url,
                    active_spec_version=1,
                    graduation_state="scripted",
                    notify_on_gone=notify_on_gone,
                    created_at=now,
                    updated_at=now,
                ),
            )
            SourceSpecRepository.insert(
                conn, source_id, _build_spec(seed_url, code), created_at=now
            )

        await db.run(_insert)
    finally:
        await db.close()


def _read_db[T](db_path: Path, fn: Callable[[sqlite3.Connection], T]) -> T:
    """Read-only side-channel into the live WAL database (never mutates)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        return fn(conn)
    finally:
        conn.close()


def _run_cost(db_path: Path, run_id: str) -> tuple[str, int, int]:
    row = _read_db(
        db_path,
        lambda conn: conn.execute(
            "SELECT status, llm_calls, total_tokens FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone(),
    )
    assert row is not None, f"run {run_id} not persisted"
    return str(row["status"]), int(row["llm_calls"]), int(row["total_tokens"])


def _repair_attempts(db_path: Path, source_id: str) -> list[RepairAttemptRow]:
    rows = _read_db(
        db_path,
        lambda conn: RepairAttemptRepository.list_for_source(conn, source_id, limit=50),
    )
    return sorted(rows, key=lambda row: row.started_at)


def _canary_checks(db_path: Path, source_id: str) -> list[sqlite3.Row]:
    return _read_db(
        db_path,
        lambda conn: conn.execute(
            "SELECT outcome, extracted_count, estimated_count, llm_calls, total_tokens "
            "FROM health_canary_checks WHERE source_id = ? ORDER BY checked_at",
            (source_id,),
        ).fetchall(),
    )


async def _set_mode(
    client: httpx.AsyncClient, fixture: FixtureServerHandle, mode: FixtureMode
) -> None:
    resp = await client.post(f"{fixture.base_url}/_fixture/mode", json={"mode": mode})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"mode": mode}


async def _run(
    client: httpx.AsyncClient, faren: _FarenHandle, source_id: str
) -> RunTriggerResponse:
    resp = await client.post(
        f"{faren.base_url}/api/sources/{source_id}/run",
        headers=faren.write_headers,
        content=b"{}",
    )
    assert resp.status_code == 200, f"POST /run failed ({resp.status_code}): {resp.text}"
    return RunTriggerResponse.model_validate(resp.json())


async def _detail(
    client: httpx.AsyncClient, faren: _FarenHandle, source_id: str
) -> SourceDetailDTO:
    resp = await client.get(f"{faren.base_url}/api/sources/{source_id}")
    assert resp.status_code == 200, resp.text
    return SourceDetailDTO.model_validate(resp.json())


async def _records(
    client: httpx.AsyncClient,
    faren: _FarenHandle,
    source_id: str,
    status: Literal["active", "gone", "all"],
) -> RecordsListResponse:
    resp = await client.get(
        f"{faren.base_url}/api/sources/{source_id}/records", params={"status": status}
    )
    assert resp.status_code == 200, resp.text
    return RecordsListResponse.model_validate(resp.json())


async def _change_events(
    client: httpx.AsyncClient, faren: _FarenHandle, source_id: str
) -> ChangeEventsListResponse:
    resp = await client.get(f"{faren.base_url}/api/sources/{source_id}/change-events")
    assert resp.status_code == 200, resp.text
    return ChangeEventsListResponse.model_validate(resp.json())


async def _post_repair(
    client: httpx.AsyncClient, faren: _FarenHandle, source_id: str
) -> httpx.Response:
    return await client.post(
        f"{faren.base_url}/api/sources/{source_id}/repair",
        headers=faren.write_headers,
        json={},
    )


# =============================================================================
# Real Docker helpers
# =============================================================================


async def _docker_cli(*args: str, docker_bin: str) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        docker_bin,
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=_DOCKER_CLI_TIMEOUT_S)
    except TimeoutError:
        with suppress(ProcessLookupError, OSError):
            proc.kill()
        raise
    rc = proc.returncode if proc.returncode is not None else -1
    return rc, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")


async def _pin_built_sandbox_image(data_dir: Path) -> str:
    """Resolve the built ``faren-sandbox`` Image ID and persist a file pin when env is unset."""
    docker_bin = os.environ.get(FAREN_DOCKER_BIN_ENV, "").strip() or DEFAULT_DOCKER_BIN
    image_ref = os.environ.get(FAREN_SANDBOX_IMAGE_ENV, "").strip() or DEFAULT_SANDBOX_IMAGE_REF
    rc, stdout, stderr = await _docker_cli(
        "image", "inspect", "--format", "{{.Id}}", image_ref, docker_bin=docker_bin
    )
    assert rc == 0, (
        f"Real Docker sandbox image {image_ref!r} must be built before running -m docker tests "
        f"(run `uv run faren sandbox build --tag faren-sandbox:latest`). stderr={stderr!r}"
    )
    inspected_id = validate_image_id(stdout.strip())
    env_digest = os.environ.get(FAREN_SANDBOX_IMAGE_DIGEST_ENV, "").strip()
    if env_digest:
        assert validate_image_id(env_digest) == inspected_id
    else:
        write_persisted_sandbox_image_id(data_dir / SANDBOX_IMAGE_ID_FILENAME, inspected_id)
    return inspected_id


async def _assert_no_leftover_containers(config: DockerSandboxConfig) -> None:
    rc, stdout, stderr = await _docker_cli(
        "ps",
        "-aq",
        "--filter",
        f"label={SANDBOX_LABEL_KEY}={SANDBOX_LABEL_VALUE}",
        "--filter",
        f"label={SANDBOX_INSTANCE_LABEL_KEY}={config.instance_id}",
        docker_bin=config.docker_bin,
    )
    assert rc == 0, f"docker ps failed (rc={rc}): {stderr}"
    leftovers = [line.strip() for line in stdout.splitlines() if line.strip()]
    assert leftovers == [], f"Leftover sandbox containers: {leftovers}"


def _real_docker_runner(faren: _FarenHandle, expected_image_id: str) -> DockerSandboxConfig:
    runner = faren.app.state.docker_runner
    assert isinstance(runner, DockerSandboxRunner)
    assert runner.config.expected_image_id == expected_image_id
    return runner.config


# =============================================================================
# Shared scenario: v1 -> v3_redesign self-healing (fixture twin + real Docker)
# =============================================================================


@dataclass(frozen=True, slots=True)
class _ServerFactory:
    """Starts FarenAI over the same DB/snapshots with a chosen LLM (router or ForbiddenLLM)."""

    db_path: Path
    snapshot_dir: Path
    fixture_port: int
    docker_runner: SandboxRunner | None
    sandbox_run_base_dir: Path | None

    def start(self, llm: Any) -> Any:
        return _start_faren(
            db_path=self.db_path,
            fixture_port=self.fixture_port,
            snapshot_dir=self.snapshot_dir,
            llm=llm,
            docker_runner=self.docker_runner,
            sandbox_run_base_dir=self.sandbox_run_base_dir,
        )


async def _exercise_redesign_self_healing(
    *,
    servers: _ServerFactory,
    fixture: FixtureServerHandle,
    source_id: str,
    wait_timeout_s: float,
    on_server: Callable[[_FarenHandle], None] = lambda _faren: None,
) -> None:
    db_path = servers.db_path
    router, fake_llm = _make_router(
        canary_steps=[_probation_canary_v1_records()],
        repairer_steps=[_propose(_redesign_patch())],
    )

    async with (
        servers.start(router) as faren,
        httpx.AsyncClient(trust_env=False, timeout=wait_timeout_s) as client,
        _open_sse(faren.base_url) as sse,
    ):
        on_server(faren)
        health = HealthResponse.model_validate(
            (await client.get(f"{faren.base_url}/api/health")).json()
        )
        assert health.status == "ok"
        assert health.db_journal_mode == "wal"
        assert health.llm_configured is True
        assert health.dev_loopback_allow == [f"127.0.0.1:{fixture.port}"]

        # 1. Baseline on v1: 6 records, healthy, 0 LLM calls.
        baseline = await _run(client, faren, source_id)
        assert baseline.status == "ok"
        assert baseline.records_extracted == 6
        assert baseline.health_state == "healthy"
        assert _run_cost(db_path, baseline.run_id) == ("ok", 0, 0)
        assert fake_llm.call_count == 0
        baseline_active = await _records(client, faren, source_id, "active")
        first_seen = {rec.record_key: rec.first_seen for rec in baseline_active.records}
        assert sorted(first_seen) == _V1_KEYS

        # 2. v3_redesign: v1 extractor yields 0 -> layout check confirms drift, 0 LLM.
        await _set_mode(client, fixture, "v3_redesign")
        sse_mark = len(sse.events)
        drift = await _run(client, faren, source_id)
        assert drift.records_extracted == 0
        assert drift.status == "quarantined"
        assert drift.health_state == "confirmed_drift"
        assert drift.is_stale is True
        drift_status, drift_calls, drift_tokens = _run_cost(db_path, drift.run_id)
        assert (drift_status, drift_calls, drift_tokens) == ("quarantined", 0, 0)
        checks = _canary_checks(db_path, source_id)
        assert [
            (row["outcome"], row["extracted_count"], row["estimated_count"]) for row in checks
        ] == [("confirmed_drift", 0, None)]

        # 3. Background Repairer: Attempt 1 patch_extractor_blocks -> shadow pass -> v2 probation.
        await sse.wait_for(
            _is_health_change(source_id, "probation"), timeout_s=wait_timeout_s, after=sse_mark
        )
        repair_events = [
            evt
            for evt in sse.events[sse_mark:]
            if isinstance(evt, (RepairStartedEvent, RepairCompletedEvent, HealthChangedEvent))
            and evt.source_id == source_id
        ]
        assert [evt.type for evt in repair_events] == [
            "health.changed",  # healthy -> confirmed_drift (drift run commit)
            "health.changed",  # confirmed_drift -> repairing
            "repair.started",
            "repair.completed",
            "health.changed",  # repairing -> probation
        ]
        transitions = [
            (evt.payload.previous_state, evt.payload.new_state)
            for evt in repair_events
            if isinstance(evt, HealthChangedEvent)
        ]
        assert transitions == [
            ("healthy", "confirmed_drift"),
            ("confirmed_drift", "repairing"),
            ("repairing", "probation"),
        ]
        started = repair_events[2]
        assert isinstance(started, RepairStartedEvent)
        assert started.payload.attempt_number == 1
        assert started.payload.from_spec_version == 1
        assert started.payload.trigger_reason == "empty_drift"
        completed = repair_events[3]
        assert isinstance(completed, RepairCompletedEvent)
        assert completed.payload.status == "succeeded"
        assert completed.payload.to_spec_version == 2
        assert completed.payload.shadow_overlap_score == 1.0
        assert completed.payload.shadow_fill_rate is not None
        assert completed.payload.shadow_fill_rate >= 0.8
        assert completed.payload.llm_calls == 1
        assert completed.payload.total_tokens == 1_700

        repaired = await _detail(client, faren, source_id)
        assert repaired.active_spec_version == 2
        assert repaired.graduation_state == "probation"
        assert repaired.health_state == "probation"
        assert repaired.repair_attempts_for_incident == 1  # C3: NOT reset at repair commit.
        assert repaired.is_stale is True
        assert repaired.active_record_count == 6
        latest = repaired.latest_repair_attempt
        assert latest is not None
        assert latest.status == "succeeded"
        assert latest.trigger_reason == "empty_drift"
        assert latest.attempt_number == 1
        assert latest.to_spec_version == 2
        assert latest.shadow_overlap_score == 1.0
        assert latest.shadow_record_count == 6
        assert latest.model == _REPAIRER_MODEL

        v2_spec = _read_db(db_path, lambda conn: SourceSpecRepository.get(conn, source_id, 2))
        assert v2_spec is not None
        assert v2_spec.author == "repair"
        assert v2_spec.version == 2
        assert v2_spec.record_key == ["id"]
        assert v2_spec.record_schema == _build_schema()
        assert isinstance(v2_spec.extractor, ExtractorCode)
        assert "tr.grant-row" in v2_spec.extractor.source

        # The Repairer saw the broken snapshot and its trigger, never a separate key list (D2).
        repairer_prompts = "\n".join(
            msg["content"]
            for inv in fake_llm.invocations_for(_REPAIRER_TARGET)
            for msg in inv.messages
        )
        assert "Trigger reason: empty_drift" in repairer_prompts
        assert "grant-row" in repairer_prompts
        assert "healthy_active_keys" not in repairer_prompts

        # 4. Live run on v3_redesign with v2: 6/6 records -> healthy, counter reset.
        live = await _run(client, faren, source_id)
        assert live.status == "ok"
        assert live.records_extracted == 6
        assert live.changes_detected == 0
        assert live.health_state == "healthy"
        assert live.is_stale is False
        assert _run_cost(db_path, live.run_id)[1] == 1  # one probation Canary verification.
        healed = await _detail(client, faren, source_id)
        assert healed.health_state == "healthy"
        assert healed.repair_attempts_for_incident == 0
        healed_active = await _records(client, faren, source_id, "active")
        assert {rec.record_key: rec.first_seen for rec in healed_active.records} == first_seen
        assert fake_llm.call_count == 2

    # 5. Steady state on unchanged v3_redesign under ForbiddenLLM: $0.00.
    async with (
        servers.start(ForbiddenLLM()) as faren,
        httpx.AsyncClient(trust_env=False, timeout=wait_timeout_s) as client,
    ):
        on_server(faren)
        steady = await _run(client, faren, source_id)
        assert steady.status == "ok"
        assert steady.records_extracted == 6
        assert steady.changes_detected == 0
        assert steady.health_state == "healthy"
        assert _run_cost(db_path, steady.run_id) == ("ok", 0, 0)
        steady_detail = await _detail(client, faren, source_id)
        assert steady_detail.active_spec_version == 2
        assert steady_detail.repair_attempts_for_incident == 0
    assert fake_llm.call_count == 2
    assert len(_repair_attempts(db_path, source_id)) == 1


# =============================================================================
# 1. @pytest.mark.fixture — LocalTestRunner twin (CI Backend `pytest -m fixture`)
# =============================================================================


@pytest.mark.fixture
async def test_l4_fixture_v1_to_v3_redesign_self_heals_to_probation_then_healthy_at_zero_cost(
    tmp_path: Path,
) -> None:
    """v1 -> v3_redesign: Canary drift -> Attempt 1 patch -> v2 probation -> healthy -> $0.00."""
    source_id = "src_m4a_redesign"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        seed_url = f"{fixture.base_url}/announcements"
        await _seed_code_source(db_path, source_id=source_id, seed_url=seed_url, code=_V1_CODE)
        local_runner = LocalTestRunner(
            {
                _V1_CODE: _local_v1,
                _patched_source(seed_url, _V1_CODE, _redesign_patch()): _local_v2_redesign,
            },
            reader_factory=SnapshotStore(snapshot_dir).open_reader,
        )
        await _exercise_redesign_self_healing(
            servers=_ServerFactory(
                db_path=db_path,
                snapshot_dir=snapshot_dir,
                fixture_port=fixture.port,
                docker_runner=local_runner,
                sandbox_run_base_dir=None,
            ),
            fixture=fixture,
            source_id=source_id,
            wait_timeout_s=_FIXTURE_WAIT_TIMEOUT_S,
        )


@pytest.mark.fixture
async def test_l4_fixture_v1_to_v3_empty_empty_ok_applies_gone_diff_and_caches_zero_llm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """v1 -> v3_empty: Canary empty_ok -> gone diff (notify_on_gone) -> healthy -> 0-LLM repeat."""
    # This test is about what a believed empty page does; holding it back has its own tests.
    monkeypatch.setattr("faren.sources.orchestrator.is_empty_confirmed", lambda **_: True)
    notify_id = "src_m4a_empty_notify"
    quiet_id = "src_m4a_empty_quiet"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"
    router, fake_llm = _make_router(canary_steps=[_empty_verdict(), _empty_verdict()])

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        seed_url = f"{fixture.base_url}/announcements"
        await _seed_code_source(
            db_path, source_id=notify_id, seed_url=seed_url, code=_V1_CODE, notify_on_gone=True
        )
        await _seed_code_source(
            db_path, source_id=quiet_id, seed_url=seed_url, code=_V1_CODE, notify_on_gone=False
        )
        local_runner = LocalTestRunner(
            {_V1_CODE: _local_v1}, reader_factory=SnapshotStore(snapshot_dir).open_reader
        )
        async with (
            _start_faren(
                db_path=db_path,
                fixture_port=fixture.port,
                snapshot_dir=snapshot_dir,
                llm=router,
                docker_runner=local_runner,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=_FIXTURE_WAIT_TIMEOUT_S) as client,
        ):
            for source_id in (notify_id, quiet_id):
                baseline = await _run(client, faren, source_id)
                assert (baseline.status, baseline.records_extracted) == ("ok", 6)
                assert baseline.health_state == "healthy"
            assert fake_llm.call_count == 0

            await _set_mode(client, fixture, "v3_empty")
            expected_gone_events = {notify_id: 6, quiet_id: 0}
            for source_id in (notify_id, quiet_id):
                empty = await _run(client, faren, source_id)
                assert empty.status == "ok"
                assert empty.records_extracted == 0
                assert empty.health_state == "healthy"
                assert empty.is_stale is False
                assert empty.changes_detected == expected_gone_events[source_id]
                assert _run_cost(db_path, empty.run_id) == ("ok", 1, 660)

                detail = await _detail(client, faren, source_id)
                assert detail.health_state == "healthy"
                assert detail.consecutive_suspect_runs == 0
                assert detail.repair_attempts_for_incident == 0
                assert detail.active_record_count == 0
                assert detail.latest_repair_attempt is None

                gone = await _records(client, faren, source_id, "gone")
                assert sorted(rec.record_key for rec in gone.records) == _V1_KEYS
                assert (await _records(client, faren, source_id, "active")).total_count == 0

                events = await _change_events(client, faren, source_id)
                gone_events = [evt for evt in events.events if evt.kind == "gone"]
                assert len(gone_events) == expected_gone_events[source_id]
                assert all(not evt.quarantined for evt in gone_events)
                assert [evt for evt in events.events if evt.kind == "incident"] == []

                checks = _canary_checks(db_path, source_id)
                assert [(row["outcome"], row["llm_calls"]) for row in checks] == [("empty_ok", 1)]
            assert fake_llm.call_count == 2

            # Second tick on the identical empty DOM reuses the 24h empty_ok cache: 0 LLM calls.
            for source_id in (notify_id, quiet_id):
                repeat = await _run(client, faren, source_id)
                assert repeat.status == "ok"
                assert repeat.changes_detected == 0
                assert repeat.health_state == "healthy"
                assert repeat.is_stale is False
                assert _run_cost(db_path, repeat.run_id) == ("ok", 0, 0)
                assert len(_canary_checks(db_path, source_id)) == 1
            assert fake_llm.call_count == 2
            assert _repair_attempts(db_path, notify_id) == []
            assert _repair_attempts(db_path, quiet_id) == []


@pytest.mark.fixture
async def test_l4_fixture_v1_to_v3_layout_exhausts_to_needs_attention_then_manual_repair_and_daily_cap(  # noqa: E501
    tmp_path: Path,
) -> None:
    """v1 -> v3_layout: 2 failed attempts -> needs_attention -> n6 -> POST /repair -> 409 cap."""
    source_id = "src_m4a_layout"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"
    router, fake_llm = _make_router(
        repairer_steps=[
            # Automatic incident (extract_error): Attempt 1 patch rejected, then give up.
            _propose(_layout_patch()),
            _give_up("The redesigned page lists no scholarship rows to extract."),
            # Attempt 2: full rewrite also rejected by the shadow run, then give up.
            _propose(_layout_replace()),
            _give_up("No scholarship items exist in the redesigned layout."),
            # Manual incident (POST /repair): both attempts give up immediately.
            _give_up("Still no scholarship rows in the redesigned layout."),
            _give_up("Still no scholarship rows in the redesigned layout."),
        ],
    )
    assert MAX_REPAIR_ATTEMPTS_PER_INCIDENT == 2
    assert MAX_DAILY_REPAIR_ATTEMPTS == 4

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        seed_url = f"{fixture.base_url}/announcements"
        await _seed_code_source(
            db_path, source_id=source_id, seed_url=seed_url, code=_V1_STRICT_CODE
        )
        local_runner = LocalTestRunner(
            {
                _V1_STRICT_CODE: _local_v1_strict,
                _patched_source(seed_url, _V1_STRICT_CODE, _layout_patch()): _local_layout_patched,
                _LAYOUT_REPLACE_CODE: _local_layout_replaced,
            },
            reader_factory=SnapshotStore(snapshot_dir).open_reader,
        )
        async with (
            _start_faren(
                db_path=db_path,
                fixture_port=fixture.port,
                snapshot_dir=snapshot_dir,
                llm=router,
                docker_runner=local_runner,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=_FIXTURE_WAIT_TIMEOUT_S) as client,
            _open_sse(faren.base_url) as sse,
        ):
            baseline = await _run(client, faren, source_id)
            assert (baseline.status, baseline.records_extracted) == ("ok", 6)

            # 1. Unfixable break: extractor raises -> confirmed_drift -> 2 attempts -> exhausted.
            await _set_mode(client, fixture, "v3_layout")
            mark = len(sse.events)
            broken = await _run(client, faren, source_id)
            assert broken.records_extracted == 0
            assert broken.health_state == "confirmed_drift"
            assert broken.is_stale is True
            await sse.wait_for(
                _is_health_change(source_id, "needs_attention"),
                timeout_s=_FIXTURE_WAIT_TIMEOUT_S,
                after=mark,
            )
            completed = [
                evt.payload
                for evt in sse.events[mark:]
                if isinstance(evt, RepairCompletedEvent) and evt.source_id == source_id
            ]
            assert [(p.attempt_number, p.status) for p in completed] == [
                (1, "rejected_shadow"),
                (2, "exhausted"),
            ]
            assert all(p.to_spec_version is None for p in completed)
            assert [p.llm_calls for p in completed] == [2, 2]

            exhausted = await _detail(client, faren, source_id)
            assert exhausted.health_state == "needs_attention"
            assert exhausted.repair_attempts_for_incident == 2
            assert exhausted.active_spec_version == 1
            assert exhausted.graduation_state == "scripted"
            assert exhausted.is_stale is True
            assert exhausted.active_record_count == 6
            assert exhausted.latest_repair_attempt is not None
            assert exhausted.latest_repair_attempt.status == "exhausted"
            attempts = _repair_attempts(db_path, source_id)
            assert [(a.trigger_reason, a.attempt_number, a.status) for a in attempts] == [
                ("extract_error", 1, "rejected_shadow"),
                ("extract_error", 2, "exhausted"),
            ]
            assert attempts[0].shadow_record_count == 0
            active = await _records(client, faren, source_id, "active")
            assert sorted(rec.record_key for rec in active.records) == _V1_KEYS
            assert active.is_stale is True
            assert (await _records(client, faren, source_id, "gone")).total_count == 0

            def _incidents(page: ChangeEventsListResponse) -> int:
                return sum(1 for evt in page.events if evt.kind == "incident")

            events = await _change_events(client, faren, source_id)
            assert _incidents(events) <= 1
            assert all(evt.kind == "incident" for evt in events.events)
            assert fake_llm.call_count == 4

            # 2. n6: the next broken run short-circuits to needs_attention without repairing.
            mark = len(sse.events)
            again = await _run(client, faren, source_id)
            assert again.health_state == "needs_attention"
            assert again.is_stale is True
            assert _run_cost(db_path, again.run_id)[1:] == (0, 0)
            assert len(_repair_attempts(db_path, source_id)) == 2
            assert not any(isinstance(evt, RepairStartedEvent) for evt in sse.events[mark:])
            assert _incidents(await _change_events(client, faren, source_id)) <= 1
            assert fake_llm.call_count == 4

            # 3. Manual POST /repair: fresh incident (counter reset), still capped per UTC day.
            mark = len(sse.events)
            manual = await _post_repair(client, faren, source_id)
            assert manual.status_code == 202, manual.text
            started = SourceRepairStartResponse.model_validate(manual.json())
            assert started.health_state == "confirmed_drift"
            assert started.from_spec_version == 1
            assert started.repair_attempts_today == 2
            assert started.max_daily_repair_attempts == MAX_DAILY_REPAIR_ATTEMPTS
            await sse.wait_for(
                _is_health_change(source_id, "needs_attention"),
                timeout_s=_FIXTURE_WAIT_TIMEOUT_S,
                after=mark,
            )
            attempts = _repair_attempts(db_path, source_id)
            assert [(a.trigger_reason, a.attempt_number, a.status) for a in attempts] == [
                ("extract_error", 1, "rejected_shadow"),
                ("extract_error", 2, "exhausted"),
                ("manual", 1, "failed"),
                ("manual", 2, "exhausted"),
            ]
            after_manual = await _detail(client, faren, source_id)
            assert after_manual.health_state == "needs_attention"
            assert after_manual.repair_attempts_for_incident == 2
            assert after_manual.active_record_count == 6
            assert after_manual.is_stale is True
            assert fake_llm.call_count == 6

            capped = await _post_repair(client, faren, source_id)
            assert capped.status_code == 409, capped.text
            assert "daily" in capped.json()["detail"].lower()
            assert len(_repair_attempts(db_path, source_id)) == MAX_DAILY_REPAIR_ATTEMPTS
            final = await _detail(client, faren, source_id)
            assert final.health_state == "needs_attention"
            assert (
                sorted(
                    rec.record_key
                    for rec in (await _records(client, faren, source_id, "active")).records
                )
                == _V1_KEYS
            )
            assert fake_llm.call_count == 6


# =============================================================================
# 2. @pytest.mark.docker — Real DockerSandboxRunner (CI L3 Docker Security)
# =============================================================================


@pytest.mark.docker
async def test_l4_docker_v1_to_v3_redesign_self_heals_in_real_sandbox(tmp_path: Path) -> None:
    """Real Docker: baseline, Replay Shadow Run, and live v2 runs all execute in containers."""
    source_id = "src_m4a_docker_redesign"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"
    sandbox_run_dir = tmp_path / "sandbox-runs"
    image_id = await _pin_built_sandbox_image(db_path.parent)
    configs: list[DockerSandboxConfig] = []

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        await _seed_code_source(
            db_path,
            source_id=source_id,
            seed_url=f"{fixture.base_url}/announcements",
            code=_V1_CODE,
        )
        await _exercise_redesign_self_healing(
            servers=_ServerFactory(
                db_path=db_path,
                snapshot_dir=snapshot_dir,
                fixture_port=fixture.port,
                docker_runner=None,
                sandbox_run_base_dir=sandbox_run_dir,
            ),
            fixture=fixture,
            source_id=source_id,
            wait_timeout_s=_DOCKER_WAIT_TIMEOUT_S,
            on_server=lambda faren: configs.append(_real_docker_runner(faren, image_id)),
        )

    assert len(configs) == 2
    for config in configs:
        await _assert_no_leftover_containers(config)
    if sandbox_run_dir.exists():
        assert [p for p in sandbox_run_dir.iterdir() if p.name != ".lock"] == []


@pytest.mark.docker
async def test_l4_docker_v1_to_v3_keydrift_rebaseline_recovers_with_zero_llm(
    tmp_path: Path,
) -> None:
    """Opus W5: real Docker v1 -> v3_keydrift (needs_attention) -> POST /rebaseline -> healthy.

    Self-healing is disabled here on purpose: under ``ForbiddenLLM`` an enabled Repairer would
    be enqueued by ``key_drift``; this test isolates the zero-LLM manual rebaseline path.
    """
    source_id = "src_m4a_docker_rebaseline"
    db_path = tmp_path / "faren.db"
    snapshot_dir = tmp_path / "snapshots"
    sandbox_run_dir = tmp_path / "sandbox-runs"
    image_id = await _pin_built_sandbox_image(db_path.parent)
    docker_config: DockerSandboxConfig | None = None

    async with start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0) as fixture:
        await _seed_code_source(
            db_path,
            source_id=source_id,
            seed_url=f"{fixture.base_url}/announcements",
            code=_V1_CODE,
        )
        async with (
            _start_faren(
                db_path=db_path,
                fixture_port=fixture.port,
                snapshot_dir=snapshot_dir,
                llm=ForbiddenLLM(),
                sandbox_run_base_dir=sandbox_run_dir,
                enable_self_healing=False,
            ) as faren,
            httpx.AsyncClient(trust_env=False, timeout=_DOCKER_WAIT_TIMEOUT_S) as client,
        ):
            docker_config = _real_docker_runner(faren, image_id)

            baseline = await _run(client, faren, source_id)
            assert (baseline.status, baseline.records_extracted) == ("ok", 6)
            assert baseline.health_state == "healthy"

            for key in ("SCH-2026-01", "SCH-2026-02"):
                fb = await client.post(
                    f"{faren.base_url}/api/feedback",
                    headers=faren.write_headers,
                    json={"source_id": source_id, "record_key": key, "vote": "up"},
                )
                assert fb.status_code in (200, 201), fb.text

            await _set_mode(client, fixture, "v3_keydrift")
            drift = await _run(client, faren, source_id)
            assert drift.status == "needs_attention"
            assert drift.health_state == "needs_attention"
            assert drift.is_stale is True
            active = await _records(client, faren, source_id, "active")
            assert sorted(rec.record_key for rec in active.records) == _V1_KEYS

            resp = await client.post(
                f"{faren.base_url}/api/sources/{source_id}/rebaseline",
                headers=faren.write_headers,
                json={"confirm": True},
            )
            assert resp.status_code == 200, resp.text
            rebased = SourceRebaselineResponse.model_validate(resp.json())
            assert rebased.archived_count == 6
            assert rebased.new_baseline_count == 6
            assert rebased.source.health_state == "healthy"
            assert rebased.source.is_stale is False
            assert rebased.source.repair_attempts_for_incident == 0
            assert _run_cost(db_path, rebased.run_id) == ("ok", 0, 0)

            active = await _records(client, faren, source_id, "active")
            assert sorted(rec.record_key for rec in active.records) == _KEYDRIFT_KEYS
            gone = await _records(client, faren, source_id, "gone")
            assert sorted(rec.record_key for rec in gone.records) == _V1_KEYS
            feedback = _read_db(
                db_path, lambda conn: FeedbackRepository.list_for_source(conn, source_id)
            )
            assert feedback == []

            followup = await _run(client, faren, source_id)
            assert followup.status == "ok"
            assert followup.records_extracted == 6
            assert followup.changes_detected == 0
            assert followup.health_state == "healthy"
            assert followup.is_stale is False
            assert _run_cost(db_path, followup.run_id) == ("ok", 0, 0)
            checks = _read_db(
                db_path,
                lambda conn: HealthCanaryCheckRepository.count_llm_calls_for_day(
                    conn, source_id=source_id, day_utc=datetime.now(UTC).strftime("%Y-%m-%d")
                ),
            )
            assert checks == 0

    assert docker_config is not None
    await _assert_no_leftover_containers(docker_config)
    if sandbox_run_dir.exists():
        assert [p for p in sandbox_run_dir.iterdir() if p.name != ".lock"] == []
