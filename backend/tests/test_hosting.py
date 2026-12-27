"""Self-hosted mode: settings, sessions, sign-in and which paths stay closed."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from faren.api.app import create_app
from faren.hosting import (
    MAX_FAILED_SIGN_INS,
    SESSION_TTL_S,
    HostingConfigError,
    HostingSettings,
    SessionSigner,
    load_or_create_salt,
    normalize_public_origin,
)
from faren.sandbox.docker_config import DockerSandboxConfig, build_docker_argv

PASSWORD = "correct horse battery"
PUBLIC = "https://faren.example.com"


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@asynccontextmanager
async def _client(app: FastAPI, base_url: str = PUBLIC) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=base_url) as client:
            yield client


def _app(tmp_path: Path, clock: Clock | None = None) -> FastAPI:
    ui_dir = tmp_path / "ui"
    ui_dir.mkdir()
    (ui_dir / "index.html").write_text("<title>FarenAI</title>")
    return create_app(
        db_path=tmp_path / "data" / "faren.db",
        session_signer=SessionSigner(PASSWORD, b"s" * 32, clock=clock or Clock()),
        public_origins={PUBLIC, "http://localhost:8420"},
        ui_dir=ui_dir,
    )


async def _sign_in(client: httpx.AsyncClient, password: str = PASSWORD) -> httpx.Response:
    return await client.post(
        "/api/auth/sign-in",
        json={"password": password},
        headers={"Origin": str(client.base_url).rstrip("/")},
    )


async def test_every_api_route_is_closed_until_sign_in(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with _client(app) as client:
        paths = {p for p in app.openapi()["paths"] if p.startswith("/api")}
        assert len(paths) > 30
        for path in sorted(paths):
            response = await client.get(path.replace("{", "").replace("}", ""))
            assert response.status_code == 401, path
        assert (await client.get("/openapi.json")).status_code == 401
        write = await client.post("/api/sources", json={}, headers={"Origin": PUBLIC})
        assert write.status_code == 401

        signed = await _sign_in(client)
        assert signed.status_code == 204
        cookie = signed.headers["set-cookie"]
        assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
        assert (await client.get("/api/sources")).status_code == 200


async def test_interface_and_health_open_without_session(tmp_path: Path) -> None:
    async with _client(_app(tmp_path)) as client:
        page = await client.get("/", headers={"Sec-Fetch-Site": "cross-site"})
        assert page.status_code == 200 and "FarenAI" in page.text
        assert page.headers["x-frame-options"] == "DENY"
        assert (await client.get("/healthz")).json() == {"status": "ok"}
        assert (await client.get("/api/auth/status")).json() == {
            "required": True,
            "signed_in": False,
        }
        for path in ("/../data/faren.db", "/%2e%2e/data/faren.db", "/..%2fdata/faren.db"):
            assert (await client.get(path)).status_code == 404


async def test_wrong_password_is_refused_and_attempts_are_limited(tmp_path: Path) -> None:
    clock = Clock()
    async with _client(_app(tmp_path, clock)) as client:
        for _ in range(MAX_FAILED_SIGN_INS):
            assert (await _sign_in(client, "wrong")).status_code == 403
        blocked = await _sign_in(client)
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) > 0
        clock.now += 61
        assert (await _sign_in(client)).status_code == 204


async def test_foreign_host_and_origin_are_refused(tmp_path: Path) -> None:
    async with _client(_app(tmp_path)) as client:
        assert (await client.get("/", headers={"Host": "evil.example"})).status_code == 403
        for origin in ("https://evil.example", "http://faren.example.com", "null"):
            response = await client.post(
                "/api/auth/sign-in", json={"password": PASSWORD}, headers={"Origin": origin}
            )
            assert response.status_code == 403, origin
        api = await client.get("/api/auth/status", headers={"Sec-Fetch-Site": "cross-site"})
        assert api.status_code == 403


async def test_tunnel_address_works_without_https(tmp_path: Path) -> None:
    async with _client(_app(tmp_path), "http://localhost:8420") as client:
        signed = await _sign_in(client)
        assert signed.status_code == 204
        assert "Secure" not in signed.headers["set-cookie"]
        assert (await client.get("/api/sources")).status_code == 200
        out = await client.post(
            "/api/auth/sign-out", json={}, headers={"Origin": "http://localhost:8420"}
        )
        assert out.status_code == 204
        assert (await client.get("/api/sources")).status_code == 401


async def test_desktop_version_needs_no_sign_in(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "faren.db")
    async with _client(app, "http://127.0.0.1:8000") as client:
        assert (await client.get("/api/auth/status")).json() == {
            "required": False,
            "signed_in": True,
        }
        assert (await client.get("/api/sources")).status_code == 200
        assert (await client.get("/healthz")).status_code == 404


def test_public_address_without_sign_in_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="session_signer"):
        create_app(db_path=tmp_path / "faren.db", public_origins={PUBLIC})


def test_sessions_expire_and_end_when_the_password_changes() -> None:
    clock = Clock()
    signer = SessionSigner(PASSWORD, b"s" * 32, clock=clock)
    session = signer.sign_in(PASSWORD)
    assert session is not None and signer.verify(session)
    assert SessionSigner(PASSWORD, b"s" * 32, clock=clock).verify(session)
    assert not SessionSigner("another password", b"s" * 32, clock=clock).verify(session)
    expiry, rest = session.split(".", 1)
    for forged in ("", ".", "x", f"{int(expiry) + 1}.{rest}", session + "é", session[:-1]):
        assert not signer.verify(forged)
    clock.now += SESSION_TTL_S
    assert not signer.verify(session)


def test_settings_need_a_password_and_an_address() -> None:
    env = {"FAREN_PASSWORD": PASSWORD, "FAREN_PUBLIC_URL": f"{PUBLIC}/, http://localhost:8420"}
    settings = HostingSettings.from_env(env)
    assert settings.public_origins == {PUBLIC, "http://localhost:8420"}
    assert PASSWORD not in repr(settings)
    for broken in (
        {**env, "FAREN_PASSWORD": "short"},
        {**env, "FAREN_PUBLIC_URL": ""},
        {**env, "FAREN_UI_DIR": "/nonexistent"},
    ):
        with pytest.raises(HostingConfigError):
            HostingSettings.from_env(broken)


@pytest.mark.parametrize(
    "url", ["faren.example.com", "ftp://a.example", "https://a.example/x", "https://u:p@a.example"]
)
def test_bad_public_address_is_refused(url: str) -> None:
    with pytest.raises(HostingConfigError):
        normalize_public_origin(url)


def test_default_port_is_dropped_like_browsers_do() -> None:
    assert normalize_public_origin("HTTPS://Faren.Example.com:443/") == PUBLIC


def test_salt_is_private_and_kept(tmp_path: Path) -> None:
    path = tmp_path / "data" / "session_salt"
    salt = load_or_create_salt(path)
    assert load_or_create_salt(path) == salt
    assert path.stat().st_mode & 0o777 == 0o600


def test_process_limits_replace_ignored_container_limits(tmp_path: Path) -> None:
    def argv(env: dict[str, str]) -> list[str]:
        return build_docker_argv(
            container_name="faren-sb-run",
            verified_image_id="sha256:" + "a" * 64,
            run_dir=tmp_path / "run",
            config=DockerSandboxConfig.from_env(tmp_path, env=env),
        )

    limited = argv({"FAREN_SANDBOX_RLIMITS": "1"})
    assert "data=536870912:536870912" in limited
    assert "nproc=512:512" in limited
    assert not [arg for arg in argv({}) if arg.startswith(("data=", "nproc="))]
