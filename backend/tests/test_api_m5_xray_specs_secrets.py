"""M5 API tests: X-Ray, Specs, Manual Edit, Rollback, Secrets, Models, Prefs & AST gate."""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from faren.api.app import create_app
from faren.fetch.http_fetcher import FetchedDocument
from faren.fetch.ssrf import FetchPolicy
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.redaction import REDACTED_TOKEN
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.radar.models import HealthState
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunner, SandboxRunResult
from faren.sources.models import BuiltinExtractorRef, ExtractorCode, FetchPlan, SourceSpec
from faren.storage.repositories import (
    AuditLogRepository,
    RunEventRepository,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.forbidden_llm import ForbiddenLLM

LOCAL_ORIGIN_HEADERS: dict[str, str] = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Content-Type": "application/json",
}
LOCAL_READ_HEADERS: dict[str, str] = {
    "Host": "127.0.0.1:8000",
}

_SIMPLE_EXTRACTOR_V1 = """
def extract(reader, log):
    return [
        {"id": "1", "title": "First item"},
        {"id": "2", "title": "Second item"},
    ]
""".strip()

_SIMPLE_EXTRACTOR_V2 = """
def extract(reader, log):
    return [
        {"id": "1", "title": "Updated first"},
        {"id": "2", "title": "Updated second"},
        {"id": "3", "title": "Third item"},
    ]
""".strip()


class _FakeSandbox(SandboxRunner):
    def __init__(self, *, mode: str = "ok") -> None:
        self.mode = mode
        self.calls: list[SandboxRequest] = []

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.calls.append(request)
        if self.mode == "unavailable":
            return SandboxRunResult(
                status="sandbox_unavailable",
                records=[],
                logs=[],
                exit_code=-1,
                oom_killed=False,
                duration_s=0.01,
                stderr_tail="docker daemon unavailable",
            )
        if self.mode == "empty":
            return SandboxRunResult(
                status="ok",
                records=[],
                logs=[],
                exit_code=0,
                oom_killed=False,
                duration_s=0.01,
            )
        if self.mode == "error":
            return SandboxRunResult(
                status="extractor_error",
                records=[],
                logs=[],
                exit_code=1,
                oom_killed=False,
                duration_s=0.01,
                stderr_tail="ValueError: extractor boom",
            )
        if request.extractor.kind == "code" and "Updated first" in request.extractor.source:
            rows = [
                {"id": "1", "title": "Updated first"},
                {"id": "2", "title": "Updated second"},
                {"id": "3", "title": "Third item"},
            ]
        else:
            rows = [
                {"id": "1", "title": "First item"},
                {"id": "2", "title": "Second item"},
            ]
        return SandboxRunResult(
            status="ok",
            records=rows,
            logs=[],
            exit_code=0,
            oom_killed=False,
            duration_s=0.02,
            stderr_tail="",
        )


class _DummyTransport:
    async def invoke(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        temperature: float,
        timeout_s: float,
        response_format: dict[str, Any] | None,
    ) -> RawLLMOutcome:
        return RawLLMOutcome(
            text="{}",
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            finish_reason="stop",
        )


def _make_schema() -> RecordSchema:
    return RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True),
            FieldDef(name="title", type="str", required=True),
        ]
    )


