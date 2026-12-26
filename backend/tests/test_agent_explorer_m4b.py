"""L1/L2 tests for M4b Task 7a: Explorer multi-tier (PDF, Browser, verbatim-GET XHR promotion)."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from faren.agent.explorer import ExplorerAgent
from faren.agent.models import (
    FinishAction,
    InspectAction,
    ProposeSpecAction,
)
from faren.agent.service import ExploreService
from faren.api.sse import EventBus
from faren.fetch.http_fetcher import FetchedDocument, FetchedXHR
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FetchPolicy
from faren.llm.models import RoleName, RouterResult
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunResult, SnapshotReader
from faren.sources.models import FetchPlan, SnapshotBundle
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.db import Database

T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)

_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="id", type="str", required=True),
        FieldDef(name="title", type="str", required=True),
    ]
)

_PDF_EXTRACTOR = """import io
import pdfplumber


def extract(reader, log):
    raw = reader.read_bytes(reader.bundle.documents[0])
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        lines = (pdf.pages[0].extract_text() or "").splitlines()
    return [{"id": f"p{i}", "title": line} for i, line in enumerate(lines, 1) if line.strip()]
"""

_JSON_EXTRACTOR = """import json


def extract(reader, log):
    data = json.loads(reader.read_text(reader.bundle.documents[0]))
    return [{"id": str(item["id"]), "title": str(item["title"])} for item in data["items"]]
