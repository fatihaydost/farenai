"""L4 M4b acquisition-tiers E2E suites (PDF, Browser SPA + XHR, XHR Promotion, Static->SPA).

Every test runs FarenAI's real stack over loopback TCP sockets against ``start_fixture_server``:
- ``@pytest.mark.fixture`` (CI ``Backend``): non-Docker L4 twin using ``LocalTestRunner`` and a
  deterministic fake browser fetcher covering PDF auto-upgrade, SPA XHR diffing, and static->SPA
  self-healing.
- ``@pytest.mark.docker`` (CI ``L3 Docker Security``): full zero-mock Docker L4 suite running real
  ``faren-browser:latest`` containers (``--network=none`` + Host SSRF Egress Proxy) AND real
  ``faren-sandbox:latest`` containers for:
  1. End-to-end ``tier="pdf"`` (``v1 -> v2`` diff, zero host PDF parsing, ``ForbiddenLLM``).
  2. End-to-end ``tier="browser"`` SPA + XHR capture + sandbox extraction + ``v1 -> v2`` diff.
  3. End-to-end Tier-3 -> Tier-1 verbatim-GET XHR promotion (``$0`` HTTP JSON steady state).
  4. End-to-end static -> SPA self-healing (``v3_spa_migration`` -> Health Canary -> Repairer
     ``update_fetch_plan(tier="browser")`` + disk-only shadow re-fetch -> ``v2`` ``probation`` ->
     ``healthy``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin

import httpx
import pytest
from bs4 import BeautifulSoup, Tag

from faren.agent.canary import CanaryExtractionResponse
from faren.agent.health_canary import HealthCanaryVerdict
from faren.agent.models import (
    ExplorerActionEnvelope,
    FinishAction,
    ProposeSpecAction,
)
from faren.agent.repairer import (
    RepairActionEnvelope,
    RepairProposePatchAction,
)
from faren.api.app import create_app
from faren.api.dto import (
    ExploreApproveResponse,
    ExploreSessionDTO,
    ExploreStartResponse,
    HealthResponse,
    RecordsListResponse,
    RunTriggerResponse,
    SourceDetailDTO,
)
from faren.browser import (
    BROWSER_INSTANCE_LABEL_KEY,
    BROWSER_LABEL_KEY,
    BROWSER_LABEL_VALUE,
    BrowserFetcher,
    BrowserHealthInfo,
    BrowserRunnerConfig,
    parse_allow_no_sandbox_env,
)
from faren.fetch.http_fetcher import FetchedDocument, FetchedXHR
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FetchPolicy
from faren.llm.fake import FakeLLM, FakeStep
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox import DockerSandboxConfig, DockerSandboxRunner
from faren.sandbox.base import SnapshotReader
from faren.sandbox.docker_config import (
    SANDBOX_INSTANCE_LABEL_KEY,
    SANDBOX_LABEL_KEY,
    SANDBOX_LABEL_VALUE,
)
from faren.sources.models import ExtractorCode, FetchPlan, FetchTier, SourceSpec
from faren.sources.patch import SourceSpecPatch, UpdateFetchPlanOp
from faren.storage.db import Database
from faren.storage.repositories import (
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.fixture_app import (
    FixtureMode,
    FixtureServerHandle,
    render_fixture_html,
    start_fixture_server,
)
from faren.testing.forbidden_llm import ForbiddenLLM
from faren.testing.local_runner import LocalTestRunner, LogCallback


@pytest.fixture(autouse=True)
def _pages_without_a_reading(unreadable_pages: None) -> None:
    """These tests cover sources the model cannot read (PDF, JSON, paged): stored records decide."""


_V1_KEYS: list[str] = [f"SCH-2026-0{i}" for i in range(1, 7)]
_V2_ACTIVE_KEYS: list[str] = [
    "SCH-2026-01",
    "SCH-2026-02",
    "SCH-2026-03",
    "SCH-2026-04",
    "SCH-2026-05",
    "SCH-2026-07",
]

_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="id", type="str", required=True, track_changes=False),
        FieldDef(name="title", type="str", required=True, track_changes=True),
        FieldDef(name="deadline", type="date", required=True, track_changes=True),
        FieldDef(name="stipend", type="int", required=True, track_changes=True),
        FieldDef(name="views_text", type="str", required=False, track_changes=False),
        FieldDef(name="url", type="url", required=True, track_changes=True),
    ]
)

_PDF_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="id", type="str", required=True, track_changes=False),
        FieldDef(name="title", type="str", required=True, track_changes=True),
        FieldDef(name="deadline", type="date", required=True, track_changes=True),
        FieldDef(name="stipend", type="int", required=True, track_changes=True),
        FieldDef(name="views_text", type="str", required=False, track_changes=False),
    ]
)

_HTML_CARD_EXTRACTOR_CODE = """from urllib.parse import urljoin
from bs4 import BeautifulSoup