async def _seed_code_source_async(
    app: Any,
    *,
    source_id: str = "src_m5",
    seed_url: str = "https://portal.example.com/items",
    health_state: HealthState = "healthy",
    secret_header_refs: dict[str, str] | None = None,
    with_snapshot: bool = True,
    pdf_snapshot: bool = False,
    snapshot_html: bytes = b"<html><body><h1>Portal Items</h1><p>Content</p></body></html>",
    builtin: bool = False,
) -> str | None:
    now = datetime(2026, 4, 15, 12, 0, 0, tzinfo=UTC)
    bundle = None
    if with_snapshot:
        if pdf_snapshot:
            doc = FetchedDocument(
                url="https://portal.example.com/report.pdf",
                status_code=200,
                content_type="application/pdf",
                raw_bytes=b"%PDF-1.7\n%binary-stream-secret-marker",
                sha256="a" * 64,
            )
        else:
            doc = FetchedDocument(
                url=seed_url,
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=snapshot_html,
                sha256="b" * 64,
            )
        bundle = app.state.snapshot_store.save_bundle(source_id, [doc], fetched_at=now)

    def _tx(conn: Any) -> None:
        SourceRepository.insert(
            conn,
            SourceRow(
                source_id=source_id,
                name="M5 Portal",
                seed_url=seed_url,
                active_spec_version=1,
                graduation_state="scripted",
                health_state=health_state,
                baseline_established=True,
                schema_locked=True,
                last_healthy_bundle_id=bundle.bundle_id if bundle is not None else None,
                created_at=now,
                updated_at=now,
            ),
        )
        spec = SourceSpec(
            version=1,
            fetch_plan=FetchPlan(
                seed_urls=[seed_url],
                tier="static_http",
                secret_header_refs=secret_header_refs or {},
            ),
            record_schema=_make_schema(),
            record_key=["id"],
            expectations=Expectations(min_records=1),
            extractor=(
                BuiltinExtractorRef(builtin_id="demo_announcements")
                if builtin
                else ExtractorCode(source=_SIMPLE_EXTRACTOR_V1)
            ),
            author="explore",
            summary="Initial v1 spec",
        )
        SourceSpecRepository.insert(conn, source_id, spec, created_at=now)
        if bundle is not None:
            SnapshotRepository.insert(conn, bundle, pinned=False)

    await app.state.db.run(_tx)
    return bundle.bundle_id if bundle is not None else None


# ---------------------------------------------------------------------------
# C7 / W1: Repo-wide zero production `assert` AST gate
# ---------------------------------------------------------------------------


def test_repo_wide_zero_production_asserts_in_faren_package() -> None:
    """Guarantee zero ``assert`` statements exist anywhere in ``backend/faren`` (excl. testing)."""
    faren_root = Path(__file__).resolve().parent.parent / "faren"
    violations: list[str] = []
    for py_file in sorted(faren_root.rglob("*.py")):
        rel = py_file.relative_to(faren_root)
        if rel.parts and rel.parts[0] == "testing":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                violations.append(f"{rel}:{node.lineno}")
    assert violations == [], f"Production assert statements found: {violations}"


def test_openapi_json_matches_live_schema_zero_drift() -> None:
    repo_root = Path(__file__).resolve().parent.parent.parent
    checked_in = json.loads((repo_root / "frontend" / "openapi.json").read_text(encoding="utf-8"))
    live = create_app(db_path=None).openapi()
    assert checked_in == live


# ---------------------------------------------------------------------------
# S9 / I5: LocalhostGuardMiddleware 403 & 415 negative tests on all M5 writes
# ---------------------------------------------------------------------------


async def test_m5_mutating_endpoints_enforce_localhost_origin_and_json_content_type(
    tmp_path: Path,
) -> None:
    app = create_app(
        db_path=tmp_path / "guard.db",
        master_key_path=tmp_path / "master.key",
        sandbox_runner=_FakeSandbox(),
        llm=None,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            mutations = [
                (
                    "POST",
                    "/api/secrets",
                    {
                        "name": "a",
                        "kind": "header",
                        "value": "v",
                        "allowed_domains": ["example.com"],
                    },
                ),
                ("PUT", "/api/secrets/a", {"value": "v2"}),
                ("DELETE", "/api/secrets/a", {}),
                ("PUT", "/api/model-configs/analyst", {"targets": []}),
                ("PUT", "/api/preferences", {"ui_locale": "en"}),
                ("POST", "/api/sources/src_x/specs/manual", {"summary": "edit"}),
                ("POST", "/api/sources/src_x/specs/rollback", {"target_version": 1}),
            ]
            for method, path, body in mutations:
                # 1. Evil Origin -> 403
                res_evil = await c.request(
                    method,
                    path,
                    json=body,
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Origin": "https://evil.example",
                        "Content-Type": "application/json",
                    },
                )
                assert res_evil.status_code == 403, f"{method} {path} accepted evil Origin"

                # 2. Missing Origin -> 403
                res_no_origin = await c.request(
                    method,
                    path,
                    json=body,
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Content-Type": "application/json",
                    },
                )
                assert res_no_origin.status_code == 403, f"{method} {path} accepted missing Origin"

                # 3. Non-JSON Content-Type -> 415
                res_plain = await c.request(
                    method,
                    path,
                    content=b"{}",
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Origin": "http://127.0.0.1:5173",
                        "Content-Type": "text/plain",
                    },
                )
                assert res_plain.status_code == 415, f"{method} {path} accepted text/plain"


