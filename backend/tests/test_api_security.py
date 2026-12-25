"""Tests for FastAPI app factory, 127.0.0.1 entrypoint, and localhost security guard."""

from __future__ import annotations

from collections.abc import AsyncIterator, MutableMapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from faren import __version__
from faren.__main__ import (
    DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S,
    DEFAULT_HOST,
    DEFAULT_PORT,
    _FarenUvicornServer,
    main,
    parse_args,
    validate_bind_host,
)
from faren.api.app import HealthResponse, create_app
from faren.api.security import (
    DEFAULT_ALLOWED_ORIGIN_PORTS,
    MUTATING_HTTP_METHODS,
    LocalhostGuardMiddleware,
    build_allowed_origin_ports,
)


@asynccontextmanager
async def _lifespan_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Run FastAPI lifespan startup/shutdown and yield a localhost-bound AsyncClient."""
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client,
    ):
        yield client


async def _send_raw_asgi_http(
    app: Any,
    *,
    method: str = "GET",
    path: str = "/api/health",
    headers: list[tuple[bytes, bytes]],
) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    """Invoke an ASGI app directly with raw headers (supports missing/duplicate headers)."""
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 54321),
        "server": ("127.0.0.1", 8000),
    }

    sent_status: int | None = None
    sent_headers: list[tuple[bytes, bytes]] = []
    body_chunks: list[bytes] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        nonlocal sent_status, sent_headers
        if message["type"] == "http.response.start":
            sent_status = int(message["status"])
            sent_headers = list(message.get("headers", []))
        elif message["type"] == "http.response.body":
            body_chunks.append(bytes(message.get("body", b"")))

    await app(scope, receive, send)
    assert sent_status is not None
    return sent_status, sent_headers, b"".join(body_chunks)


async def test_health_endpoint_accepts_localhost_and_127_and_reports_wal(tmp_path: Path) -> None:
    """GET /api/health accepts loopback Hosts and reports WAL mode and schema version."""
    db_file = tmp_path / "faren.db"
    app = create_app(db_path=db_file)

    async with _lifespan_client(app) as client:
        for host in (
            "127.0.0.1:8000",
            "localhost:8000",
            "[::1]:8000",
            "127.0.0.1",
            "localhost",
            "[::1]",
            "LOCALHOST:8000",
        ):
            response = await client.get("/api/health", headers={"Host": host})
            assert response.status_code == 200, (
                f"Host {host!r} unexpectedly returned {response.status_code}"
            )
            parsed = HealthResponse.model_validate(response.json())
            assert parsed.status == "ok"
            assert parsed.version == __version__
            assert parsed.db_journal_mode == "wal"
            assert parsed.schema_version == "0012_source_empty_since.sql"


@pytest.mark.parametrize(
    "bad_host",
    [
        "evil.example",
        "localhost.evil.com",
        "127.0.0.1.evil.com",
        "127.0.0.1:8000@evil.com",
        "evil@127.0.0.1:8000",
        "localhost.:8000",
        "127.0.0.1:",
        "127.0.0.1:0",
        "127.0.0.1:99999",
        "127.0.0.1/evil",
        "::1",
        "",
    ],
)
async def test_rejects_foreign_and_spoofed_host_headers(tmp_path: Path, bad_host: str) -> None:
    """Foreign, spoofed, malformed, or empty Host headers are rejected with 403."""
    app = create_app(db_path=tmp_path / "faren.db")

    async with _lifespan_client(app) as client:
        response = await client.get("/api/health", headers={"Host": bad_host})
        assert response.status_code == 403
        assert not any(k.lower().startswith("access-control-allow-") for k in response.headers)


async def test_rejects_missing_and_duplicate_headers_and_guards_websocket_raw_asgi() -> None:
    """Raw ASGI checks cover missing/duplicate headers, HEAD bodies, and WebSocket denial."""
    called = False

    async def ok_app(scope: Any, receive: Any, send: Any) -> None:
        nonlocal called
        called = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    guarded = LocalhostGuardMiddleware(ok_app)

    # Missing Host header
    status, headers, _ = await _send_raw_asgi_http(guarded, headers=[])
    assert status == 403
    assert not any(k.lower().startswith(b"access-control-allow-") for k, _ in headers)

    # Duplicate Host headers (request smuggling defense)
    status, _, _ = await _send_raw_asgi_http(
        guarded,
        headers=[(b"host", b"127.0.0.1:8000"), (b"host", b"evil.example")],
    )
    assert status == 403

    # Duplicate Origin headers (valid + evil)
    status, _, _ = await _send_raw_asgi_http(
        guarded,
        headers=[
            (b"host", b"127.0.0.1:8000"),
            (b"origin", b"http://127.0.0.1:5173"),
            (b"origin", b"http://evil.example"),
        ],
    )
    assert status == 403

    # Control characters / non-ASCII in Host
    status, _, _ = await _send_raw_asgi_http(
        guarded,
        headers=[(b"host", b"127.0.0.1\t:8000")],
    )
    assert status == 403

    # HEAD rejection must omit message body
    status, _, body = await _send_raw_asgi_http(
        guarded,
        method="HEAD",
        headers=[(b"host", b"evil.example")],
    )
    assert status == 403
    assert body == b""

    # Multiple Sec-Fetch-Site headers where one is cross-site
    status, _, _ = await _send_raw_asgi_http(
        guarded,
        headers=[
            (b"host", b"127.0.0.1:8000"),
            (b"sec-fetch-site", b"same-origin"),
            (b"sec-fetch-site", b"cross-site"),
        ],
    )
    assert status == 403

    # WebSocket scope with foreign Origin closes with policy violation (1008)
    ws_messages: list[MutableMapping[str, Any]] = []

    async def ws_receive() -> MutableMapping[str, Any]:
        return {"type": "websocket.connect"}

    async def ws_send(message: MutableMapping[str, Any]) -> None:
        ws_messages.append(message)

    await guarded(
        {
            "type": "websocket",
            "path": "/ws",
            "headers": [
                (b"host", b"127.0.0.1:8000"),
                (b"origin", b"http://evil.example"),
            ],
        },
        ws_receive,
        ws_send,
    )
    assert ws_messages == [
        {"type": "websocket.close", "code": 1008, "reason": "Forbidden Origin header"}
    ]
    assert called is False


@pytest.mark.parametrize(
    ("origin", "expected_status"),
    [
        ("http://evil.example", 403),
        ("https://evil.example", 403),
        ("http://localhost.evil.com", 403),
        ("http://localhost.evil.com:5173", 403),
        ("http://127.0.0.1.evil.com", 403),
        ("http://localhost:3000", 403),
        ("http://127.0.0.1:9999", 403),
        ("http://localhost", 403),
        ("http://127.0.0.1", 403),
        ("https://127.0.0.1:5173", 403),
        ("https://localhost:8000", 403),
        ("http://127.0.0.1:5173/extra", 403),
        ("http://127.0.0.1:5173@evil.com", 403),
        ("null", 403),
        ("file://", 403),
        ("", 403),
        ("http://127.0.0.1:5173", 200),
        ("http://localhost:5173", 200),
        ("http://127.0.0.1:8000", 200),
        ("http://localhost:8000", 200),
        ("http://[::1]:5173", 200),
        ("http://[::1]:8000", 200),
    ],
)
async def test_rejects_foreign_spoofed_and_non_allowlisted_port_origin_headers(
    tmp_path: Path,
    origin: str,
    expected_status: int,
) -> None:
    """Only http loopback Origins on explicit allowlisted ports are permitted."""
    assert DEFAULT_ALLOWED_ORIGIN_PORTS == frozenset({8000, 5173})
    app = create_app(db_path=tmp_path / "faren.db")

    async with _lifespan_client(app) as client:
        response = await client.get("/api/health", headers={"Origin": origin})
        assert response.status_code == expected_status
        assert not any(k.lower().startswith("access-control-allow-") for k in response.headers)


async def test_rejects_cross_site_sec_fetch_site_and_never_emits_cors_headers(
    tmp_path: Path,
) -> None:
    """Sec-Fetch-Site: cross-site returns 403; CORS headers are never emitted even on OPTIONS."""
    app = create_app(db_path=tmp_path / "faren.db")

    async with _lifespan_client(app) as client:
        for rejected_sfs in ("cross-site", "Cross-Site", " CROSS-SITE ", "same-origin, cross-site"):
            resp = await client.get("/api/health", headers={"Sec-Fetch-Site": rejected_sfs})
            assert resp.status_code == 403
            assert not any(k.lower().startswith("access-control-allow-") for k in resp.headers)

        for allowed_sfs in ("same-origin", "same-site", "none", "Same-Origin"):
            resp = await client.get("/api/health", headers={"Sec-Fetch-Site": allowed_sfs})
            assert resp.status_code == 200
            assert not any(k.lower().startswith("access-control-allow-") for k in resp.headers)

        # GET /api/health with allowed Origin must emit zero Access-Control-Allow-* headers
        get_resp = await client.get("/api/health", headers={"Origin": "http://127.0.0.1:5173"})
        assert get_resp.status_code == 200
        assert not any(k.lower().startswith("access-control-allow-") for k in get_resp.headers)

        # OPTIONS /api/health (preflight probe) must emit zero Access-Control-Allow-* headers
        options_resp = await client.options(
            "/api/health",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert options_resp.status_code == 405
        assert not any(k.lower().startswith("access-control-allow-") for k in options_resp.headers)

        # OPTIONS with foreign Origin is still rejected with 403 and zero CORS headers
        options_foreign = await client.options(
            "/api/health",
            headers={
                "Origin": "http://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert options_foreign.status_code == 403
        assert not any(
            k.lower().startswith("access-control-allow-") for k in options_foreign.headers
        )


def test_server_entrypoint_defaults_strictly_to_loopback_127_0_0_1(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """CLI defaults to 127.0.0.1:8000, refuses 0.0.0.0, and wires uvicorn cleanly."""
    assert DEFAULT_HOST == "127.0.0.1"
    assert DEFAULT_PORT == 8000

    default_args = parse_args([])
    assert default_args.host == "127.0.0.1"
    assert default_args.port == 8000
    assert default_args.db_path is None

    for allowed_host in ("127.0.0.1", "localhost", "::1"):
        parsed = parse_args(["--host", allowed_host, "--port", "8000"])
        assert parsed.host == allowed_host
        assert validate_bind_host(allowed_host) == allowed_host

    for forbidden_host in ("0.0.0.0", "::", "192.168.1.10", "evil.example", ""):
        with pytest.raises(ValueError, match="loopback"):
            validate_bind_host(forbidden_host)

        with pytest.raises(SystemExit) as exc_info:
            parse_args(["--host", forbidden_host])
        assert exc_info.value.code != 0
        captured = capsys.readouterr()
        assert "loopback" in captured.err.lower()

    recorded: dict[str, Any] = {}

    def fake_server_run(server: _FarenUvicornServer) -> None:
        recorded["server"] = server
        recorded["app"] = server.config.app
        recorded["host"] = server.config.host
        recorded["port"] = server.config.port
        recorded["timeout_graceful_shutdown"] = server.config.timeout_graceful_shutdown

    monkeypatch.setattr(_FarenUvicornServer, "run", fake_server_run)
    custom_db = tmp_path / "cli.db"
    main(["--db-path", str(custom_db), "--heartbeat-interval", "1.5"])
    assert isinstance(recorded["server"], _FarenUvicornServer)
    assert recorded["host"] == "127.0.0.1"
    assert recorded["port"] == 8000
    assert recorded["timeout_graceful_shutdown"] == DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S == 2
    assert recorded["app"].state.db_path == custom_db
    assert recorded["app"].state.heartbeat_interval_s == 1.5
    assert not custom_db.exists()


async def test_create_app_does_not_touch_filesystem_until_lifespan_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-Flight Ruling: create_app(db_path=None).openapi() creates zero files on disk."""
    uncreated_dir = tmp_path / "should_not_exist"
    uncreated_db = uncreated_dir / "faren.db"
    monkeypatch.setenv("FAREN_DB_PATH", str(uncreated_db))

    app = create_app(db_path=None, allowed_origin_ports=frozenset({9000}))
    schema = app.openapi()

    assert not uncreated_dir.exists()
    assert not uncreated_db.exists()
    assert "/api/health" in schema["paths"]
    assert "HealthResponse" in schema["components"]["schemas"]

    # Custom allowed_origin_ports is enforced once lifespan starts
    async with _lifespan_client(app) as client:
        assert uncreated_db.exists()
        assert (
            await client.get("/api/health", headers={"Origin": "http://127.0.0.1:9000"})
        ).status_code == 200
        assert (
            await client.get("/api/health", headers={"Origin": "http://127.0.0.1:5173"})
        ).status_code == 403

    with pytest.raises(ValueError, match="heartbeat_interval_s"):
        create_app(heartbeat_interval_s=0.0)
    with pytest.raises(ValueError, match="allowed origin port"):
        create_app(allowed_origin_ports=frozenset({0}))