def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    records = []
    for card in soup.select("article.announcement-card"):
        rec_id = (card.get("data-id") or "").strip()
        link = card.select_one("a.announcement-link")
        dl = card.select_one(".announcement-deadline")
        st = card.select_one(".announcement-stipend")
        vw = card.select_one(".announcement-views")
        if not rec_id or link is None or dl is None or st is None:
            continue
        href = (link.get("href") or "").strip()
        records.append({
            "id": rec_id,
            "title": link.get_text(strip=True),
            "deadline": dl.get_text(strip=True),
            "stipend": int(st.get_text(strip=True)),
            "views_text": vw.get_text(strip=True) if vw is not None else "",
            "url": urljoin(doc.url, href),
        })
    return records
"""

_JSON_API_EXTRACTOR_CODE = """import json
from urllib.parse import urljoin

def extract(reader, log):
    doc = reader.bundle.documents[0]
    payload = json.loads(reader.read_text(doc))
    records = []
    for item in payload.get("items", []):
        records.append({
            "id": str(item["id"]),
            "title": str(item["title"]),
            "deadline": str(item["deadline"]),
            "stipend": int(item["stipend"]),
            "views_text": str(item.get("views_text", "")),
            "url": urljoin(doc.url, str(item["url"])),
        })
    return records
"""

_PDF_EXTRACTOR_CODE = """import io
import pdfplumber

def extract(reader, log):
    raw = reader.read_bytes(reader.bundle.documents[0])
    records = []
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for page in pdf.pages:
            for line in (page.extract_text() or "").splitlines():
                if not line.startswith("SCH-"):
                    continue
                parts = [part.strip() for part in line.split("|")]
                if len(parts) < 5:
                    continue
                records.append({
                    "id": parts[0],
                    "title": parts[1],
                    "deadline": parts[2],
                    "stipend": int(parts[3]),
                    "views_text": parts[4],
                })
    return records