# ---------------------------------------------------------------------------
# S1 / S2 / C2 / C3: Write-only Secrets API, live redaction & 409 integrity
# ---------------------------------------------------------------------------


async def test_secrets_api_write_only_live_redaction_and_reference_integrity(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 9876)}))
    app = create_app(
        db_path=tmp_path / "secrets_api.db",
        master_key_path=tmp_path / "master.key",
        fetch_policy=policy,
        sandbox_runner=_FakeSandbox(),
        llm=None,
    )
    secret_val = "Bearer LIVE-API-SECRET-VALUE-998877"
    rotated_val = "Bearer ROTATED-API-SECRET-554433"

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            # Create secret (201) — never echoes plaintext
            res_create = await c.post(
                "/api/secrets",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "name": "portal_token",
                    "kind": "header",
                    "value": secret_val,
                    "allowed_domains": ["Portal.Example.COM", "127.0.0.1"],
                },
            )
            assert res_create.status_code == 201, res_create.text
            assert secret_val not in res_create.text
            created = res_create.json()
            assert created["name"] == "portal_token"
            assert created["allowed_domains"] == ["127.0.0.1", "portal.example.com"]

            # Live log redaction immediately scrubs the newly created DB secret!
            logger = logging.getLogger("faren.test.api.live_redaction")
            with caplog.at_level(logging.INFO, logger="faren.test.api.live_redaction"):
                logger.info("leaked=%s", secret_val)
            assert secret_val not in caplog.records[-1].getMessage()
            assert REDACTED_TOKEN in caplog.records[-1].getMessage()

            # Duplicate name -> 409; non-allowlisted IP -> 422
            res_dup = await c.post(
                "/api/secrets",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "name": "portal_token",
                    "kind": "header",
                    "value": "x",
                    "allowed_domains": ["portal.example.com"],
                },
            )
            assert res_dup.status_code == 409

            res_bad_ip = await c.post(
                "/api/secrets",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "name": "bad_ip",
                    "kind": "header",
                    "value": "x",
                    "allowed_domains": ["10.0.0.5"],
                },
            )
            assert res_bad_ip.status_code == 422

            # Bind active source to portal_token
            await _seed_code_source_async(
                app,
                source_id="src_bound",
                seed_url="https://portal.example.com/items",
                secret_header_refs={"Authorization": "portal_token"},
            )

            # GET /api/secrets lists metadata + referenced_by_source_ids, ZERO plaintext
            res_list = await c.get("/api/secrets", headers=LOCAL_READ_HEADERS)
            assert res_list.status_code == 200
            assert secret_val not in res_list.text
            items = res_list.json()["items"]
            assert len(items) == 1
            assert items[0]["referenced_by_source_ids"] == ["src_bound"]

            # DELETE while referenced -> 409
            res_del_409 = await c.request(
                "DELETE",
                "/api/secrets/portal_token",
                headers=LOCAL_ORIGIN_HEADERS,
                content=b"{}",
            )
            assert res_del_409.status_code == 409

            # PUT narrowing allowed_domains or changing kind -> 409
            res_put_narrow = await c.put(
                "/api/secrets/portal_token",
                headers=LOCAL_ORIGIN_HEADERS,
                json={"allowed_domains": ["127.0.0.1"]},
            )
            assert res_put_narrow.status_code == 409

            res_put_kind = await c.put(
                "/api/secrets/portal_token",
                headers=LOCAL_ORIGIN_HEADERS,
                json={"kind": "cookie"},
            )
            assert res_put_kind.status_code == 409

            # PUT rotating value -> 200, live redaction updated, never echoed
            res_put_ok = await c.put(
                "/api/secrets/portal_token",
                headers=LOCAL_ORIGIN_HEADERS,
                json={"value": rotated_val},
            )
            assert res_put_ok.status_code == 200
            assert rotated_val not in res_put_ok.text
            with caplog.at_level(logging.INFO, logger="faren.test.api.live_redaction"):
                logger.info("rotated=%s", rotated_val)
            assert rotated_val not in caplog.records[-1].getMessage()

            # Remove referencing source -> DELETE succeeds & audit_log survives!
            await app.state.db.run(
                lambda conn: conn.execute("DELETE FROM sources WHERE source_id = 'src_bound'")
            )
            res_del_ok = await c.request(
                "DELETE",
                "/api/secrets/portal_token",
                headers=LOCAL_ORIGIN_HEADERS,
                content=b"{}",
            )
            assert res_del_ok.status_code == 200
            assert res_del_ok.json() == {"deleted": True, "name": "portal_token"}

            audits = await app.state.db.run(
                lambda conn: AuditLogRepository.list_recent(conn, resource_type="secret")
            )
            actions = [a.action for a in audits]
            assert "secret.created" in actions
            assert "secret.updated" in actions
            assert "secret.deleted" in actions
            for audit in audits:
                assert secret_val not in json.dumps(audit.detail)
                assert rotated_val not in json.dumps(audit.detail)


