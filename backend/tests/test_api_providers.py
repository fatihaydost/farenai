"""Providers connected in Settings: keys, connection check, model lists, free-only switch."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from faren import providers
from faren.api import providers_router
from faren.api.app import create_app
from faren.llm.fake import FakeLLM
from faren.llm.model_config import are_paid_models_allowed, default_free_router_config
from faren.llm.router import LLMRouter
from faren.providers import ProviderUnreachableError, fetch_models

ORIGIN = {"Origin": "http://127.0.0.1:8000", "Content-Type": "application/json"}
KEY = "sk-or-v1-SYNTHETIC-STORED-KEY"
OPENROUTER_MODELS = {
    "data": [
        {
            "id": "deepseek/deepseek-v4.1-flash",
            "name": "DeepSeek: DeepSeek V4.1 Flash",
            "context_length": 1048576,
            "pricing": {"prompt": "0.00000005", "completion": "0.00000024"},
            "supported_parameters": ["reasoning", "response_format"],
        },
        {
            "id": "nvidia/nemotron-3.5-super-vl:free",
            "name": "NVIDIA: Nemotron 3.5 Super VL (free)",
            "context_length": 1000000,
            "pricing": {"prompt": "0", "completion": "0"},
            "supported_parameters": ["reasoning"],
        },
        {"id": "deepseek/deepseek-v4.1-flash:batch", "name": "Batch"},
        {"id": "~deepseek/latest", "name": "Alias"},
    ]
}


def answer(seen: list[httpx.Request]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/key"):
            good = request.headers.get("authorization") == f"Bearer {KEY}"
            return httpx.Response(200 if good else 401, json={"data": {}})
        if request.url.host == "openrouter.ai":
            return httpx.Response(200, json=OPENROUTER_MODELS)
        return httpx.Response(200, json={"data": [{"id": "qwen3:8b"}]})

    return httpx.MockTransport(handle)


class _Sandbox:
    async def run(self, *_: Any, **__: Any) -> Any:
        raise AssertionError("not used")


@pytest.fixture
async def setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, LLMRouter, list[httpx.Request], Path]]:
    monkeypatch.delenv("FAREN_ALLOW_PAID_MODELS", raising=False)
    seen: list[httpx.Request] = []

    async def fetch(*args: Any, **kwargs: Any) -> Any:
        return await fetch_models(*args, **kwargs, transport=answer(seen))

    monkeypatch.setattr(providers_router, "fetch_models", fetch)
    router = LLMRouter(default_free_router_config(api_key="sk-or-v1-FROM-FILE"), FakeLLM())
    app = create_app(
        db_path=tmp_path / "p.db",
        master_key_path=tmp_path / "master.key",
        bind_port=8000,
        sandbox_runner=_Sandbox(),  # type: ignore[arg-type]
        llm=router,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000", headers=ORIGIN
        ) as client:
            yield client, router, seen, tmp_path / "p.db"
    assert are_paid_models_allowed() is False


async def test_model_list_is_cleaned_and_free_models_come_first() -> None:
    models, _ = await fetch_models(
        "openrouter", "https://openrouter.ai/api/v1/", KEY, transport=answer([])
    )
    assert [(m.name, m.is_free) for m in models] == [
        ("Nemotron 3.5 Super VL", True),
        ("DeepSeek V4.1 Flash", False),
    ]
    assert models[0].extra_body == {"reasoning": {"enabled": False}}
    assert models[0].response_format_mode == "prompt_fenced"
    assert (models[1].prompt_usd_per_m, models[1].completion_usd_per_m) == (0.05, 0.24)
    with pytest.raises(ProviderUnreachableError) as refused:
        await fetch_models(
            "openrouter",
            "https://openrouter.ai/api/v1",
            "wrong",
            check_key=True,
            transport=answer([]),
        )
    assert refused.value.reason == "key"


async def test_key_is_stored_encrypted_and_reaches_the_running_router(setup: Any) -> None:
    client, router, _, db_path = setup
    before = (await client.get("/api/providers")).json()
    assert [(p["name"], p["key_source"]) for p in before["items"]] == [("OpenRouter", "file")]
    assert before["free_only"] is True

    saved = await client.post("/api/providers", json={"preset": "openrouter", "api_key": KEY})
    assert saved.status_code == 201, saved.text
    assert saved.json()["restart_required"] is False
    assert saved.json()["provider"]["key_source"] == "stored"
    assert KEY not in saved.text
    assert KEY.encode() not in db_path.read_bytes()
    assert router.config.chains["explorer"][0].api_key.get_secret_value() == KEY

    # Without a key in the form the stored one is checked; a wrong one is refused.
    body = {"preset": "openrouter", "provider_id": "openrouter"}
    good = (await client.post("/api/providers/check", json=body)).json()
    assert (good["ok"], good["model_count"], good["free_count"]) == (True, 2, 1)
    bad = (await client.post("/api/providers/check", json={**body, "api_key": "x"})).json()
    assert (bad["ok"], bad["reason"]) == (False, "key")

    # Deleting the stored key falls back to the one from the file.
    left = (await client.delete("/api/providers/openrouter")).json()
    assert [p["key_source"] for p in left["items"]] == ["file"]
    assert router.config.chains["explorer"][0].api_key.get_secret_value() == "sk-or-v1-FROM-FILE"


async def test_local_provider_serves_a_role_and_cannot_be_deleted_while_used(setup: Any) -> None:
    client, router, _, _ = setup
    created = await client.post(
        "/api/providers",
        json={"preset": "local", "name": "Ollama", "base_url": "http://127.0.0.1:11434/v1/"},
    )
    provider = created.json()["provider"]
    models = (await client.get(f"/api/providers/{provider['provider_id']}/models")).json()
    assert [(m["model"], m["is_free"]) for m in models["models"]] == [("qwen3:8b", True)]

    target = {
        "target_name": "main",
        "priority": 1,
        "provider": "openai_compat",
        "model": "qwen3:8b",
        "base_url": provider["base_url"],
    }
    put = await client.put("/api/model-configs/analyst", json={"targets": [target]})
    assert put.status_code == 200, put.text
    assert router.config.chains["analyst"][0].model == "qwen3:8b"
    refused = await client.delete(f"/api/providers/{provider['provider_id']}")
    assert (refused.status_code, "analyst" in refused.text) == (409, True)

    # Back to the built-in models, the provider is free to go.
    reset = (await client.delete("/api/model-configs/analyst")).json()
    assert (reset["source"], len(reset["targets"])) == ("default", 2)
    assert router.config.chains["analyst"][0].model.endswith(":free")
    gone = await client.delete(f"/api/providers/{provider['provider_id']}")
    assert [p["name"] for p in gone.json()["items"]] == ["OpenRouter"]


async def test_addresses_that_could_leak_a_key_are_refused(setup: Any) -> None:
    client, _, seen, _ = setup
    for base_url in (
        "http://example.org/v1",
        "https://10.0.0.5/v1",
        "https://user:pw@example.org/v1",
        "http://127.0.0.1:8000/v1",
    ):
        body = {"preset": "custom", "base_url": base_url, "api_key": KEY}
        assert (await client.post("/api/providers", json=body)).status_code == 422
        assert (await client.post("/api/providers/check", json=body)).status_code == 422
    assert (await client.post("/api/providers", json={"preset": "custom"})).status_code == 422

    # A stored key is never tried against another address, and OpenRouter's address is fixed.
    await client.post("/api/providers", json={"preset": "openrouter", "api_key": KEY})
    seen.clear()
    await client.post(
        "/api/providers/check",
        json={
            "preset": "custom",
            "provider_id": "openrouter",
            "base_url": "https://attacker.example/v1",
        },
    )
    await client.post(
        "/api/providers/check",
        json={
            "preset": "openrouter",
            "provider_id": "openrouter",
            "base_url": "https://attacker.example/v1",
        },
    )
    hosts = {request.url.host for request in seen if "authorization" in request.headers}
    assert hosts == {"openrouter.ai"}


async def test_free_only_switch_opens_paid_models_and_will_not_close_over_one(setup: Any) -> None:
    client, _, _, _ = setup
    paid = {
        "target_name": "main",
        "priority": 1,
        "provider": "openrouter",
        "model": "deepseek/deepseek-v4.1-flash",
    }
    assert (
        await client.put("/api/model-configs/analyst", json={"targets": [paid]})
    ).status_code == 422
    opened = await client.put("/api/model-policy", json={"free_only": False})
    assert opened.json()["free_only"] is False
    assert (
        await client.put("/api/model-configs/analyst", json={"targets": [paid]})
    ).status_code == 200
    closed = await client.put("/api/model-policy", json={"free_only": True})
    assert (closed.status_code, "analyst" in closed.text) == (409, True)
    assert are_paid_models_allowed() is True

    await client.put(
        "/api/model-configs/analyst",
        json={"targets": [{**paid, "model": "nvidia/nemotron-3.5-super-vl:free"}]},
    )
    assert (await client.put("/api/model-policy", json={"free_only": True})).status_code == 200
    assert are_paid_models_allowed() is False


async def test_provider_writes_need_the_local_origin(setup: Any) -> None:
    client, _, _, _ = setup
    refused = await client.post(
        "/api/providers",
        json={"preset": "local"},
        headers={"Origin": "https://evil.example"},
    )
    assert refused.status_code == 403


def test_records_of_another_master_key_do_not_break_startup() -> None:
    record = providers.ProviderRecord(
        provider_id="openrouter",
        preset="openrouter",
        name="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
        ciphertext="not-a-token",
    )
    from cryptography.fernet import Fernet

    from faren.storage.secrets import SecretStore

    keys = providers.ProviderKeys([record], SecretStore(Fernet.generate_key()), "from-file")
    assert keys.openrouter == "from-file"
    assert json.loads(record.model_dump_json())["preset"] == "openrouter"
