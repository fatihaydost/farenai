"""L1/L2 tests for M4b Task 7c: Repairer update_fetch_plan, shadow bundles & orchestrator."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from faren.agent.repairer import (
    MAX_REPAIR_SHADOW_FETCHES_PER_ATTEMPT,
    RepairActionEnvelope,
    RepairerAgent,
    RepairerService,
    RepairGiveUpAction,
    RepairProposePatchAction,
)
from faren.api.sse import EventBus
from faren.fetch.http_fetcher import FetchedDocument, FetchError
from faren.fetch.snapshot_store import SnapshotStore
from faren.llm.models import LLMChainExhaustedError, RoleName, RouterResult
from faren.records.models import Expectations, FieldDef, Record, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunResult
from faren.sources.locks import SourceLockRegistry
from faren.sources.models import (
    BrowserAction,
    ExtractorCode,
    FetchPlan,
    SourceSpec,
)
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.sources.patch import (
    ReplaceExtractorCodeOp,
    SourceSpecPatch,
    UpdateFetchPlanOp,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    RecordRepository,
    RunRepository,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)


@pytest.fixture(autouse=True)
def _pages_without_a_reading(unreadable_pages: None) -> None:
    """These tests cover sources the model cannot read (PDF, JSON, paged): stored records decide."""


T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)

_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="id", type="str", required=True),
        FieldDef(name="title", type="str", required=True),
    ]
)

_OLD_STATIC_EXTRACTOR = """from bs4 import BeautifulSoup


def extract(reader, log):
    soup = BeautifulSoup(reader.read_text(reader.bundle.documents[0]), "html.parser")
    return [
        {"id": li["data-id"], "title": li.get_text(strip=True)}
        for li in soup.select("ul.old li")
    ]
"""

_NEW_SPA_EXTRACTOR = """from bs4 import BeautifulSoup


def extract(reader, log):
    soup = BeautifulSoup(reader.read_text(reader.bundle.documents[0]), "html.parser")
    return [
        {"id": div["data-id"], "title": div.get_text(strip=True)}
        for div in soup.select("div.spa-item")
    ]