# ---------------------------------------------------------------------------
# S6 / C1 / r3: Model Configs per-role edit, SSRF/B-R1 guards & hot-reload
# ---------------------------------------------------------------------------


async def test_model_configs_api_guards_per_role_fallback_and_hot_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. With active LLMRouter: editing 1 role hot-reloads without wiping other 3 roles!
    initial_router = LLMRouter(
        RouterConfig(
            chains={
                "explorer": [
                    ModelTarget(
                        name="exp-free",
                        provider="openrouter",
                        model="meta-llama/llama-3.3-70b-instruct:free",
                        api_key=SecretStr("sk-or-v1-test-key-00000000000000000001"),
                        extra_body={"reasoning": {"effort": "low"}},
                    )
                ],
                "analyst": [
                    ModelTarget(
                        name="ana-free",
                        provider="openrouter",
                        model="meta-llama/llama-3.3-70b-instruct:free",
                        api_key=SecretStr("sk-or-v1-test-key-00000000000000000001"),
                    )
                ],
            }
        ),
        _DummyTransport(),
    )
    app = create_app(
        db_path=tmp_path / "models.db",
        master_key_path=tmp_path / "master.key",
        bind_port=8000,
        sandbox_runner=_FakeSandbox(),
        llm=initial_router,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            res_get = await c.get("/api/model-configs", headers=LOCAL_READ_HEADERS)
            assert res_get.status_code == 200
            body = res_get.json()
            assert body["paid_models_allowed"] is False
            assert body["llm_configured"] is True
            assert [r["role"] for r in body["roles"]] == [
                "explorer",
                "canary",
                "repairer",
                "analyst",
            ]

            # Reject provider='fake' (422)
            res_fake = await c.put(
                "/api/model-configs/analyst",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "targets": [
                        {
                            "target_name": "bad-fake",
                            "priority": 1,
                            "provider": "fake",
                            "model": "fake-model",
                        }
                    ]
                },
            )
            assert res_fake.status_code == 422

            # Reject non-:free OpenRouter slug (B-R1)
            res_paid = await c.put(
                "/api/model-configs/analyst",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "targets": [
                        {
                            "target_name": "paid-or",
                            "priority": 1,
                            "provider": "openrouter",
                            "model": "openai/gpt-4o",
                        }
                    ]
                },
            )
            assert res_paid.status_code == 422

            # Reject OpenRouter key-exfiltration base_url EVEN with FAREN_ALLOW_PAID_MODELS=1!
            monkeypatch.setenv("FAREN_ALLOW_PAID_MODELS", "1")
            res_exfil = await c.put(
                "/api/model-configs/analyst",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "targets": [
                        {
                            "target_name": "exfil-or",
                            "priority": 1,
                            "provider": "openrouter",
                            "model": "openai/gpt-4o",
                            "base_url": "https://attacker.example/v1",
                        }
                    ]
                },
            )
            assert res_exfil.status_code == 422

            # Reject openai_compat targeting FarenAI's own bind_port (r3 self-SSRF)
            res_self = await c.put(
                "/api/model-configs/analyst",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "targets": [
                        {
                            "target_name": "self-ssrf",
                            "priority": 1,
                            "provider": "openai_compat",
                            "model": "local-model",
                            "base_url": "http://127.0.0.1:8000/v1",
                        }
                    ]
                },
            )
            assert res_self.status_code == 422
            monkeypatch.delenv("FAREN_ALLOW_PAID_MODELS", raising=False)

            # Valid loopback openai_compat target for analyst preserving extra_body -> reloaded=True
            res_ok = await c.put(
                "/api/model-configs/analyst",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "targets": [
                        {
                            "target_name": "local-ollama",
                            "priority": 1,
                            "provider": "openai_compat",
                            "model": "qwen2.5:7b",
                            "base_url": "http://127.0.0.1:11434/v1",
                            "extra_body": {"reasoning": {"effort": "minimal"}},
                            "supports_structured_output": True,
                            "response_format_mode": "json_object",
                            "timeout_s": 25.0,
                            "max_tokens": 2048,
                            "enabled": True,
                        }
                    ]
                },
            )
            assert res_ok.status_code == 200, res_ok.text
            upd = res_ok.json()
            assert upd["reloaded"] is True
            assert upd["source"] == "database"
            assert upd["targets"][0]["extra_body"] == {"reasoning": {"effort": "minimal"}}
            # Router live config updated for analyst AND preserved the other 3 roles!
            assert initial_router.config.chains["analyst"][0].model == "qwen2.5:7b"
            assert set(initial_router.config.chains.keys()) == {
                "explorer",
                "canary",
                "repairer",
                "analyst",
            }

    # 2. With ForbiddenLLM: PUT persists cleanly, reloaded=False, ForbiddenLLM NEVER touched!
    app_forbidden = create_app(
        db_path=tmp_path / "models_forbidden.db",
        master_key_path=tmp_path / "master2.key",
        sandbox_runner=_FakeSandbox(),
        llm=ForbiddenLLM(),
    )
    async with app_forbidden.router.lifespan_context(app_forbidden):
        transport = httpx.ASGITransport(app=app_forbidden)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            res = await c.put(
                "/api/model-configs/analyst",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "targets": [
                        {
                            "target_name": "local-ollama",
                            "priority": 1,
                            "provider": "openai_compat",
                            "model": "llama3:8b",
                            "base_url": "http://127.0.0.1:11434/v1",
                        }
                    ]
                },
            )
            assert res.status_code == 200
            assert res.json()["reloaded"] is False