async def test_openapi_json_is_served_while_cdn_docs_and_redoc_are_disabled(
    tmp_path: Path,
) -> None:
    """MINOR (3): /docs and /redoc return 404 (no CDN assets) while /openapi.json returns 200."""
    app = create_app(db_path=tmp_path / "faren.db")

    async with _lifespan_client(app) as client:
        openapi_resp = await client.get("/openapi.json")
        assert openapi_resp.status_code == 200
        assert "/api/health" in openapi_resp.json()["paths"]

        docs_resp = await client.get("/docs")
        assert docs_resp.status_code == 404

        redoc_resp = await client.get("/redoc")
        assert redoc_resp.status_code == 404


def test_build_allowed_origin_ports_and_cli_bind_port_wiring(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """build_allowed_origin_ports validates bounds and CLI passes --port as bind_port."""
    assert MUTATING_HTTP_METHODS == frozenset({"POST", "PUT", "PATCH", "DELETE"})
    assert build_allowed_origin_ports(8000) == frozenset({8000, 5173})
    assert build_allowed_origin_ports(8081) == frozenset({8081, 5173})
    assert build_allowed_origin_ports(5173) == frozenset({5173})
    assert build_allowed_origin_ports(8081, dev_ui_port=3000) == frozenset({8081, 3000})

    for invalid_port in (0, -1, 65536, True, False):
        with pytest.raises(ValueError):
            build_allowed_origin_ports(invalid_port)
        with pytest.raises(ValueError):
            build_allowed_origin_ports(8000, dev_ui_port=invalid_port)
        with pytest.raises(ValueError, match="bind_port"):
            create_app(bind_port=invalid_port)

    recorded: dict[str, Any] = {}

    def fake_server_run(server: _FarenUvicornServer) -> None:
        recorded["app"] = server.config.app
        recorded["port"] = server.config.port

    monkeypatch.setattr(_FarenUvicornServer, "run", fake_server_run)
    custom_db = tmp_path / "dynamic-port.db"
    main(["--port", "8081", "--db-path", str(custom_db)])
    assert recorded["port"] == 8081
    assert recorded["app"].state.bind_port == 8081
    assert recorded["app"].state.allowed_origin_ports == frozenset({8081, 5173})


async def test_mutating_post_requires_origin_and_json_content_type(tmp_path: Path) -> None:
    """Mutating methods require allowlisted Origin AND exact application/json Content-Type."""
    from datetime import UTC, datetime

    from faren.api.dto import RunTriggerResponse
    from faren.fetch.http_fetcher import FetchedDocument
    from faren.sources.builtin_extractors import build_fixture_announcements_spec
    from faren.sources.models import FetchPlan
    from faren.sources.orchestrator import SourceRunOrchestrator
    from faren.storage.repositories import SourceRepository, SourceRow, SourceSpecRepository

    sample_html = (
        b"<html><body><section id='announcements-list'>"
        b"<article class='announcement-card' data-id='ann-1'>"
        b"<h3 class='announcement-title'>"
        b"<a class='announcement-link' href='/a/1'>Grant One</a></h3>"
        b"<span class='announcement-deadline'>2026-06-01</span>"
        b"<span class='announcement-stipend'>1200</span>"
        b"</article></section></body></html>"
    )

    class _StubFetcher:
        async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
            import hashlib

            return [
                FetchedDocument(
                    url=plan.seed_urls[0],
                    status_code=200,
                    content_type="text/html; charset=utf-8",
                    raw_bytes=sample_html,
                    sha256=hashlib.sha256(sample_html).hexdigest(),
                )
            ]

    async def _seed_source(app: FastAPI) -> None:
        now = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        spec = build_fixture_announcements_spec("http://127.0.0.1:8765/announcements")
        source = SourceRow(
            source_id="src_1",
            name="Scholarships",
            seed_url="http://127.0.0.1:8765/announcements",
            active_spec_version=1,
            graduation_state="scripted",
            created_at=now,
            updated_at=now,
        )

        def _insert(conn: Any) -> None:
            SourceRepository.insert(conn, source)
            SourceSpecRepository.insert(conn, source.source_id, spec, created_at=now)

        await app.state.db.run(_insert)
        app.state.orchestrator = SourceRunOrchestrator(
            db=app.state.db,
            fetcher=_StubFetcher(),
            snapshot_store=app.state.snapshot_store,
            sandbox_runner=app.state.sandbox_runner,
            event_publisher=app.state.event_bus,
        )

    app = create_app(db_path=tmp_path / "faren.db")
    async with _lifespan_client(app) as client:
        await _seed_source(app)

        # POST without Origin (even with Sec-Fetch-Site: same-site + JSON) -> 403
        no_origin = await client.post(
            "/api/sources/src_1/run",
            headers={
                "Sec-Fetch-Site": "same-site",
                "Content-Type": "application/json",
            },
            content=b"{}",
        )
        assert no_origin.status_code == 403
        assert not any(k.lower().startswith("access-control-allow-") for k in no_origin.headers)

        # POST with foreign Origin AND non-JSON Content-Type -> 403 (Origin checked before 415)
        foreign_origin = await client.post(
            "/api/sources/src_1/run",
            headers={
                "Origin": "http://evil.example",
                "Content-Type": "text/plain",
            },
            content=b"{}",
        )
        assert foreign_origin.status_code == 403
        assert not any(
            k.lower().startswith("access-control-allow-") for k in foreign_origin.headers
        )

        # POST with valid Origin + Sec-Fetch-Site: cross-site -> 403
        cross_site = await client.post(
            "/api/sources/src_1/run",
            headers={
                "Origin": "http://localhost:5173",
                "Sec-Fetch-Site": "cross-site",
                "Content-Type": "application/json",
            },
            content=b"{}",
        )
        assert cross_site.status_code == 403

        # POST with valid Origin but missing Content-Type -> 415 JSON
        missing_ct = await client.post(
            "/api/sources/src_1/run",
            headers={"Origin": "http://localhost:5173"},
            content=b"{}",
        )
        assert missing_ct.status_code == 415
        assert missing_ct.headers["content-type"].startswith("application/json")
        assert "detail" in missing_ct.json()
        assert not any(k.lower().startswith("access-control-allow-") for k in missing_ct.headers)

        # POST with valid Origin but non-JSON Content-Type -> 415 JSON
        for bad_ct in (
            "text/plain",
            "text/plain; charset=utf-8",
            "application/x-www-form-urlencoded",
            "multipart/form-data; boundary=abc",
            "application/json+ld",
            "application/json, text/plain",
            "",
        ):
            bad_ct_resp = await client.post(
                "/api/sources/src_1/run",
                headers={
                    "Origin": "http://localhost:5173",
                    "Content-Type": bad_ct,
                },
                content=b"{}",
            )
            assert bad_ct_resp.status_code == 415, f"Expected 415 for Content-Type={bad_ct!r}"
            assert bad_ct_resp.headers["content-type"].startswith("application/json")
            assert not any(
                k.lower().startswith("access-control-allow-") for k in bad_ct_resp.headers
            )

        # POST with valid Origin + application/json (and charset variants) + "{}" -> 200
        for good_ct in (
            "application/json",
            "application/json; charset=utf-8",
            "APPLICATION/JSON; Charset=UTF-8",
        ):
            ok_resp = await client.post(
                "/api/sources/src_1/run",
                headers={
                    "Origin": "http://localhost:5173",
                    "Content-Type": good_ct,
                },
                content=b"{}",
            )
            assert ok_resp.status_code == 200, f"Expected 200 for Content-Type={good_ct!r}"
            parsed = RunTriggerResponse.model_validate(ok_resp.json())
            assert parsed.source_id == "src_1"
            assert parsed.status == "ok"
            assert parsed.records_extracted == 1
            assert not any(k.lower().startswith("access-control-allow-") for k in ok_resp.headers)

    # All 4 mutating methods + duplicate Content-Type via raw ASGI middleware
    invoked_methods: list[str] = []

    async def echo_app(scope: Any, receive: Any, send: Any) -> None:
        invoked_methods.append(str(scope.get("method")))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    guarded = LocalhostGuardMiddleware(echo_app)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        # Missing Origin with Sec-Fetch-Site: same-site -> 403
        st, hdrs, _ = await _send_raw_asgi_http(
            guarded,
            method=method,
            path="/api/mutate",
            headers=[
                (b"host", b"127.0.0.1:8000"),
                (b"sec-fetch-site", b"same-site"),
                (b"content-type", b"application/json"),
            ],
        )
        assert st == 403
        assert not any(k.lower().startswith(b"access-control-allow-") for k, _ in hdrs)

        # Duplicate Content-Type headers -> 415
        st, _, _ = await _send_raw_asgi_http(
            guarded,
            method=method,
            path="/api/mutate",
            headers=[
                (b"host", b"127.0.0.1:8000"),
                (b"origin", b"http://127.0.0.1:5173"),
                (b"content-type", b"application/json"),
                (b"content-type", b"text/plain"),
            ],
        )
        assert st == 415

        # Valid Origin + application/json -> 200
        st, _, _ = await _send_raw_asgi_http(
            guarded,
            method=method,
            path="/api/mutate",
            headers=[
                (b"host", b"127.0.0.1:8000"),
                (b"origin", b"http://127.0.0.1:5173"),
                (b"content-type", b"application/json; charset=utf-8"),
            ],
        )
        assert st == 200

    assert invoked_methods == ["POST", "PUT", "PATCH", "DELETE"]

    # Dynamic bind_port=8081 allows Origin http://127.0.0.1:8081 and rejects http://127.0.0.1:8000
    dyn_app = create_app(db_path=tmp_path / "dynamic.db", bind_port=8081)
    transport = httpx.ASGITransport(app=dyn_app)
    async with (
        dyn_app.router.lifespan_context(dyn_app),
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8081") as dyn_client,
    ):
        await _seed_source(dyn_app)
        allowed_post = await dyn_client.post(
            "/api/sources/src_1/run",
            headers={
                "Origin": "http://127.0.0.1:8081",
                "Content-Type": "application/json",
            },
            content=b"{}",
        )
        assert allowed_post.status_code == 200

        allowed_dev_ui = await dyn_client.post(
            "/api/sources/src_1/run",
            headers={
                "Origin": "http://localhost:5173",
                "Content-Type": "application/json",
            },
            content=b"{}",
        )
        assert allowed_dev_ui.status_code == 200

        rejected_default_port = await dyn_client.post(
            "/api/sources/src_1/run",
            headers={
                "Origin": "http://127.0.0.1:8000",
                "Content-Type": "application/json",
            },
            content=b"{}",
        )
        assert rejected_default_port.status_code == 403

        rejected_get_default_port = await dyn_client.get(
            "/api/health",
            headers={"Origin": "http://127.0.0.1:8000"},
        )
        assert rejected_get_default_port.status_code == 403


async def test_m2c_mutating_routes_enforce_localhost_write_guard(tmp_path: Path) -> None:
    """All M2c mutating POST/DELETE routes reject missing/foreign Origin (403) and non-JSON (415)."""  # noqa: E501
    app = create_app(db_path=tmp_path / "m2c_guard.db")
    routes: list[tuple[str, str, bytes]] = [
        ("POST", "/api/sources/explore", b'{"name":"X","seed_url":"https://example.org"}'),
        ("POST", "/api/explore-sessions/exp_1/approve", b"{}"),
        ("POST", "/api/explore-sessions/exp_1/reject", b"{}"),
        ("POST", "/api/sources/src_1/re-explore", b"{}"),
        ("POST", "/api/sources/src_1/replay", b'{"bundle_id":"bnd_1"}'),
        ("DELETE", "/api/sources/src_1", b""),
    ]

    async with _lifespan_client(app) as client:
        for method, path, body in routes:
            spoofed_host = await client.request(
                method,
                path,
                headers={
                    "Host": "evil.example",
                    "Origin": "http://127.0.0.1:5173",
                    "Content-Type": "application/json",
                },
                content=body,
            )
            assert spoofed_host.status_code == 403, f"{method} {path} spoofed Host"
            assert not any(
                k.lower().startswith("access-control-allow-") for k in spoofed_host.headers
            )

            no_origin = await client.request(
                method,
                path,
                headers={"Sec-Fetch-Site": "same-site", "Content-Type": "application/json"},
                content=body,
            )
            assert no_origin.status_code == 403, f"{method} {path}"
            assert not any(k.lower().startswith("access-control-allow-") for k in no_origin.headers)

            no_ct = await client.request(
                method,
                path,
                headers={"Origin": "http://127.0.0.1:5173"},
                content=body,
            )
            assert no_ct.status_code == 415, f"{method} {path}"
            assert not any(k.lower().startswith("access-control-allow-") for k in no_ct.headers)

            allowed = await client.request(
                method,
                path,
                headers={
                    "Origin": "http://127.0.0.1:5173",
                    "Content-Type": "application/json",
                },
                content=body,
            )
            assert allowed.status_code not in (403, 415), (
                f"{method} {path} -> {allowed.status_code}"
            )


async def test_m3_mutating_routes_enforce_localhost_write_guard(tmp_path: Path) -> None:
    """All M3 mutating POST/PATCH/DELETE routes reject missing/foreign Origin (403) and non-JSON (415)."""  # noqa: E501
    app = create_app(db_path=tmp_path / "m3_guard.db")
    routes: list[tuple[str, str, bytes]] = [
        ("POST", "/api/radars", b'{"name":"Burs Radari"}'),
        ("PATCH", "/api/radars/rad_1", b'{"name":"Guncel"}'),
        ("DELETE", "/api/radars/rad_1", b""),
        ("POST", "/api/radars/rad_1/run", b"{}"),
        ("PATCH", "/api/sources/src_1/schedule", b'{"schedule_enabled":true}'),
        ("POST", "/api/alerts/alt_1/read", b"{}"),
        ("POST", "/api/alerts/read-all", b"{}"),
        ("POST", "/api/feedback", b'{"source_id":"src_1","record_key":"k1","vote":"up"}'),
        ("DELETE", "/api/feedback/fbk_1", b""),
    ]

    async with _lifespan_client(app) as client:
        for method, path, body in routes:
            spoofed_host = await client.request(
                method,
                path,
                headers={
                    "Host": "evil.example",
                    "Origin": "http://127.0.0.1:5173",
                    "Content-Type": "application/json",
                },
                content=body,
            )
            assert spoofed_host.status_code == 403, f"{method} {path} spoofed Host"
            assert not any(
                k.lower().startswith("access-control-allow-") for k in spoofed_host.headers
            )

            no_origin = await client.request(
                method,
                path,
                headers={"Sec-Fetch-Site": "same-site", "Content-Type": "application/json"},
                content=body,
            )
            assert no_origin.status_code == 403, f"{method} {path} missing Origin"
            assert not any(k.lower().startswith("access-control-allow-") for k in no_origin.headers)

            foreign_origin = await client.request(
                method,
                path,
                headers={"Origin": "http://evil.example", "Content-Type": "application/json"},
                content=body,
            )
            assert foreign_origin.status_code == 403, f"{method} {path} foreign Origin"
            assert not any(
                k.lower().startswith("access-control-allow-") for k in foreign_origin.headers
            )

            no_ct = await client.request(
                method,
                path,
                headers={"Origin": "http://127.0.0.1:5173"},
                content=body,
            )
            assert no_ct.status_code == 415, f"{method} {path} missing Content-Type"
            assert not any(k.lower().startswith("access-control-allow-") for k in no_ct.headers)

            bad_ct = await client.request(
                method,
                path,
                headers={
                    "Origin": "http://127.0.0.1:5173",
                    "Content-Type": "text/plain",
                },
                content=body,
            )
            assert bad_ct.status_code == 415, f"{method} {path} non-JSON Content-Type"
            assert not any(k.lower().startswith("access-control-allow-") for k in bad_ct.headers)

            allowed = await client.request(
                method,
                path,
                headers={
                    "Origin": "http://127.0.0.1:5173",
                    "Content-Type": "application/json",
                },
                content=body,
            )
            assert allowed.status_code not in (403, 415, 405), (
                f"{method} {path} -> {allowed.status_code}"
            )
            assert not any(k.lower().startswith("access-control-allow-") for k in allowed.headers)


async def test_m4a_rebaseline_route_enforces_localhost_write_guard(tmp_path: Path) -> None:
    """POST /api/sources/{id}/rebaseline enforces Host/Origin/Content-Type write guards."""
    app = create_app(db_path=tmp_path / "m4a_rebaseline_guard.db")
    path = "/api/sources/src_missing/rebaseline"
    body = b'{"confirm":true}'

    async with _lifespan_client(app) as client:
        spoofed_host = await client.post(
            path,
            headers={
                "Host": "evil.example",
                "Origin": "http://127.0.0.1:5173",
                "Content-Type": "application/json",
            },
            content=body,
        )
        assert spoofed_host.status_code == 403
        assert not any(k.lower().startswith("access-control-allow-") for k in spoofed_host.headers)

        no_origin = await client.post(
            path,
            headers={"Sec-Fetch-Site": "same-site", "Content-Type": "application/json"},
            content=body,
        )
        assert no_origin.status_code == 403
        assert not any(k.lower().startswith("access-control-allow-") for k in no_origin.headers)

        foreign_origin = await client.post(
            path,
            headers={"Origin": "http://evil.example", "Content-Type": "application/json"},
            content=body,
        )
        assert foreign_origin.status_code == 403
        assert not any(
            k.lower().startswith("access-control-allow-") for k in foreign_origin.headers
        )

        cross_site = await client.post(
            path,
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Sec-Fetch-Site": "cross-site",
                "Content-Type": "application/json",
            },
            content=body,
        )
        assert cross_site.status_code == 403

        no_ct = await client.post(
            path,
            headers={"Origin": "http://127.0.0.1:5173"},
            content=body,
        )
        assert no_ct.status_code == 415
        assert not any(k.lower().startswith("access-control-allow-") for k in no_ct.headers)

        bad_ct = await client.post(
            path,
            headers={"Origin": "http://127.0.0.1:5173", "Content-Type": "text/plain"},
            content=body,
        )
        assert bad_ct.status_code == 415
        assert not any(k.lower().startswith("access-control-allow-") for k in bad_ct.headers)

        # Valid Origin + JSON passes middleware and reaches the rebaseline handler.
        allowed = await client.post(
            path,
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Content-Type": "application/json",
            },
            content=body,
        )
        assert allowed.status_code == 404
        assert "Source not found" in allowed.json()["detail"]
        assert not any(k.lower().startswith("access-control-allow-") for k in allowed.headers)

        # Missing/false confirm reaches Pydantic validation (422) after passing write guard.
        unconfirmed = await client.post(
            path,
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Content-Type": "application/json",
            },
            content=b'{"confirm":false}',
        )
        assert unconfirmed.status_code == 422