"""


def _local_html_card_extractor(reader: SnapshotReader, log: LogCallback) -> list[dict[str, Any]]:
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    records: list[dict[str, Any]] = []
    for card in soup.select("article.announcement-card"):
        rec_id = str(card.get("data-id") or "").strip()
        link = card.select_one("a.announcement-link")
        dl = card.select_one(".announcement-deadline")
        st = card.select_one(".announcement-stipend")
        vw = card.select_one(".announcement-views")
        if not rec_id or not isinstance(link, Tag) or dl is None or st is None:
            continue
        href = str(link.get("href") or "").strip()
        records.append(
            {
                "id": rec_id,
                "title": link.get_text(strip=True),
                "deadline": dl.get_text(strip=True),
                "stipend": int(st.get_text(strip=True)),
                "views_text": vw.get_text(strip=True) if vw is not None else "",
                "url": urljoin(doc.url, href),
            }
        )
    return records


def _local_pdf_text_extractor(reader: SnapshotReader, log: LogCallback) -> list[dict[str, Any]]:
    """Minimal fixture-only parser for our synthetic PDF stream (never used in production)."""
    raw = reader.read_bytes(reader.bundle.documents[0]).decode("latin-1", errors="ignore")
    records: list[dict[str, Any]] = []
    for chunk in raw.splitlines():
        if "(SCH-" not in chunk:
            continue
        start = chunk.find("(")
        end = chunk.rfind(")")
        if start == -1 or end <= start:
            continue
        parts = [p.strip() for p in chunk[start + 1 : end].split("|")]
        if len(parts) < 5:
            continue
        records.append(
            {
                "id": parts[0],
                "title": parts[1],
                "deadline": parts[2],
                "stipend": int(parts[3]),
                "views_text": parts[4],
            }
        )
    return records


def _v1_canary_records(base_url: str) -> list[dict[str, Any]]:
    return [
        {
            "id": "SCH-2026-01",
            "title": "Graduate Robotics Fellowship",
            "deadline": "2026-10-15",
            "stipend": 2200,
            "views_text": "142 views",
            "url": f"{base_url}/announcements/SCH-2026-01",
        },
        {
            "id": "SCH-2026-02",
            "title": "Clean Energy Research Grant",
            "deadline": "2026-10-30",
            "stipend": 1500,
            "views_text": "98 views",
            "url": f"{base_url}/announcements/SCH-2026-02",
        },
        {
            "id": "SCH-2026-03",
            "title": "Computational Biology Scholarship",
            "deadline": "2026-11-05",
            "stipend": 1750,
            "views_text": "64 views",
            "url": f"{base_url}/announcements/SCH-2026-03",
        },
        {
            "id": "SCH-2026-04",
            "title": "Distributed Systems Doctoral Award",
            "deadline": "2026-11-15",
            "stipend": 2400,
            "views_text": "117 views",
            "url": f"{base_url}/announcements/SCH-2026-04",
        },
        {
            "id": "SCH-2026-05",
            "title": "Applied Mathematics Stipend",
            "deadline": "2026-11-20",
            "stipend": 1600,
            "views_text": "83 views",
            "url": f"{base_url}/announcements/SCH-2026-05",
        },
        {
            "id": "SCH-2026-06",
            "title": "Urban Sustainability Bursary",
            "deadline": "2026-11-25",
            "stipend": 1400,
            "views_text": "51 views",
            "url": f"{base_url}/announcements/SCH-2026-06",
        },
    ]


async def _docker_cli(*args: str, timeout_s: float = 30.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    return (
        proc.returncode if proc.returncode is not None else -1,
        stdout_b.decode("utf-8", errors="replace").strip(),
        stderr_b.decode("utf-8", errors="replace").strip(),
    )


async def _resolve_image_id(tag: str) -> str:
    rc, out, err = await _docker_cli("image", "inspect", "-f", "{{.Id}}", tag)
    assert rc == 0 and out.startswith("sha256:"), (
        f"Image {tag} must be built before running @pytest.mark.docker L4 tests: rc={rc} err={err}"
    )
    return out


async def _assert_zero_orphan_containers(
    *,
    browser_instance_id: str | None = None,
    sandbox_instance_id: str | None = None,
) -> None:
    if browser_instance_id is not None:
        rc, out, err = await _docker_cli(
            "ps",
            "-aq",
            "--filter",
            f"label={BROWSER_LABEL_KEY}={BROWSER_LABEL_VALUE}",
            "--filter",
            f"label={BROWSER_INSTANCE_LABEL_KEY}={browser_instance_id}",
        )
        assert rc == 0, err
        assert [ln for ln in out.splitlines() if ln.strip()] == []
    if sandbox_instance_id is not None:
        rc, out, err = await _docker_cli(
            "ps",
            "-aq",
            "--filter",
            f"label={SANDBOX_LABEL_KEY}={SANDBOX_LABEL_VALUE}",
            "--filter",
            f"label={SANDBOX_INSTANCE_LABEL_KEY}={sandbox_instance_id}",
        )
        assert rc == 0, err
        assert [ln for ln in out.splitlines() if ln.strip()] == []


def _make_router_with_role_steps(
    role_steps: dict[str, Sequence[FakeStep]],
) -> tuple[LLMRouter, FakeLLM]:
    targets = {
        "explorer": ModelTarget(name="exp", provider="fake", model="fake/explorer"),
        "canary": ModelTarget(name="can", provider="fake", model="fake/canary"),
        "analyst": ModelTarget(name="ana", provider="fake", model="fake/analyst"),
        "repairer": ModelTarget(name="rep", provider="fake", model="fake/repairer"),
    }
    responses: dict[str, list[FakeStep]] = {}
    for role, steps in role_steps.items():
        responses[targets[role].name] = list(steps)
    fake = FakeLLM(responses=responses)
    config = RouterConfig(
        chains={role: [target] for role, target in targets.items()},
        pass_backoff_s=0.0,
    )
    return LLMRouter(config, fake), fake


def _json_step(payload: Any) -> FakeStep:
    text = (
        payload.model_dump_json()
        if hasattr(payload, "model_dump_json")
        else json.dumps(payload, ensure_ascii=False)
    )
    return RawLLMOutcome(
        text=text,
        finish_reason="stop",
        prompt_tokens=120,
        completion_tokens=60,
        total_tokens=180,
    )


async def _seed_source(
    db_path: Path,
    *,
    source_id: str,
    name: str,
    seed_url: str,
    tier: FetchTier,
    code: str,
    schema: RecordSchema = _SCHEMA,
    graduation_state: Literal["exploring", "probation", "scripted"] = "scripted",
) -> None:
    db = Database(db_path)
    await db.initialize()
    try:
        spec = SourceSpec(
            version=1,
            fetch_plan=FetchPlan(seed_urls=[seed_url], tier=tier),
            record_schema=schema,
            record_key=["id"],
            expectations=Expectations(
                min_records=4,
                can_be_empty=False,
                max_drop_ratio=0.7,
                max_churn_ratio=0.7,
                min_key_overlap=0.5,
                min_fill_rate=0.8,
            ),
            extractor=ExtractorCode(source=code),
            author="explore",
            summary="M4b L4 seeded source",
        )
        now = datetime.now(UTC)

        def _insert(conn: sqlite3.Connection) -> None:
            with conn:
                SourceRepository.insert(
                    conn,
                    SourceRow(
                        source_id=source_id,
                        name=name,
                        seed_url=seed_url,
                        active_spec_version=1,
                        graduation_state=graduation_state,
                        health_state="healthy",
                        probation_verified_runs=2 if graduation_state == "scripted" else 0,
                        probation_required_runs=2,
                        schema_locked=True,
                        created_at=now,
                        updated_at=now,
                    ),
                )
                SourceSpecRepository.insert(conn, source_id, spec, created_at=now)

        await db.run(_insert)
    finally:
        await db.close()


async def _set_fixture_mode(srv: FixtureServerHandle, mode: FixtureMode) -> None:
    async with httpx.AsyncClient(trust_env=False) as http_client:
        resp = await http_client.post(f"{srv.base_url}/_fixture/mode", json={"mode": mode})
        assert resp.status_code == 200, resp.text


@asynccontextmanager
async def _open_asgi_app(
    *,
    db_path: Path,
    snapshot_dir: Path,
    fixture_port: int,
    sandbox_runner: Any,
    browser_fetcher: Any,
    llm: Any,
    enable_self_healing: bool = True,
) -> AsyncIterator[tuple[Any, httpx.AsyncClient, dict[str, str]]]:
    app = create_app(
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        fetch_policy=FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture_port)})),
        sandbox_runner=sandbox_runner,
        browser_fetcher=browser_fetcher,
        llm=llm,
        analyst_llm=None if isinstance(llm, ForbiddenLLM) else llm,
        enable_scheduler=False,
        enable_self_healing=enable_self_healing,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000", trust_env=False
        ) as client:
            headers = {
                "Origin": "http://127.0.0.1:8000",
                "Content-Type": "application/json",
            }
            yield app, client, headers


async def _wait_for_condition(
    predicate: Callable[[], Any],
    *,
    timeout_s: float = 45.0,
    poll_s: float = 0.2,
) -> Any:
    deadline = asyncio.get_running_loop().time() + timeout_s
    last: Any = None
    while asyncio.get_running_loop().time() < deadline:
        last = await predicate()
        if last:
            return last
        await asyncio.sleep(poll_s)
    raise AssertionError(f"Timed out after {timeout_s}s waiting for condition; last={last!r}")


class _FakeRenderedBrowserFetcher:
    """Deterministic non-Docker BrowserFetcher twin for CI Backend ``@pytest.mark.fixture``."""

    def __init__(self, srv: FixtureServerHandle) -> None:
        self._srv = srv
        self.calls: int = 0

    async def reap_orphans(self) -> int:
        return 0

    async def check_health_status(self, *, force: bool = False) -> BrowserHealthInfo:
        return BrowserHealthInfo(
            available=True, sandbox_mode="sandboxed", image_id="sha256:" + "a" * 64
        )

    def get_cached_health_status(self) -> BrowserHealthInfo:
        return BrowserHealthInfo(
            available=True, sandbox_mode="sandboxed", image_id="sha256:" + "a" * 64
        )

    async def fetch_plan(
        self, plan: FetchPlan, *, secret_headers: Any = None
    ) -> list[FetchedDocument]:
        self.calls += 1
        rendered_html = render_fixture_html("v1").encode("utf-8")
        async with httpx.AsyncClient(trust_env=False) as client:
            api_resp = await client.get(f"{self._srv.base_url}/api/spa-announcements")
            xhr_bytes = api_resp.content
        xhr = FetchedXHR(
            url=f"{self._srv.base_url}/api/spa-announcements",
            method="GET",
            status_code=200,
            content_type="application/json",
            raw_bytes=xhr_bytes,
            body_sha256=hashlib.sha256(xhr_bytes).hexdigest(),
        )
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=rendered_html,
                sha256=hashlib.sha256(rendered_html).hexdigest(),
                captured_xhr=(xhr,),
            )
        ]

    async def aclose(self) -> None:
        return None


# =============================================================================
# 1. @pytest.mark.fixture — Non-Docker Twin (CI Backend `pytest -m fixture`)
# =============================================================================


@pytest.mark.fixture
async def test_l4_fixture_pdf_and_static_to_spa_self_healing_twin(tmp_path: Path) -> None:
    """Non-Docker L4 twin: pure-Python PDF v1->v2 diff + v3_spa_migration self-healing."""
    db_path = tmp_path / "m4b_fixture.db"
    snap_dir = tmp_path / "snapshots"
    store = SnapshotStore(snap_dir)
    runner = LocalTestRunner(
        registry={
            _PDF_EXTRACTOR_CODE: _local_pdf_text_extractor,
            _HTML_CARD_EXTRACTOR_CODE: _local_html_card_extractor,
        },
        reader_factory=store.open_reader,
    )

    async with start_fixture_server(initial_mode="v1") as srv:
        # Part A: tier="pdf" v1 -> v2 diff at $0.00 (ForbiddenLLM)
        await _seed_source(
            db_path,
            source_id="src_pdf_fix",
            name="PDF Bulletin",
            seed_url=f"{srv.base_url}/announcements.pdf",
            tier="pdf",
            code=_PDF_EXTRACTOR_CODE,
            schema=_PDF_SCHEMA,
        )
        fake_browser = _FakeRenderedBrowserFetcher(srv)
        async with _open_asgi_app(
            db_path=db_path,
            snapshot_dir=snap_dir,
            fixture_port=srv.port,
            sandbox_runner=runner,
            browser_fetcher=fake_browser,
            llm=ForbiddenLLM(),
            enable_self_healing=False,
        ) as (_, client, headers):
            health = HealthResponse.model_validate((await client.get("/api/health")).json())
            assert health.browser_available is True
            assert health.browser_sandbox_mode == "sandboxed"

            r1 = RunTriggerResponse.model_validate(
                (await client.post("/api/sources/src_pdf_fix/run", headers=headers, json={})).json()
            )
            assert (r1.status, r1.records_extracted) == ("ok", 6)

            await _set_fixture_mode(srv, "v2")
            r2 = RunTriggerResponse.model_validate(
                (await client.post("/api/sources/src_pdf_fix/run", headers=headers, json={})).json()
            )
            assert (r2.status, r2.records_extracted, r2.changes_detected) == ("ok", 6, 3)
            active = RecordsListResponse.model_validate(
                (await client.get("/api/sources/src_pdf_fix/records?status=active")).json()
            )
            assert sorted(rec.record_key for rec in active.records) == _V2_ACTIVE_KEYS
            gone = RecordsListResponse.model_validate(
                (await client.get("/api/sources/src_pdf_fix/records?status=gone")).json()
            )
            assert [rec.record_key for rec in gone.records] == ["SCH-2026-06"]
            assert fake_browser.calls == 0

        # Part B: static -> v3_spa_migration self-healing via update_fetch_plan(tier="browser")
        await _seed_source(
            db_path,
            source_id="src_spa_heal_fix",
            name="Static->SPA Portal",
            seed_url=f"{srv.base_url}/announcements",
            tier="static_http",
            code=_HTML_CARD_EXTRACTOR_CODE,
            schema=_SCHEMA,
        )
        router, _ = _make_router_with_role_steps(
            {
                "canary": [
                    _json_step(
                        HealthCanaryVerdict(
                            items_present=False,
                            estimated_item_count=0,
                            sample_evidence=[],
                            reason="Unrendered client-side SPA loading shell",
                            requires_javascript=True,
                        )
                    ),
                    _json_step(CanaryExtractionResponse(records=_v1_canary_records(srv.base_url))),
                ],
                "repairer": [
                    _json_step(
                        RepairActionEnvelope(
                            action=RepairProposePatchAction(
                                patch=SourceSpecPatch(
                                    summary="Upgrade fetch_plan to browser tier for SPA migration",
                                    operations=[
                                        UpdateFetchPlanOp(
                                            fetch_plan=FetchPlan(
                                                seed_urls=[f"{srv.base_url}/announcements"],
                                                tier="browser",
                                            )
                                        )
                                    ],
                                )
                            )
                        )
                    )
                ],
            }
        )
        async with _open_asgi_app(
            db_path=db_path,
            snapshot_dir=snap_dir,
            fixture_port=srv.port,
            sandbox_runner=runner,
            browser_fetcher=fake_browser,
            llm=router,
            enable_self_healing=True,
        ) as (_, client, headers):
            await _set_fixture_mode(srv, "v1")
            b1 = RunTriggerResponse.model_validate(
                (
                    await client.post("/api/sources/src_spa_heal_fix/run", headers=headers, json={})
                ).json()
            )
            assert (b1.status, b1.records_extracted) == ("ok", 6)

            await _set_fixture_mode(srv, "v3_spa_migration")
            broken = RunTriggerResponse.model_validate(
                (
                    await client.post("/api/sources/src_spa_heal_fix/run", headers=headers, json={})
                ).json()
            )
            assert broken.health_state == "confirmed_drift"

            async def _is_probation() -> SourceDetailDTO | None:
                d = SourceDetailDTO.model_validate(
                    (await client.get("/api/sources/src_spa_heal_fix")).json()
                )
                return d if d.health_state == "probation" else None

            repaired = await _wait_for_condition(_is_probation, timeout_s=15.0)
            assert repaired.active_spec_version == 2
            assert repaired.fetch_tier == "browser"

            live = RunTriggerResponse.model_validate(
                (
                    await client.post("/api/sources/src_spa_heal_fix/run", headers=headers, json={})
                ).json()
            )
            assert live.status == "ok"
            assert live.health_state == "healthy"
            assert live.records_extracted == 6
            assert fake_browser.calls >= 2


# =============================================================================
# 2. @pytest.mark.docker — Real-Docker L4 Suite (CI L3 Docker Security)
# =============================================================================


@pytest.mark.docker
async def test_l4_docker_pdf_v1_to_v2_diff_zero_host_pdf_parsing(tmp_path: Path) -> None:
    """L4 Docker 1: End-to-end tier='pdf' v1 -> v2 diff inside real faren-sandbox, $0.00 LLM."""
    sandbox_image_id = await _resolve_image_id("faren-sandbox:latest")
    db_path = tmp_path / "l4_pdf.db"
    snap_dir = tmp_path / "snapshots"
    store = SnapshotStore(snap_dir)
    sb_cfg = DockerSandboxConfig(
        run_base_dir=tmp_path / "sb_runs",
        expected_image_id=sandbox_image_id,
    )
    sandbox_runner = DockerSandboxRunner(sb_cfg, store.open_reader)

    async with start_fixture_server(initial_mode="v1") as srv:
        await _seed_source(
            db_path,
            source_id="src_pdf_docker",
            name="PDF Bulletin Docker",
            seed_url=f"{srv.base_url}/announcements.pdf",
            tier="pdf",
            code=_PDF_EXTRACTOR_CODE,
            schema=_PDF_SCHEMA,
        )
        async with _open_asgi_app(
            db_path=db_path,
            snapshot_dir=snap_dir,
            fixture_port=srv.port,
            sandbox_runner=sandbox_runner,
            browser_fetcher=None,
            llm=ForbiddenLLM(),
            enable_self_healing=False,
        ) as (_, client, headers):
            r1 = RunTriggerResponse.model_validate(
                (
                    await client.post("/api/sources/src_pdf_docker/run", headers=headers, json={})
                ).json()
            )
            assert (r1.status, r1.records_extracted, r1.health_state) == ("ok", 6, "healthy")

            detail = SourceDetailDTO.model_validate(
                (await client.get("/api/sources/src_pdf_docker")).json()
            )
            assert detail.fetch_tier == "pdf"
            assert detail.active_record_count == 6

            await _set_fixture_mode(srv, "v2")
            r2 = RunTriggerResponse.model_validate(
                (
                    await client.post("/api/sources/src_pdf_docker/run", headers=headers, json={})
                ).json()
            )
            assert (r2.status, r2.records_extracted, r2.changes_detected) == ("ok", 6, 3)

            active = RecordsListResponse.model_validate(
                (await client.get("/api/sources/src_pdf_docker/records?status=active")).json()
            )
            assert sorted(rec.record_key for rec in active.records) == _V2_ACTIVE_KEYS
            by_key = {rec.record_key: rec.data for rec in active.records}
            assert by_key["SCH-2026-02"]["stipend"] == 1850
            assert by_key["SCH-2026-04"]["deadline"] == "2026-12-01"
            assert by_key["SCH-2026-07"]["title"] == "Quantum Networking Fellowship"

    await _assert_zero_orphan_containers(sandbox_instance_id=sb_cfg.instance_id)


@pytest.mark.docker
async def test_l4_docker_browser_spa_xhr_capture_and_v1_to_v2_diff(tmp_path: Path) -> None:
    """L4 Docker 2: Real faren-browser SPA render + XHR capture + real faren-sandbox v1->v2 diff."""
    sandbox_image_id = await _resolve_image_id("faren-sandbox:latest")
    browser_image_id = await _resolve_image_id("faren-browser:latest")
    allow_no_sandbox = parse_allow_no_sandbox_env()

    db_path = tmp_path / "l4_spa.db"
    snap_dir = tmp_path / "snapshots"
    store = SnapshotStore(snap_dir)
    sb_cfg = DockerSandboxConfig(
        run_base_dir=tmp_path / "sb_runs",
        expected_image_id=sandbox_image_id,
    )
    sandbox_runner = DockerSandboxRunner(sb_cfg, store.open_reader)

    async with start_fixture_server(initial_mode="v1") as srv:
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", srv.port)}))
        br_cfg = BrowserRunnerConfig(
            run_base_dir=tmp_path / "br_runs",
            expected_image_id=browser_image_id,
            allow_no_sandbox=allow_no_sandbox,
        )
        browser_fetcher = BrowserFetcher(config=br_cfg, policy=policy)

        await _seed_source(
            db_path,
            source_id="src_spa_docker",
            name="SPA Announcements Docker",
            seed_url=f"{srv.base_url}/spa-announcements",
            tier="browser",
            code=_HTML_CARD_EXTRACTOR_CODE,
            schema=_SCHEMA,
        )
        async with _open_asgi_app(
            db_path=db_path,
            snapshot_dir=snap_dir,
            fixture_port=srv.port,
            sandbox_runner=sandbox_runner,
            browser_fetcher=browser_fetcher,
            llm=ForbiddenLLM(),
            enable_self_healing=False,
        ) as (_, client, headers):
            health = HealthResponse.model_validate((await client.get("/api/health")).json())
            assert health.browser_available is True
            expected_mode = "no_sandbox_fallback" if allow_no_sandbox else "sandboxed"
            assert health.browser_sandbox_mode == expected_mode

            r1 = RunTriggerResponse.model_validate(
                (
                    await client.post("/api/sources/src_spa_docker/run", headers=headers, json={})
                ).json()
            )
            assert (r1.status, r1.records_extracted) == ("ok", 6)

            # Confirm captured_xhr JSON was persisted atomically alongside doc_000.bin!
            xhr_files = list(snap_dir.rglob("doc_000_xhr_000.bin"))
            assert len(xhr_files) >= 1
            assert b"SCH-2026-01" in xhr_files[0].read_bytes()

            await _set_fixture_mode(srv, "v2")
            r2 = RunTriggerResponse.model_validate(
                (
                    await client.post("/api/sources/src_spa_docker/run", headers=headers, json={})
                ).json()
            )
            assert (r2.status, r2.records_extracted, r2.changes_detected) == ("ok", 6, 3)

            active = RecordsListResponse.model_validate(
                (await client.get("/api/sources/src_spa_docker/records?status=active")).json()
            )
            assert sorted(rec.record_key for rec in active.records) == _V2_ACTIVE_KEYS

    await _assert_zero_orphan_containers(
        browser_instance_id=br_cfg.instance_id,
        sandbox_instance_id=sb_cfg.instance_id,
    )


@pytest.mark.docker
async def test_l4_docker_tier3_to_tier1_verbatim_xhr_promotion_zero_cost_steady_state(
    tmp_path: Path,
) -> None:
    """L4 Docker 3: Browser Explore -> verbatim GET XHR promotion -> $0 HTTP JSON steady state."""
    sandbox_image_id = await _resolve_image_id("faren-sandbox:latest")
    browser_image_id = await _resolve_image_id("faren-browser:latest")
    allow_no_sandbox = parse_allow_no_sandbox_env()

    db_path = tmp_path / "l4_xhr_promote.db"
    snap_dir = tmp_path / "snapshots"
    store = SnapshotStore(snap_dir)
    sb_cfg = DockerSandboxConfig(
        run_base_dir=tmp_path / "sb_runs",
        expected_image_id=sandbox_image_id,
    )
    sandbox_runner = DockerSandboxRunner(sb_cfg, store.open_reader)

    async with start_fixture_server(initial_mode="v1") as srv:
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", srv.port)}))
        br_cfg = BrowserRunnerConfig(
            run_base_dir=tmp_path / "br_runs",
            expected_image_id=browser_image_id,
            allow_no_sandbox=allow_no_sandbox,
        )
        browser_fetcher = BrowserFetcher(config=br_cfg, policy=policy)
        promoted_url = f"{srv.base_url}/api/spa-announcements"

        router, _ = _make_router_with_role_steps(
            {
                "explorer": [
                    _json_step(
                        ExplorerActionEnvelope(
                            ProposeSpecAction(
                                record_schema=_SCHEMA,
                                record_key=["id"],
                                expectations=Expectations(min_records=4),
                                extractor_code=_JSON_API_EXTRACTOR_CODE,
                                summary="Promoted SPA to direct JSON API endpoint.",
                                promoted_xhr_url=promoted_url,
                            )
                        )
                    ),
                    _json_step(
                        ExplorerActionEnvelope(
                            FinishAction(reason="Verified direct HTTP JSON extraction cleanly.")
                        )
                    ),
                ],
                "canary": [
                    _json_step(CanaryExtractionResponse(records=_v1_canary_records(srv.base_url))),
                ],
            }
        )

        source_id = ""
        async with _open_asgi_app(
            db_path=db_path,
            snapshot_dir=snap_dir,
            fixture_port=srv.port,
            sandbox_runner=sandbox_runner,
            browser_fetcher=browser_fetcher,
            llm=router,
            enable_self_healing=False,
        ) as (_, client, headers):
            start_resp = await client.post(
                "/api/sources/explore",
                headers=headers,
                json={
                    "name": "SPA Promoted to API",
                    "seed_url": f"{srv.base_url}/spa-announcements",
                    "goal": "Track scholarship announcements",
                    "fetch_tier": "browser",
                },
            )
            assert start_resp.status_code == 202, start_resp.text
            started = ExploreStartResponse.model_validate(start_resp.json())
            source_id = started.source.source_id

            async def _awaiting() -> ExploreSessionDTO | None:
                resp = await client.get(f"/api/sources/{source_id}/explore-session")
                sess = ExploreSessionDTO.model_validate(resp.json())
                if sess.state == "failed":
                    raise AssertionError(f"Explore failed: {sess.failure_reason}")
                return sess if sess.state == "awaiting_approval" else None

            session = await _wait_for_condition(_awaiting, timeout_s=60.0)
            assert session.candidate_spec is not None
            assert session.candidate_spec.fetch_tier == "static_http"
            assert session.candidate_spec.domain_changed is False
            assert session.candidate_spec.candidate_seed_url == promoted_url
            assert session.preview_record_count == 6

            approve_resp = await client.post(
                f"/api/explore-sessions/{session.session_id}/approve",
                headers=headers,
                json={},
            )
            assert approve_resp.status_code == 200, approve_resp.text
            approved = ExploreApproveResponse.model_validate(approve_resp.json())
            assert approved.source.fetch_tier == "static_http"

        # Mark source scripted in SQLite, then restart with ForbiddenLLM AND browser_fetcher=None!
        # Proves steady-state checks use ZERO browser container and ZERO LLM ($0.00)!
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "UPDATE sources SET graduation_state = 'scripted', probation_verified_runs = 2 "
                "WHERE source_id = ?",
                (source_id,),
            )
            conn.commit()

        async with _open_asgi_app(
            db_path=db_path,
            snapshot_dir=snap_dir,
            fixture_port=srv.port,
            sandbox_runner=sandbox_runner,
            browser_fetcher=None,
            llm=ForbiddenLLM(),
            enable_self_healing=False,
        ) as (_, client, headers):
            r1 = RunTriggerResponse.model_validate(
                (
                    await client.post(f"/api/sources/{source_id}/run", headers=headers, json={})
                ).json()
            )
            assert (r1.status, r1.records_extracted) == ("ok", 6)

            await _set_fixture_mode(srv, "v2")
            r2 = RunTriggerResponse.model_validate(
                (
                    await client.post(f"/api/sources/{source_id}/run", headers=headers, json={})
                ).json()
            )
            assert (r2.status, r2.records_extracted, r2.changes_detected) == ("ok", 6, 3)
            active = RecordsListResponse.model_validate(
                (await client.get(f"/api/sources/{source_id}/records?status=active")).json()
            )
            assert sorted(rec.record_key for rec in active.records) == _V2_ACTIVE_KEYS

    await _assert_zero_orphan_containers(
        browser_instance_id=br_cfg.instance_id,
        sandbox_instance_id=sb_cfg.instance_id,
    )


@pytest.mark.docker
async def test_l4_docker_static_to_spa_migration_self_heals_via_browser_upgrade(
    tmp_path: Path,
) -> None:
    """L4 Docker 4: static_http -> v3_spa_migration -> Repairer browser upgrade -> healthy."""
    sandbox_image_id = await _resolve_image_id("faren-sandbox:latest")
    browser_image_id = await _resolve_image_id("faren-browser:latest")
    allow_no_sandbox = parse_allow_no_sandbox_env()

    db_path = tmp_path / "l4_spa_heal.db"
    snap_dir = tmp_path / "snapshots"
    store = SnapshotStore(snap_dir)
    sb_cfg = DockerSandboxConfig(
        run_base_dir=tmp_path / "sb_runs",
        expected_image_id=sandbox_image_id,
    )
    sandbox_runner = DockerSandboxRunner(sb_cfg, store.open_reader)

    async with start_fixture_server(initial_mode="v1") as srv:
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", srv.port)}))
        br_cfg = BrowserRunnerConfig(
            run_base_dir=tmp_path / "br_runs",
            expected_image_id=browser_image_id,
            allow_no_sandbox=allow_no_sandbox,
        )
        browser_fetcher = BrowserFetcher(config=br_cfg, policy=policy)
        source_id = "src_static_to_spa"
        seed_url = f"{srv.base_url}/announcements"

        await _seed_source(
            db_path,
            source_id=source_id,
            name="Static->SPA Self-Heal Docker",
            seed_url=seed_url,
            tier="static_http",
            code=_HTML_CARD_EXTRACTOR_CODE,
            schema=_SCHEMA,
        )
        router, _ = _make_router_with_role_steps(
            {
                "canary": [
                    _json_step(
                        HealthCanaryVerdict(
                            items_present=False,
                            estimated_item_count=0,
                            sample_evidence=[],
                            reason="Static HTML is an unrendered JS SPA loading shell",
                            requires_javascript=True,
                        )
                    ),
                    _json_step(CanaryExtractionResponse(records=_v1_canary_records(srv.base_url))),
                ],
                "repairer": [
                    _json_step(
                        RepairActionEnvelope(
                            action=RepairProposePatchAction(
                                patch=SourceSpecPatch(
                                    summary="Upgrade fetch_plan to browser tier for SPA",
                                    operations=[
                                        UpdateFetchPlanOp(
                                            fetch_plan=FetchPlan(
                                                seed_urls=[seed_url],
                                                tier="browser",
                                            )
                                        )
                                    ],
                                )
                            )
                        )
                    )
                ],
            }
        )

        async with _open_asgi_app(
            db_path=db_path,
            snapshot_dir=snap_dir,
            fixture_port=srv.port,
            sandbox_runner=sandbox_runner,
            browser_fetcher=browser_fetcher,
            llm=router,
            enable_self_healing=True,
        ) as (_, client, headers):
            # 1. Healthy static_http baseline
            b1 = RunTriggerResponse.model_validate(
                (
                    await client.post(f"/api/sources/{source_id}/run", headers=headers, json={})
                ).json()
            )
            assert (b1.status, b1.records_extracted, b1.health_state) == ("ok", 6, "healthy")

            # 2. Site migrates /announcements to client-side JS SPA shell (v3_spa_migration)
            await _set_fixture_mode(srv, "v3_spa_migration")
            drift = RunTriggerResponse.model_validate(
                (
                    await client.post(f"/api/sources/{source_id}/run", headers=headers, json={})
                ).json()
            )
            assert drift.health_state == "confirmed_drift"

            # 3. Repairer runs real faren-browser disk-only shadow re-fetch -> v2 probation!
            async def _repaired() -> SourceDetailDTO | None:
                d = SourceDetailDTO.model_validate(
                    (await client.get(f"/api/sources/{source_id}")).json()
                )
                if d.health_state == "needs_attention":
                    raise AssertionError(f"Repair failed unexpectedly: {d.latest_repair_attempt}")
                return d if d.health_state == "probation" else None

            repaired_detail = await _wait_for_condition(_repaired, timeout_s=90.0)
            assert repaired_detail.active_spec_version == 2
            assert repaired_detail.fetch_tier == "browser"
            assert repaired_detail.latest_repair_attempt is not None
            assert repaired_detail.latest_repair_attempt.status == "succeeded"

            # 4. Next live check executes through real faren-browser -> Probation Canary -> healthy!
            live = RunTriggerResponse.model_validate(
                (
                    await client.post(f"/api/sources/{source_id}/run", headers=headers, json={})
                ).json()
            )
            assert live.status == "ok"
            assert live.records_extracted == 6
            assert live.health_state == "healthy"
            assert live.is_stale is False

            # Confirm active records intact & v2 spec authored by repair
            active = RecordsListResponse.model_validate(
                (await client.get(f"/api/sources/{source_id}/records?status=active")).json()
            )
            assert sorted(rec.record_key for rec in active.records) == _V1_KEYS

    await _assert_zero_orphan_containers(
        browser_instance_id=br_cfg.instance_id,
        sandbox_instance_id=sb_cfg.instance_id,
    )