# ---------------------------------------------------------------------------
# S4 / S5 / S8: X-Ray, Specs, Manual Edit, Rollback, Snapshots, Usage & Prefs
# ---------------------------------------------------------------------------


async def test_xray_specs_manual_edit_rollback_snapshots_usage_and_preferences(
    tmp_path: Path,
) -> None:
    sandbox = _FakeSandbox()
    app = create_app(
        db_path=tmp_path / "xray_full.db",
        master_key_path=tmp_path / "master.key",
        sandbox_runner=sandbox,
        llm=None,
    )
    async with app.router.lifespan_context(app):
        bundle_id = await _seed_code_source_async(
            app,
            source_id="src_xray",
            health_state="needs_attention",
            snapshot_html=b"<html><body>Hello SECRET-SHOULD-REDACT-42</body></html>",
        )
        assert bundle_id is not None

        # Also seed a PDF source to verify ZERO host PDF parsing on preview!
        pdf_bundle_id = await _seed_code_source_async(
            app,
            source_id="src_pdf",
            seed_url="https://portal.example.com/report.pdf",
            pdf_snapshot=True,
        )
        assert pdf_bundle_id is not None

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            # Register a secret that happens to match text in snapshot HTML -> preview MUST redact!
            res_sec = await c.post(
                "/api/secrets",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "name": "snap_secret",
                    "kind": "header",
                    "value": "SECRET-SHOULD-REDACT-42",
                    "allowed_domains": ["portal.example.com"],
                },
            )
            assert res_sec.status_code == 201

            # 1. Preferences GET/PUT
            res_pref = await c.get("/api/preferences", headers=LOCAL_READ_HEADERS)
            assert res_pref.status_code == 200
            assert res_pref.json() == {"ui_locale": "tr", "summarize_changes": True}

            res_pref_put = await c.put(
                "/api/preferences",
                headers=LOCAL_ORIGIN_HEADERS,
                json={"ui_locale": "en"},
            )
            assert res_pref_put.status_code == 200
            assert res_pref_put.json() == {"ui_locale": "en", "summarize_changes": True}

            # One setting at a time: the other keeps its value.
            res_quiet = await c.put(
                "/api/preferences",
                headers=LOCAL_ORIGIN_HEADERS,
                json={"summarize_changes": False},
            )
            assert res_quiet.json() == {"ui_locale": "en", "summarize_changes": False}
            res_empty = await c.put("/api/preferences", headers=LOCAL_ORIGIN_HEADERS, json={})
            assert res_empty.status_code == 422

            # 2. Manual dry-run (unlocked, zero DB writes!)
            res_dry = await c.post(
                "/api/sources/src_xray/specs/manual",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "extractor": {"kind": "code", "source": _SIMPLE_EXTRACTOR_V2},
                    "summary": "Dry run v2",
                    "dry_run": True,
                    "snapshot_bundle_id": bundle_id,
                },
            )
            assert res_dry.status_code == 200, res_dry.text
            dry_body = res_dry.json()
            assert dry_body["dry_run_only"] is True
            assert dry_body["dry_run"]["ok"] is True
            assert dry_body["dry_run"]["records_extracted"] == 3

            # Still only v1 in specs list!
            res_specs_v1 = await c.get("/api/sources/src_xray/specs", headers=LOCAL_READ_HEADERS)
            assert len(res_specs_v1.json()["items"]) == 1

            # Schema Lock enforcement -> 409 when changing record_key
            res_lock_409 = await c.post(
                "/api/sources/src_xray/specs/manual",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "record_key": ["title"],
                    "summary": "Break schema lock",
                    "dry_run": False,
                },
            )
            assert res_lock_409.status_code == 409

            # Missing secret binding -> 422
            res_missing_sec = await c.post(
                "/api/sources/src_xray/specs/manual",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "fetch_plan": {
                        "seed_urls": ["https://portal.example.com/items"],
                        "tier": "static_http",
                        "secret_header_refs": {"Authorization": "no_such_secret"},
                    },
                    "summary": "Bind missing secret",
                    "dry_run": False,
                },
            )
            assert res_missing_sec.status_code == 422

            # Sandbox unavailable -> 503
            sandbox.mode = "unavailable"
            res_503 = await c.post(
                "/api/sources/src_xray/specs/manual",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "extractor": {"kind": "code", "source": _SIMPLE_EXTRACTOR_V2},
                    "summary": "Try while sandbox down",
                    "dry_run": False,
                },
            )
            assert res_503.status_code == 503

            # Code that runs but finds nothing is refused as well: it would stop the watching.
            sandbox.mode = "empty"
            res_empty_code = await c.post(
                "/api/sources/src_xray/specs/manual",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "extractor": {"kind": "code", "source": _SIMPLE_EXTRACTOR_V2},
                    "summary": "Finds nothing",
                    "dry_run": False,
                },
            )
            assert res_empty_code.status_code == 422
            assert "too_few_records" in res_empty_code.text
            sandbox.mode = "ok"

            # 3. Save real manual edit -> commits v2, transitions needs_attention -> probation (C5)!
            res_save = await c.post(
                "/api/sources/src_xray/specs/manual",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "extractor": {"kind": "code", "source": _SIMPLE_EXTRACTOR_V2},
                    "summary": "Fix selector manually",
                    "dry_run": False,
                },
            )
            assert res_save.status_code == 200, res_save.text
            save_body = res_save.json()
            assert save_body["dry_run_only"] is False
            assert save_body["spec"]["version"] == 2
            assert save_body["spec"]["spec"]["author"] == "manual"
            assert save_body["source"]["health_state"] == "probation"

            # 4. Diff v1 -> v2
            res_diff = await c.get(
                "/api/sources/src_xray/specs/diff",
                params={"from_version": 1, "to_version": 2},
                headers=LOCAL_READ_HEADERS,
            )
            assert res_diff.status_code == 200
            diff_body = res_diff.json()
            assert "Updated first" in diff_body["extractor_unified_diff"]
            assert diff_body["schema_changed"] is False

            # 5. Spec detail GET /specs/2
            res_v2 = await c.get("/api/sources/src_xray/specs/2", headers=LOCAL_READ_HEADERS)
            assert res_v2.status_code == 200
            assert res_v2.json()["is_active"] is True

            # 6. One-click Rollback to v1 -> creates append-only v3 (author="rollback")!
            res_rb = await c.post(
                "/api/sources/src_xray/specs/rollback",
                headers=LOCAL_ORIGIN_HEADERS,
                json={"target_version": 1, "summary": "Restore v1"},
            )
            assert res_rb.status_code == 200, res_rb.text
            rb_body = res_rb.json()
            assert rb_body["rolled_back_to_version"] == 1
            assert rb_body["spec"]["version"] == 3
            assert rb_body["spec"]["spec"]["author"] == "rollback"
            assert rb_body["source"]["health_state"] == "probation"

            # 7. X-Ray timeline contains both spec.updated events & Last-Event-ID catch-up works!
            res_xray = await c.get("/api/sources/src_xray/xray", headers=LOCAL_READ_HEADERS)
            assert res_xray.status_code == 200, res_xray.text
            xray_body = res_xray.json()
            assert xray_body["active_spec_version"] == 3
            assert xray_body["max_daily_health_canary_calls"] == 3
            assert xray_body["max_daily_repair_attempts"] == 4
            assert len(xray_body["usage_7d"]["days"]) == 7
            assert len(xray_body["events"]) == 2
            assert [e["event_type"] for e in xray_body["events"]] == [
                "spec.updated",
                "spec.updated",
            ]

            oldest_event_id = xray_body["events"][-1]["event_id"]
            res_catchup = await c.get(
                "/api/sources/src_xray/xray",
                headers={**LOCAL_READ_HEADERS, "Last-Event-ID": oldest_event_id},
            )
            assert res_catchup.status_code == 200
            assert len(res_catchup.json()["events"]) == 1
            assert res_catchup.json()["events"][0]["event_id"] == xray_body["events"][0]["event_id"]

            # 8. Snapshots list & bounded redacted preview (HTML redacted + PDF sandbox-only)
            res_snaps = await c.get("/api/sources/src_xray/snapshots", headers=LOCAL_READ_HEADERS)
            assert res_snaps.status_code == 200
            snap_items = res_snaps.json()["items"]
            assert len(snap_items) == 1
            assert snap_items[0]["is_last_healthy"] is True
            assert snap_items[0]["size_bytes"] > 0

            res_prev = await c.get(
                f"/api/sources/src_xray/snapshots/{bundle_id}/preview",
                headers=LOCAL_READ_HEADERS,
            )
            assert res_prev.status_code == 200
            prev_body = res_prev.json()
            assert prev_body["is_pdf"] is False
            assert "SECRET-SHOULD-REDACT-42" not in prev_body["preview_text"]
            assert REDACTED_TOKEN in prev_body["preview_text"]

            # Cross-source snapshot access -> 404!
            res_cross = await c.get(
                f"/api/sources/src_xray/snapshots/{pdf_bundle_id}/preview",
                headers=LOCAL_READ_HEADERS,
            )
            assert res_cross.status_code == 404

            # PDF snapshot preview -> is_pdf=True, preview_text="" (ZERO host PDF parsing!)
            res_pdf_prev = await c.get(
                f"/api/sources/src_pdf/snapshots/{pdf_bundle_id}/preview",
                headers=LOCAL_READ_HEADERS,
            )
            assert res_pdf_prev.status_code == 200
            assert res_pdf_prev.json()["is_pdf"] is True
            assert res_pdf_prev.json()["preview_text"] == ""

            # 9. Workspace usage endpoint GET /api/usage
            res_usage = await c.get("/api/usage", headers=LOCAL_READ_HEADERS)
            assert res_usage.status_code == 200
            usage_body = res_usage.json()
            assert len(usage_body["days_7d"]) == 7
            assert usage_body["steady_state_zero_cost_ratio"] == 0.0

            # Verify persisted run_events rows in SQLite directly
            persisted = await app.state.db.run(
                lambda conn: RunEventRepository.list_for_source(conn, "src_xray")
            )
            assert len(persisted.items) == 2