"""


class _ScriptedLLM:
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
        self.calls.append([dict(m) for m in messages])
        action = self._actions.pop(0)
        parsed = response_model.model_validate(action)
        return RouterResult(
            role=role,
            budget_key=budget_key,
            provider="fake",
            parsed=parsed,
            target_name="fake-explorer",
            model="fake/explorer:free",
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            attempts=[],
            total_latency_ms=10.0,
        )


class _StubSandboxRunner:
    def __init__(
        self,
        *,
        preview_result: SandboxRunResult | None = None,
        dry_run_records: list[dict[str, Any]] | None = None,
    ) -> None:
        self.requests: list[SandboxRequest] = []
        self._preview_result = preview_result
        self._dry_run_records = dry_run_records or [
            {"id": "1", "title": "Grant Alpha"},
            {"id": "2", "title": "Grant Beta"},
        ]

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        if request.run_id.startswith("pdfprev_"):
            assert self._preview_result is not None
            return self._preview_result
        return SandboxRunResult(
            status="ok",
            records=list(self._dry_run_records),
            logs=[],
            exit_code=0,
            duration_s=0.05,
        )


class _RecordingFetcher:
    def __init__(self, by_url: dict[str, list[FetchedDocument]]) -> None:
        self._by_url = by_url
        self.calls: list[FetchPlan] = []

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        return list(self._by_url[plan.seed_urls[0]])


_DEFAULT_XHR_BODY: bytes = (
    b'{"items":[{"id":"1","title":"Grant Alpha"},{"id":"2","title":"Grant Beta"}]}'
)


def _browser_bundle_and_reader(
    tmp_path: Path,
    *,
    seed_url: str,
    xhr_url: str,
    xhr_method: str = "GET",
    xhr_body: bytes = _DEFAULT_XHR_BODY,
) -> tuple[SnapshotStore, SnapshotBundle, SnapshotReader]:
    store = SnapshotStore(tmp_path / "snapshots")
    html_bytes = b"<html><body><div id='app'>Loading...</div></body></html>"
    doc = FetchedDocument(
        url=seed_url,
        status_code=200,
        content_type="text/html; charset=utf-8",
        raw_bytes=html_bytes,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        captured_xhr=(
            FetchedXHR(
                url=xhr_url,
                method=xhr_method,
                status_code=200,
                content_type="application/json",
                raw_bytes=xhr_body,
                body_sha256=hashlib.sha256(xhr_body).hexdigest(),
            ),
        ),
    )
    bundle = store.save_bundle("src_spa", [doc], fetched_at=T0)
    return store, bundle, store.open_reader(bundle)


async def test_explorer_auto_detects_pdf_and_uses_sandboxed_pdf_preview(tmp_path: Path) -> None:
    db = Database(tmp_path / "faren.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        pdf_bytes = b"%PDF-1.4\n1 0 obj <<>> endobj\n%%EOF\n"
        seed_url = "https://grants.example.org/download?id=99"
        fetcher = _RecordingFetcher(
            {
                seed_url: [
                    FetchedDocument(
                        url=seed_url,
                        status_code=200,
                        content_type="application/octet-stream",
                        raw_bytes=pdf_bytes,
                        sha256=hashlib.sha256(pdf_bytes).hexdigest(),
                    )
                ]
            }
        )
        sandbox = _StubSandboxRunner(
            preview_result=SandboxRunResult(
                status="ok",
                records=[
                    {
                        "page_count": 1,
                        "preview_text": "--- Page 1/1 ---\nGrant Alpha\nGrant Beta",
                        "plain_text": "Grant Alpha Grant Beta",
                        "urls": [],
                    }
                ],
                logs=[],
                exit_code=0,
                duration_s=0.02,
            )
        )
        llm = _ScriptedLLM(
            [
                ProposeSpecAction(
                    record_schema=_SCHEMA,
                    record_key=["id"],
                    expectations=Expectations(min_records=1),
                    extractor_code=_PDF_EXTRACTOR,
                    summary="Parse PDF announcements via pdfplumber",
                ),
                FinishAction(reason="PDF preview dry-run succeeded"),
            ]
        )
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            event_publisher=EventBus(),
        )
        service = ExploreService(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=FetchPolicy(),
            llm=llm,
        )
        _, session = await service.start_new_source_explore(
            name="PDF Grants",
            seed_url=seed_url,
            fetch_tier=None,
        )
        final_session = await service.wait_for_session(session.session_id)
        assert final_session.state == "awaiting_approval"
        assert final_session.candidate_spec is not None
        assert final_session.candidate_spec.fetch_plan.tier == "pdf"
        # Sandboxed PDF preview ran before the LLM was invoked.
        assert any(req.run_id.startswith("pdfprev_") for req in sandbox.requests)
        assert "pdfplumber" in llm.calls[0][0]["content"]
        assert "Grant Alpha" in llm.calls[0][1]["content"]
    finally:
        await db.close()


async def test_explorer_pdf_fails_cleanly_when_sandbox_unavailable(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path / "snapshots")
    pdf_bytes = b"%PDF-1.4\n%%EOF\n"
    doc = FetchedDocument(
        url="https://grants.example.org/notice.pdf",
        status_code=200,
        content_type="application/pdf",
        raw_bytes=pdf_bytes,
        sha256=hashlib.sha256(pdf_bytes).hexdigest(),
    )
    bundle = store.save_bundle("src_pdf", [doc], fetched_at=T0)
    reader = store.open_reader(bundle)

    sandbox = _StubSandboxRunner(
        preview_result=SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            logs=[],
            exit_code=-1,
            duration_s=0.01,
            stderr_tail="Docker daemon is not running",
        )
    )
    llm = _ScriptedLLM([])
    agent = ExplorerAgent(llm=llm, sandbox_runner=sandbox)
    outcome = await agent.explore(
        source_id="src_pdf",
        seed_url="https://grants.example.org/notice.pdf",
        bundle=bundle,
        reader=reader,
        budget_key="source:src_pdf",
        fetch_tier="pdf",
    )
    assert outcome.state == "failed"
    assert outcome.failure_reason is not None
    assert "sandbox" in outcome.failure_reason.lower()
    assert outcome.turns_used == 0
    assert len(llm.calls) == 0


async def test_explorer_browser_promotes_verbatim_same_host_get_xhr_with_single_verify_fetch(
    tmp_path: Path,
) -> None:
    seed_url = "https://grants.example.org/spa"
    xhr_url = "https://grants.example.org/api/announcements?page=1"
    xhr_body = b'{"items":[{"id":"1","title":"Grant Alpha"},{"id":"2","title":"Grant Beta"}]}'
    store, bundle, reader = _browser_bundle_and_reader(
        tmp_path, seed_url=seed_url, xhr_url=xhr_url, xhr_body=xhr_body
    )

    verify_fetcher = _RecordingFetcher(
        {
            xhr_url: [
                FetchedDocument(
                    url=xhr_url,
                    status_code=200,
                    content_type="application/json",
                    raw_bytes=xhr_body,
                    sha256=hashlib.sha256(xhr_body).hexdigest(),
                )
            ]
        }
    )
    sandbox = _StubSandboxRunner()
    llm = _ScriptedLLM(
        [
            InspectAction(doc_index=0, xhr_index=0),
            ProposeSpecAction(
                record_schema=_SCHEMA,
                record_key=["id"],
                expectations=Expectations(min_records=1),
                extractor_code=_JSON_EXTRACTOR,
                summary="Promote verbatim GET XHR to Tier-1 static_http",
                promoted_xhr_url=xhr_url,
            ),
            FinishAction(reason="Verified JSON endpoint directly"),
        ]
    )

    agent = ExplorerAgent(
        llm=llm,
        sandbox_runner=sandbox,
        fetcher=verify_fetcher,
        snapshot_store=store,
    )
    outcome = await agent.explore(
        source_id="src_spa",
        seed_url=seed_url,
        bundle=bundle,
        reader=reader,
        budget_key="source:src_spa",
        fetch_tier="browser",
    )

    assert outcome.state == "awaiting_approval"
    assert outcome.candidate_spec is not None
    assert outcome.candidate_spec.fetch_plan.tier == "static_http"
    assert outcome.candidate_spec.fetch_plan.seed_urls == [xhr_url]
    assert outcome.domain_changed is False
    # Exactly 1 verification static_http GET fetch was performed.
    assert len(verify_fetcher.calls) == 1
    assert verify_fetcher.calls[0].tier == "static_http"
    assert verify_fetcher.calls[0].seed_urls == [xhr_url]
    # Ephemeral dry-run bundle was cleaned up from disk, leaving only the original bundle.
    remaining_dirs = sorted(p.name for p in (tmp_path / "snapshots" / "src_spa").iterdir())
    assert remaining_dirs == [bundle.bundle_id]


async def test_explorer_rejects_arbitrary_non_xhr_or_post_promoted_url(tmp_path: Path) -> None:
    seed_url = "https://grants.example.org/spa"
    post_xhr_url = "https://grants.example.org/api/search"
    store, bundle, reader = _browser_bundle_and_reader(
        tmp_path,
        seed_url=seed_url,
        xhr_url=post_xhr_url,
        xhr_method="POST",
    )
    verify_fetcher = _RecordingFetcher({})
    sandbox = _StubSandboxRunner()
    llm = _ScriptedLLM(
        [
            # Attempt 1: arbitrary URL never in captured_xhr
            ProposeSpecAction(
                record_schema=_SCHEMA,
                record_key=["id"],
                expectations=Expectations(min_records=1),
                extractor_code=_JSON_EXTRACTOR,
                summary="Try invented URL",
                promoted_xhr_url="https://grants.example.org/secret-admin",
            ),
            # Attempt 2: POST XHR (not GET)
            ProposeSpecAction(
                record_schema=_SCHEMA,
                record_key=["id"],
                expectations=Expectations(min_records=1),
                extractor_code=_JSON_EXTRACTOR,
                summary="Try POST XHR",
                promoted_xhr_url=post_xhr_url,
            ),
            # Attempt 3: stay on browser tier without promoted_xhr_url
            ProposeSpecAction(
                record_schema=_SCHEMA,
                record_key=["id"],
                expectations=Expectations(min_records=1),
                extractor_code=_JSON_EXTRACTOR,
                summary="Keep browser tier",
            ),
            FinishAction(reason="Browser tier succeeded"),
        ]
    )

    agent = ExplorerAgent(
        llm=llm,
        sandbox_runner=sandbox,
        fetcher=verify_fetcher,
        snapshot_store=store,
    )
    outcome = await agent.explore(
        source_id="src_spa",
        seed_url=seed_url,
        bundle=bundle,
        reader=reader,
        budget_key="source:src_spa",
        fetch_tier="browser",
    )
    assert outcome.state == "awaiting_approval"
    assert outcome.candidate_spec is not None
    assert outcome.candidate_spec.fetch_plan.tier == "browser"
    # Zero verification fetches were ever attempted for arbitrary or POST URLs!
    assert verify_fetcher.calls == []
    assert outcome.traces[0].succeeded is False
    assert outcome.traces[1].succeeded is False
    assert outcome.traces[2].succeeded is True


async def test_explorer_cross_domain_xhr_never_fetches_pre_approval_and_sets_domain_changed(
    tmp_path: Path,
) -> None:
    seed_url = "https://grants.example.org/spa"
    cross_xhr_url = "https://api-cdn.otherdomain.org/v1/grants.json"
    store, bundle, reader = _browser_bundle_and_reader(
        tmp_path, seed_url=seed_url, xhr_url=cross_xhr_url
    )
    # Fetcher would blow up if called before approval!
    verify_fetcher = _RecordingFetcher({})
    sandbox = _StubSandboxRunner()
    llm = _ScriptedLLM(
        [
            ProposeSpecAction(
                record_schema=_SCHEMA,
                record_key=["id"],
                expectations=Expectations(min_records=1),
                extractor_code=_JSON_EXTRACTOR,
                summary="Promote cross-domain API endpoint",
                promoted_xhr_url=cross_xhr_url,
            ),
            FinishAction(reason="Cross-domain candidate ready for owner approval"),
        ]
    )

    agent = ExplorerAgent(
        llm=llm,
        sandbox_runner=sandbox,
        fetcher=verify_fetcher,
        snapshot_store=store,
    )
    outcome = await agent.explore(
        source_id="src_spa",
        seed_url=seed_url,
        bundle=bundle,
        reader=reader,
        budget_key="source:src_spa",
        fetch_tier="browser",
    )

    assert outcome.state == "awaiting_approval"
    assert outcome.domain_changed is True
    assert outcome.candidate_spec is not None
    assert outcome.candidate_spec.fetch_plan.tier == "static_http"
    assert outcome.candidate_spec.fetch_plan.seed_urls == [cross_xhr_url]
    # C1 invariant: ZERO pre-approval HTTP fetch on cross-domain XHR!
    assert verify_fetcher.calls == []
    # Dry-run ran against an ephemeral bundle built from the captured XHR bytes, then cleaned up.
    assert len(sandbox.requests) == 1
    assert sandbox.requests[0].snapshot.documents[0].url == cross_xhr_url
    remaining_dirs = sorted(p.name for p in (tmp_path / "snapshots" / "src_spa").iterdir())
    assert remaining_dirs == [bundle.bundle_id]


def _proposal(*names: str, code: str = "pass") -> dict[str, object]:
    return {
        "action": "propose_spec",
        "record_schema": {
            "fields": [{"name": n, "type": "str", "required": True, "label": n} for n in names]
        },
        "record_key": [names[0]],
        "extractor_code": code,
    }


def test_proposal_spells_turkish_field_names_in_ascii_everywhere() -> None:
    action = ProposeSpecAction.model_validate(
        _proposal(
            "sürüm_adı",
            "bağlantı",
            code='rows.append({"sürüm_adı": a, "bağlantı": b, "sürüm_adı_eski": c})',
        )
    )
    assert [f.name for f in action.record_schema.fields] == ["surum_adi", "baglanti"]
    assert action.record_schema.fields[0].label == "sürüm_adı"
    assert action.record_key == ["surum_adi"]
    assert action.extractor_code == (
        'rows.append({"surum_adi": a, "baglanti": b, "sürüm_adı_eski": c})'
    )


@pytest.mark.parametrize("names", [("başlık", "baslik"), ("yayın tarihi", "url")])
def test_proposal_keeps_rejecting_names_it_cannot_spell_safely(names: tuple[str, str]) -> None:
    with pytest.raises(ValidationError):
        ProposeSpecAction.model_validate(_proposal(*names))