"""


class _ScriptedRepairLLM:
    def __init__(self, actions: Sequence[Any]) -> None:
        self._actions = list(actions)
        self.calls: list[list[dict[str, str]]] = []

    async def complete_structured(
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[Any],
        budget_key: str,
        **kwargs: Any,
    ) -> RouterResult[Any]:
        del kwargs
        if role == "explorer":  # the regeneration step has its own tests
            raise LLMChainExhaustedError("explorer", [])
        self.calls.append([dict(m) for m in messages])
        action = self._actions.pop(0)
        parsed = response_model.model_validate(RepairActionEnvelope(action=action))
        return RouterResult(
            role=role,
            budget_key=budget_key,
            provider="fake",
            parsed=parsed,
            target_name="fake-repairer",
            model="fake/repairer:free",
            prompt_tokens=120,
            completion_tokens=60,
            total_tokens=180,
            attempts=[],
            total_latency_ms=10.0,
        )


class _RecordingFetcher:
    def __init__(self, docs_or_error: list[FetchedDocument] | FetchError) -> None:
        self._docs_or_error = docs_or_error
        self.calls: list[FetchPlan] = []

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        if isinstance(self._docs_or_error, FetchError):
            raise self._docs_or_error
        return list(self._docs_or_error)


class _SimpleHTMLSandboxRunner:
    """Deterministic sandbox stub evaluating simple BeautifulSoup parsing from SnapshotStore."""

    def __init__(self, store: SnapshotStore) -> None:
        self._store = store
        self.requests: list[SandboxRequest] = []

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        reader = self._store.open_reader(request.snapshot)
        raw_html = reader.read_text(request.snapshot.documents[0])
        assert isinstance(request.extractor, ExtractorCode)
        if "div.spa-item" in request.extractor.source and "spa-item" in raw_html:
            records = [
                {"id": "A1", "title": "Grant One"},
                {"id": "A2", "title": "Grant Two"},
                {"id": "A3", "title": "Grant Three"},
            ]
        elif "ul.old" in request.extractor.source and "old" in raw_html:
            records = [
                {"id": "A1", "title": "Grant One"},
                {"id": "A2", "title": "Grant Two"},
                {"id": "A3", "title": "Grant Three"},
            ]
        else:
            records = []
        return SandboxRunResult(
            status="ok",
            records=records,
            logs=[],
            exit_code=0,
            duration_s=0.02,
        )


async def _seed_broken_static_source(
    db: Database,
    store: SnapshotStore,
    *,
    source_id: str = "src_spa_mig",
    seed_url: str = "https://grants.example.org/announcements",
    secret_header_refs: dict[str, str] | None = None,
) -> tuple[SourceSpec, str]:
    spec = SourceSpec(
        version=1,
        fetch_plan=FetchPlan(
            seed_urls=[seed_url],
            tier="static_http",
            secret_header_refs=secret_header_refs or {},
        ),
        record_schema=_SCHEMA,
        record_key=["id"],
        expectations=Expectations(min_records=2),
        extractor=ExtractorCode(source=_OLD_STATIC_EXTRACTOR),
        author="explore",
    )
    broken_html = b"<html><body><div id='spa-root'>Loading...</div></body></html>"
    broken_bundle = store.save_bundle(
        source_id,
        [
            FetchedDocument(
                url=seed_url,
                status_code=200,
                content_type="text/html",
                raw_bytes=broken_html,
                sha256=hashlib.sha256(broken_html).hexdigest(),
            )
        ],
        fetched_at=T0,
    )

    def _seed(conn: Any) -> None:
        SourceRepository.insert(
            conn,
            SourceRow(
                source_id=source_id,
                name="Grants",
                seed_url=seed_url,
                active_spec_version=1,
                graduation_state="scripted",
                health_state="confirmed_drift",
                baseline_established=True,
                schema_locked=True,
                schedule_enabled=True,
                schedule_interval_s=3600,
                created_at=T0,
                updated_at=T0,
            ),
        )
        SourceSpecRepository.insert(conn, source_id, spec, created_at=T0)
        SnapshotRepository.insert(conn, broken_bundle, pinned=False)
        RecordRepository.upsert_many(
            conn,
            source_id,
            [
                Record(
                    record_key=rec_id,
                    data={"id": rec_id, "title": title},
                    status="active",
                    first_seen=T0,
                    last_seen=T0,
                )
                for rec_id, title in [
                    ("A1", "Grant One"),
                    ("A2", "Grant Two"),
                    ("A3", "Grant Three"),
                ]
            ],
        )

    await db.run(_seed)
    return spec, broken_bundle.bundle_id


async def test_repairer_upgrades_static_to_browser_via_update_fetch_plan_and_disk_only_shadow_bundle(  # noqa: E501
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "rep_upgrade.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        seed_url = "https://grants.example.org/announcements"
        _, broken_bundle_id = await _seed_broken_static_source(db, store, seed_url=seed_url)

        rendered_html = (
            b"<html><body>"
            b"<div class='spa-item' data-id='A1'>Grant One</div>"
            b"<div class='spa-item' data-id='A2'>Grant Two</div>"
            b"<div class='spa-item' data-id='A3'>Grant Three</div>"
            b"</body></html>"
        )
        fetcher = _RecordingFetcher(
            [
                FetchedDocument(
                    url=seed_url,
                    status_code=200,
                    content_type="text/html",
                    raw_bytes=rendered_html,
                    sha256=hashlib.sha256(rendered_html).hexdigest(),
                )
            ]
        )
        sandbox = _SimpleHTMLSandboxRunner(store)
        llm = _ScriptedRepairLLM(
            [
                RepairProposePatchAction(
                    patch=SourceSpecPatch(
                        summary="Switch to browser tier for SPA shell",
                        operations=[
                            UpdateFetchPlanOp(
                                fetch_plan=FetchPlan(
                                    seed_urls=[seed_url],
                                    tier="browser",
                                    actions=[
                                        BrowserAction(action="wait_for", selector="div.spa-item")
                                    ],
                                )
                            ),
                            ReplaceExtractorCodeOp(code=_NEW_SPA_EXTRACTOR),
                        ],
                    )
                )
            ]
        )

        service = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            fetcher=fetcher,
            llm=llm,
            lock_registry=SourceLockRegistry(),
            now_fn=lambda: T0,
        )
        assert service.enqueue_repair(
            source_id="src_spa_mig",
            from_spec_version=1,
            broken_bundle_id=broken_bundle_id,
            trigger_reason="empty_drift",
        )
        await service.wait_idle(timeout_s=10.0)

        # Verify v2 committed with tier="browser" and shadow snapshot persisted ONLY at commit!
        def _inspect(conn: Any) -> tuple[SourceRow | None, SourceSpec | None, list[Any]]:
            src = SourceRepository.get(conn, "src_spa_mig")
            spec_v2 = SourceSpecRepository.get(conn, "src_spa_mig", 2)
            snaps = SnapshotRepository.list_for_source(conn, "src_spa_mig")
            return src, spec_v2, snaps

        src_after, spec_v2, snaps = await db.run(_inspect)
        assert src_after is not None
        assert src_after.active_spec_version == 2
        assert src_after.health_state == "probation"
        assert src_after.graduation_state == "probation"
        assert spec_v2 is not None
        assert spec_v2.fetch_plan.tier == "browser"
        assert len(fetcher.calls) == 1
        assert fetcher.calls[0].tier == "browser"
        assert len(snaps) == 2  # original broken bundle + committed shadow bundle
        assert store.ephemeral_pinned_bundle_ids() == frozenset()
    finally:
        await db.close()


async def test_repairer_rejected_shadow_bundle_never_appears_in_snapshots_table_or_manual_repair(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "rep_reject.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        seed_url = "https://grants.example.org/announcements"
        _, broken_bundle_id = await _seed_broken_static_source(db, store, seed_url=seed_url)

        # Browser returns an empty page so shadow evaluation REJECTS the patch.
        empty_rendered = b"<html><body><div id='empty'>Nothing</div></body></html>"
        fetcher = _RecordingFetcher(
            [
                FetchedDocument(
                    url=seed_url,
                    status_code=200,
                    content_type="text/html",
                    raw_bytes=empty_rendered,
                    sha256=hashlib.sha256(empty_rendered).hexdigest(),
                )
            ]
        )
        sandbox = _SimpleHTMLSandboxRunner(store)
        llm = _ScriptedRepairLLM(
            [
                # Attempt 1: proposes browser tier, shadow fails -> give up
                RepairProposePatchAction(
                    patch=SourceSpecPatch(
                        summary="Try browser tier",
                        operations=[
                            UpdateFetchPlanOp(
                                fetch_plan=FetchPlan(seed_urls=[seed_url], tier="browser")
                            ),
                            ReplaceExtractorCodeOp(code=_NEW_SPA_EXTRACTOR),
                        ],
                    )
                ),
                RepairGiveUpAction(reason="Still empty after browser render"),
                # Attempt 2: give up immediately
                RepairGiveUpAction(reason="Cannot repair"),
            ]
        )
        service = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            fetcher=fetcher,
            llm=llm,
            lock_registry=SourceLockRegistry(),
            now_fn=lambda: T0,
        )
        assert service.enqueue_repair(
            source_id="src_spa_mig",
            from_spec_version=1,
            broken_bundle_id=broken_bundle_id,
            trigger_reason="empty_drift",
        )
        await service.wait_idle(timeout_s=10.0)

        # C7 invariant: snapshots table has ONLY the original broken bundle; disk has ONLY it too!
        snaps = await db.run(lambda conn: SnapshotRepository.list_for_source(conn, "src_spa_mig"))
        assert [s.bundle_id for s in snaps] == [broken_bundle_id]
        on_disk = sorted(p.name for p in (tmp_path / "snapshots" / "src_spa_mig").iterdir())
        assert on_disk == [broken_bundle_id]
        assert store.ephemeral_pinned_bundle_ids() == frozenset()
    finally:
        await db.close()


async def test_repairer_caps_shadow_refetches_at_2_per_attempt_and_blocks_secret_or_cross_domain_plan(  # noqa: E501
    tmp_path: Path,
) -> None:
    assert MAX_REPAIR_SHADOW_FETCHES_PER_ATTEMPT == 2
    store = SnapshotStore(tmp_path / "snapshots")
    seed_url = "https://grants.example.org/announcements"
    broken_html = b"<html><body>empty</body></html>"
    broken_bundle = store.save_bundle(
        "src_cap",
        [
            FetchedDocument(
                url=seed_url,
                status_code=200,
                content_type="text/html",
                raw_bytes=broken_html,
                sha256=hashlib.sha256(broken_html).hexdigest(),
            )
        ],
        fetched_at=T0,
    )
    reader = store.open_reader(broken_bundle)
    fetcher = _RecordingFetcher(
        [
            FetchedDocument(
                url=seed_url,
                status_code=200,
                content_type="text/html",
                raw_bytes=b"<html><body>still empty</body></html>",
                sha256=hashlib.sha256(b"<html><body>still empty</body></html>").hexdigest(),
            )
        ]
    )
    sandbox = _SimpleHTMLSandboxRunner(store)

    # 1. Non-secret source: 3 distinct same-host update_fetch_plan proposals + 1 cross-domain.
    spec = SourceSpec(
        version=1,
        fetch_plan=FetchPlan(seed_urls=[seed_url], tier="static_http"),
        record_schema=_SCHEMA,
        record_key=["id"],
        expectations=Expectations(min_records=2),
        extractor=ExtractorCode(source=_OLD_STATIC_EXTRACTOR),
        author="explore",
    )
    llm = _ScriptedRepairLLM(
        [
            # Turn 1: cross-domain blocked by C1 (0 fetches!)
            RepairProposePatchAction(
                patch=SourceSpecPatch(
                    summary="Cross-domain pivot",
                    operations=[
                        UpdateFetchPlanOp(
                            fetch_plan=FetchPlan(
                                seed_urls=["https://evil.other.org/announcements"],
                                tier="browser",
                            )
                        ),
                    ],
                )
            ),
            # Turn 2: same-host #1 (uses fetch 1/2)
            RepairProposePatchAction(
                patch=SourceSpecPatch(
                    summary="Same-host try 1",
                    operations=[
                        UpdateFetchPlanOp(
                            fetch_plan=FetchPlan(
                                seed_urls=["https://grants.example.org/v1"], tier="browser"
                            )
                        ),
                    ],
                )
            ),
            # Turn 3: same-host #2 (uses fetch 2/2)
            RepairProposePatchAction(
                patch=SourceSpecPatch(
                    summary="Same-host try 2",
                    operations=[
                        UpdateFetchPlanOp(
                            fetch_plan=FetchPlan(
                                seed_urls=["https://grants.example.org/v2"], tier="browser"
                            )
                        ),
                    ],
                )
            ),
            # Turn 4: same-host #3 -> BLOCKED by cap 2/2!
            RepairProposePatchAction(
                patch=SourceSpecPatch(
                    summary="Same-host try 3 exceeds cap",
                    operations=[
                        UpdateFetchPlanOp(
                            fetch_plan=FetchPlan(
                                seed_urls=["https://grants.example.org/v3"], tier="browser"
                            )
                        ),
                    ],
                )
            ),
            RepairGiveUpAction(reason="Hit cap"),
        ]
    )
    agent = RepairerAgent(
        llm=llm,
        sandbox_runner=sandbox,
        fetcher=fetcher,
        snapshot_store=store,
    )
    outcome = await agent.run_attempt(
        source_id="src_cap",
        spec=spec,
        attempt_number=2,
        trigger_reason="empty_drift",
        broken_bundle=broken_bundle,
        broken_reader=reader,
    )
    assert outcome.status != "succeeded"
    assert len(fetcher.calls) == 2
    assert all(p.seed_urls[0].startswith("https://grants.example.org/") for p in fetcher.calls)
    # All rejected shadow bundles cleaned up from disk!
    on_disk = sorted(p.name for p in (tmp_path / "snapshots" / "src_cap").iterdir())
    assert on_disk == [broken_bundle.bundle_id]

    # 2. Secret-header source: C2 blocks update_fetch_plan with ZERO fetches!
    secret_spec = SourceSpec(
        version=1,
        fetch_plan=FetchPlan(
            seed_urls=[seed_url],
            tier="static_http",
            secret_header_refs={"Authorization": "portal_secret"},
        ),
        record_schema=_SCHEMA,
        record_key=["id"],
        expectations=Expectations(min_records=2),
        extractor=ExtractorCode(source=_OLD_STATIC_EXTRACTOR),
        author="explore",
    )
    fetcher_secret = _RecordingFetcher([])
    llm_secret = _ScriptedRepairLLM(
        [
            RepairProposePatchAction(
                patch=SourceSpecPatch(
                    summary="Pivot path on secret source",
                    operations=[
                        UpdateFetchPlanOp(
                            fetch_plan=FetchPlan(
                                seed_urls=["https://grants.example.org/admin"],
                                tier="static_http",
                                secret_header_refs={"Authorization": "portal_secret"},
                            )
                        ),
                    ],
                )
            ),
            RepairGiveUpAction(reason="Blocked by C2"),
        ]
    )
    agent_secret = RepairerAgent(
        llm=llm_secret,
        sandbox_runner=sandbox,
        fetcher=fetcher_secret,
        snapshot_store=store,
    )
    await agent_secret.run_attempt(
        source_id="src_cap",
        spec=secret_spec,
        attempt_number=2,
        trigger_reason="empty_drift",
        broken_bundle=broken_bundle,
        broken_reader=reader,
    )
    assert fetcher_secret.calls == []


async def test_orchestrator_treats_browser_unavailable_like_sandbox_unavailable_no_backoff_no_drift(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "orch_br.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        seed_url = "https://spa.example.org/list"
        spec = SourceSpec(
            version=1,
            fetch_plan=FetchPlan(seed_urls=[seed_url], tier="browser"),
            record_schema=_SCHEMA,
            record_key=["id"],
            expectations=Expectations(min_records=1),
            extractor=ExtractorCode(source=_NEW_SPA_EXTRACTOR),
            author="explore",
        )

        def _seed(conn: Any) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_br",
                    name="SPA Source",
                    seed_url=seed_url,
                    active_spec_version=1,
                    graduation_state="scripted",
                    health_state="healthy",
                    baseline_established=True,
                    schema_locked=True,
                    schedule_enabled=True,
                    schedule_interval_s=3600,
                    consecutive_fetch_errors=0,
                    consecutive_suspect_runs=0,
                    created_at=T0,
                    updated_at=T0,
                ),
            )
            SourceSpecRepository.insert(conn, "src_br", spec, created_at=T0)

        await db.run(_seed)

        fetcher = _RecordingFetcher(
            FetchError(
                code="browser_unavailable",
                url=seed_url,
                message="faren-browser image is not built",
            )
        )
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=_SimpleHTMLSandboxRunner(store),
            event_publisher=EventBus(),
            clock=lambda: T0,
        )

        result = await orchestrator.run_source("src_br")
        assert result.status == "sandbox_unavailable"
        assert result.error_message is not None
        assert result.error_message.startswith("browser_unavailable:")

        src_after = await db.run(lambda conn: SourceRepository.get(conn, "src_br"))
        assert src_after is not None
        # C7/n2 invariants: NO fetch backoff, NO health drift, full 3600s schedule interval!
        assert src_after.consecutive_fetch_errors == 0
        assert src_after.health_state == "healthy"
        assert src_after.consecutive_suspect_runs == 0
        assert src_after.next_run_at == T0 + timedelta(seconds=3600)

        latest_run = await db.run(lambda conn: RunRepository.latest_for_source(conn, "src_br"))
        assert latest_run is not None
        assert latest_run.status == "sandbox_unavailable"
    finally:
        await db.close()