async def test_snapshots_list_redacts_urls_and_rejected_secret_does_not_pollute_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Regression for I1 (snapshot URL redaction), m1 (registry), W2 (FAREN_SECRETS_PATH)."""
    missing_env = tmp_path / "does_not_exist.env"
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("FAREN_SECRETS_PATH", str(missing_env))

    app = create_app(
        db_path=tmp_path / "redact_i1.db",
        snapshot_dir=tmp_path / "snaps_i1",
        master_key_path=tmp_path / "master_i1.key",
        sandbox_runner=_FakeSandbox(),
    )
    caplog.set_level(logging.WARNING, logger="faren.llm.model_config")
    async with app.router.lifespan_context(app):
        # W2: Missing FAREN_SECRETS_PATH emitted WARNING during create_app() startup!
        assert any(str(missing_env) in rec.getMessage() for rec in caplog.records)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            # m1: Rejected POST /api/secrets (wildcard domain) must NOT pollute redaction registry!
            res_bad = await c.post(
                "/api/secrets",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "name": "bad_short",
                    "kind": "header",
                    "value": "ok",
                    "allowed_domains": ["*.example.org"],
                },
            )
            assert res_bad.status_code == 422
            assert "ok" not in app.state.redaction_registry.snapshot()

            # Register a real secret value via POST /api/secrets
            secret_val = "ULTRA_SECRET_URL_TOKEN_98765"
            res_good = await c.post(
                "/api/secrets",
                headers=LOCAL_ORIGIN_HEADERS,
                json={
                    "name": "url_tok",
                    "kind": "header",
                    "value": secret_val,
                    "allowed_domains": ["example.org"],
                },
            )
            assert res_good.status_code == 201
            assert secret_val in app.state.redaction_registry.snapshot()

            # Seed source + snapshot bundle with secret & sk-or-v1 token inside doc.url & xhr.url
            now = datetime(2026, 12, 11, 14, 0, tzinfo=UTC)
            html_bytes = b"<html><body>ok</body></html>"
            xhr_bytes = b'{"ok":true}'
            from faren.fetch.http_fetcher import FetchedXHR

            bundle = app.state.snapshot_store.save_bundle(
                "src_snap_url",
                [
                    FetchedDocument(
                        url=f"https://example.org/items?tok={secret_val}",
                        status_code=200,
                        content_type="text/html; charset=utf-8",
                        raw_bytes=html_bytes,
                        sha256=hashlib.sha256(html_bytes).hexdigest(),
                        captured_xhr=(
                            FetchedXHR(
                                url=f"https://api.example.org/data?key=sk-or-v1-leakedtoken1234567890&s={secret_val}",
                                method="GET",
                                status_code=200,
                                content_type="application/json",
                                raw_bytes=xhr_bytes,
                                body_sha256=hashlib.sha256(xhr_bytes).hexdigest(),
                            ),
                        ),
                    )
                ],
                fetched_at=now,
            )

            def _seed(conn: sqlite3.Connection) -> None:
                SourceRepository.insert(
                    conn,
                    SourceRow(
                        source_id="src_snap_url",
                        name="Snap URL Redaction",
                        seed_url="https://example.org/items",
                        active_spec_version=None,
                        graduation_state="scripted",
                        health_state="healthy",
                        baseline_established=True,
                        schema_locked=True,
                        created_at=now,
                        updated_at=now,
                    ),
                )
                SnapshotRepository.insert(conn, bundle)

            await app.state.db.run(_seed)

            # I1: GET /api/sources/{id}/snapshots scrubs DB secret & sk-or-v1 token!
            res_list = await c.get(
                "/api/sources/src_snap_url/snapshots",
                headers=LOCAL_READ_HEADERS,
            )
            assert res_list.status_code == 200
            doc_meta = res_list.json()["items"][0]["documents"][0]
            assert secret_val not in doc_meta["url"]
            assert REDACTED_TOKEN in doc_meta["url"]
            assert len(doc_meta["xhr_urls"]) == 1
            assert secret_val not in doc_meta["xhr_urls"][0]
            assert "sk-or-v1-leakedtoken1234567890" not in doc_meta["xhr_urls"][0]
            assert REDACTED_TOKEN in doc_meta["xhr_urls"][0]
