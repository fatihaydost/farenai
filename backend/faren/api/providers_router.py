"""REST router for the model providers connected in Settings and the free-only switch."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import SecretStr

from faren.api.dto import (
    ModelPolicyRequest,
    ProviderCheckRequest,
    ProviderCheckResponse,
    ProviderDTO,
    ProviderKeySource,
    ProviderModelsResponse,
    ProviderPresetDTO,
    ProviderSaveRequest,
    ProviderSaveResponse,
    ProvidersListResponse,
    RoleModelConfigDTO,
)
from faren.api.settings_router import (
    _current_redaction_secrets,
    _get_redaction_registry,
    _list_role_configs_tx,
    _require_db,
    _require_secret_store,
    build_effective_router_config,
)
from faren.ids import new_ulid
from faren.llm.model_config import (
    ModelConfigRepository,
    PaidModelNotAllowedError,
    are_paid_models_allowed,
    assert_target_billing_allowed,
    set_paid_models_choice,
)
from faren.llm.models import ModelTarget, RoleName, RouterConfig
from faren.llm.router import LLMRouter
from faren.providers import (
    OPENROUTER_PROVIDER_ID,
    PRESET_BASE_URLS,
    PRESET_KEY_URLS,
    PRESET_NAMES,
    ProviderKeys,
    ProviderPreset,
    ProviderRecord,
    ProviderRepository,
    ProviderUnreachableError,
    assert_base_url_allowed,
    fetch_models,
    normalize_base_url,
)
from faren.storage.repositories import AppSettingsRepository, AuditLogRepository

PAID_MODELS_SETTING_KEY = "paid_models"


def load_paid_models_choice(conn: sqlite3.Connection) -> bool | None:
    raw = AppSettingsRepository.get(conn, PAID_MODELS_SETTING_KEY)
    return None if raw is None else raw == "on"


def _env_key(request: Request) -> str | None:
    key: str | None = getattr(request.app.state, "openrouter_api_key", None)
    return key


def _roles_by_provider(
    conn: sqlite3.Connection, records: list[ProviderRecord]
) -> dict[str, list[RoleName]]:
    used: dict[str, list[RoleName]] = {}
    by_url = {normalize_base_url(r.base_url): r.provider_id for r in records}
    for role in _list_role_configs_tx(conn):
        for target in role.targets:
            if not target.enabled:
                continue
            provider_id = (
                OPENROUTER_PROVIDER_ID
                if target.provider == "openrouter"
                else by_url.get(normalize_base_url(target.base_url or ""))
            )
            if provider_id is not None and role.role not in used.setdefault(provider_id, []):
                used[provider_id].append(role.role)
    return used


def _list_providers(conn: sqlite3.Connection, env_key: str | None) -> list[ProviderDTO]:
    records = ProviderRepository.load(conn)
    if env_key and all(r.preset != "openrouter" for r in records):
        records.insert(
            0,
            ProviderRecord(
                provider_id=OPENROUTER_PROVIDER_ID,
                preset="openrouter",
                name=PRESET_NAMES["openrouter"],
                base_url=PRESET_BASE_URLS["openrouter"],
            ),
        )
    used = _roles_by_provider(conn, records)

    def key_source(record: ProviderRecord) -> ProviderKeySource:
        if record.ciphertext is not None:
            return "stored"
        return "file" if record.preset == "openrouter" and env_key else "none"

    return [
        ProviderDTO(
            provider_id=r.provider_id,
            preset=r.preset,
            name=r.name,
            base_url=r.base_url,
            key_source=key_source(r),
            used_by_roles=used.get(r.provider_id, []),
        )
        for r in records
    ]


def _answer(items: list[ProviderDTO]) -> ProvidersListResponse:
    return ProvidersListResponse(
        items=items,
        presets=[
            ProviderPresetDTO(
                preset=preset,
                default_base_url=PRESET_BASE_URLS.get(preset),
                key_url=PRESET_KEY_URLS.get(preset),
            )
            for preset in PRESET_NAMES
        ],
        free_only=not are_paid_models_allowed(),
    )


def _resolve_base_url(preset: ProviderPreset, base_url: str | None, bind_port: int | None) -> str:
    # The key of a named provider only ever goes to that provider's own address.
    fixed = preset in ("openrouter", "anthropic", "openai")
    typed = (base_url or "").strip()
    resolved = normalize_base_url(PRESET_BASE_URLS[preset] if fixed or not typed else typed)
    try:
        assert_base_url_allowed(preset, resolved, self_bind_port=bind_port)
    except (PaidModelNotAllowedError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return resolved


def _require_address(payload: ProviderSaveRequest) -> None:
    if payload.preset == "custom" and not (payload.base_url or "").strip():
        raise HTTPException(status_code=422, detail="A custom provider needs an address")


def _audit(
    conn: sqlite3.Connection, request: Request, action: str, resource_id: str, detail: Any
) -> None:
    AuditLogRepository.insert(
        conn,
        actor="user",
        action=action,
        resource_type="llm_provider",
        resource_id=resource_id,
        detail=detail,
        created_at=datetime.now(UTC),
        secrets=_current_redaction_secrets(request),
    )


def create_providers_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["settings"])

    def _lock(request: Request) -> asyncio.Lock:
        return getattr(request.app.state, "model_config_lock", None) or asyncio.Lock()

    def _rebuild(conn: sqlite3.Connection, request: Request) -> RouterConfig | None:
        store = _require_secret_store(request)
        return build_effective_router_config(
            conn,
            api_key=_env_key(request),
            self_bind_port=getattr(request.app.state, "bind_port", None),
            keys=ProviderKeys(ProviderRepository.load(conn), store, _env_key(request)),
        )

    def _swap(request: Request, config: RouterConfig | None) -> bool:
        """Hand the new chains to the running router; False means a restart is needed."""
        llm: Any = getattr(request.app.state, "llm", None)
        if not isinstance(llm, LLMRouter):
            return config is None
        if config is not None:
            llm.update_config(config, self_bind_port=getattr(request.app.state, "bind_port", None))
        return True

    async def _stored_key(request: Request, provider_id: str | None) -> str | None:
        if provider_id is None:
            return None
        store = _require_secret_store(request)
        records = await _require_db(request).run(ProviderRepository.load)
        record = next((r for r in records if r.provider_id == provider_id), None)
        if record is not None and record.ciphertext is not None:
            return store.decrypt(record.ciphertext)
        return _env_key(request) if provider_id == OPENROUTER_PROVIDER_ID else None

    @router.get("/providers", response_model=ProvidersListResponse)
    async def list_providers(request: Request) -> ProvidersListResponse:
        env_key = _env_key(request)
        items = await _require_db(request).run(lambda conn: _list_providers(conn, env_key))
        return _answer(items)

    @router.post("/providers/check", response_model=ProviderCheckResponse)
    async def check_provider(
        payload: ProviderCheckRequest, request: Request
    ) -> ProviderCheckResponse:
        _require_address(payload)
        bind_port = getattr(request.app.state, "bind_port", None)
        base_url = _resolve_base_url(payload.preset, payload.base_url, bind_port)
        key = (payload.api_key or "").strip()
        if not key and payload.provider_id is not None:
            # A stored key is only tried against the address it was saved for.
            env_key = _env_key(request)
            items = await _require_db(request).run(lambda conn: _list_providers(conn, env_key))
            known = next((p for p in items if p.provider_id == payload.provider_id), None)
            if known is not None and normalize_base_url(known.base_url) == base_url:
                key = await _stored_key(request, payload.provider_id) or ""
        try:
            models, latency = await fetch_models(
                payload.preset, base_url, key or None, check_key=True
            )
        except ProviderUnreachableError as exc:
            return ProviderCheckResponse(ok=False, reason=exc.reason, detail=str(exc))
        return ProviderCheckResponse(
            ok=True,
            latency_ms=latency,
            model_count=len(models),
            free_count=sum(model.is_free for model in models),
        )

    async def _save(
        payload: ProviderSaveRequest, request: Request, provider_id: str | None
    ) -> ProviderSaveResponse:
        _require_address(payload)
        db, store = _require_db(request), _require_secret_store(request)
        bind_port = getattr(request.app.state, "bind_port", None)
        base_url = _resolve_base_url(payload.preset, payload.base_url, bind_port)
        key = (payload.api_key or "").strip()
        registry = _get_redaction_registry(request)
        if key and registry is not None:
            registry.add_one(key)
        env_key = _env_key(request)

        def _tx(conn: sqlite3.Connection) -> tuple[ProviderDTO, RouterConfig | None]:
            records = ProviderRepository.load(conn)
            wanted = OPENROUTER_PROVIDER_ID if payload.preset == "openrouter" else provider_id
            existing = next((r for r in records if r.provider_id == wanted), None)
            if provider_id is not None and existing is None and wanted != OPENROUTER_PROVIDER_ID:
                raise HTTPException(status_code=404, detail="Provider not found")
            if existing is not None and existing.preset != payload.preset:
                raise HTTPException(status_code=422, detail="A provider cannot change its kind")
            twin = next((r for r in records if normalize_base_url(r.base_url) == base_url), None)
            if twin is not None and twin.provider_id != (existing.provider_id if existing else ""):
                raise HTTPException(
                    status_code=409, detail=f"{twin.name!r} already uses this address"
                )
            is_same_address = existing is not None and existing.base_url == base_url
            if existing is not None and not is_same_address:
                used = _roles_by_provider(conn, records).get(existing.provider_id)
                if used:
                    raise HTTPException(status_code=409, detail=f"In use by: {', '.join(used)}")
            kept = existing.ciphertext if existing is not None and is_same_address else None
            record = ProviderRecord(
                provider_id=wanted or new_ulid().lower(),
                preset=payload.preset,
                name=(payload.name or "").strip() or PRESET_NAMES[payload.preset],
                base_url=base_url,
                ciphertext=store.encrypt(key) if key else kept,
            )
            if existing is not None:
                records = [record if r.provider_id == record.provider_id else r for r in records]
            else:
                records.append(record)
            ProviderRepository.save(conn, records)
            _audit(
                conn,
                request,
                "llm_provider.saved",
                record.provider_id,
                {"preset": record.preset, "base_url": base_url, "key_changed": bool(key)},
            )
            dto = next(
                p for p in _list_providers(conn, env_key) if p.provider_id == record.provider_id
            )
            return dto, _rebuild(conn, request)

        async with _lock(request):
            dto, config = await db.run(_tx)
            is_live = _swap(request, config)
        return ProviderSaveResponse(provider=dto, restart_required=not is_live)

    @router.post(
        "/providers", response_model=ProviderSaveResponse, status_code=status.HTTP_201_CREATED
    )
    async def create_provider(
        payload: ProviderSaveRequest, request: Request
    ) -> ProviderSaveResponse:
        return await _save(payload, request, None)

    @router.put("/providers/{provider_id}", response_model=ProviderSaveResponse)
    async def update_provider(
        provider_id: str, payload: ProviderSaveRequest, request: Request
    ) -> ProviderSaveResponse:
        return await _save(payload, request, provider_id)

    @router.delete("/providers/{provider_id}", response_model=ProvidersListResponse)
    async def delete_provider(provider_id: str, request: Request) -> ProvidersListResponse:
        env_key = _env_key(request)

        def _tx(conn: sqlite3.Connection) -> tuple[list[ProviderDTO], RouterConfig | None]:
            records = ProviderRepository.load(conn)
            record = next((r for r in records if r.provider_id == provider_id), None)
            if record is None:
                raise HTTPException(status_code=404, detail="Provider not found")
            has_fallback = record.preset == "openrouter" and bool(env_key)
            used = _roles_by_provider(conn, records).get(provider_id)
            if used and not has_fallback:
                raise HTTPException(status_code=409, detail=f"In use by: {', '.join(used)}")
            ProviderRepository.save(conn, [r for r in records if r.provider_id != provider_id])
            _audit(conn, request, "llm_provider.deleted", provider_id, {"preset": record.preset})
            return _list_providers(conn, env_key), _rebuild(conn, request)

        async with _lock(request):
            items, config = await _require_db(request).run(_tx)
            _swap(request, config)
        return _answer(items)

    @router.get("/providers/{provider_id}/models", response_model=ProviderModelsResponse)
    async def list_provider_models(provider_id: str, request: Request) -> ProviderModelsResponse:
        env_key = _env_key(request)
        items = await _require_db(request).run(lambda conn: _list_providers(conn, env_key))
        provider = next((p for p in items if p.provider_id == provider_id), None)
        if provider is None:
            raise HTTPException(status_code=404, detail="Provider not found")
        try:
            models, _ = await fetch_models(
                provider.preset, provider.base_url, await _stored_key(request, provider_id)
            )
        except ProviderUnreachableError as exc:
            raise HTTPException(status_code=502, detail=f"{exc.reason}: {exc}") from exc
        return ProviderModelsResponse(provider_id=provider_id, models=models)

    @router.delete("/model-configs/{role}", response_model=RoleModelConfigDTO)
    async def reset_role_models(role: RoleName, request: Request) -> RoleModelConfigDTO:
        """Go back to the built-in free models for one role."""

        def _tx(conn: sqlite3.Connection) -> tuple[RoleModelConfigDTO, RouterConfig | None]:
            ModelConfigRepository.replace_role_targets(conn, role, [])
            _audit(conn, request, "model_config.reset", role, {"role": role})
            current = next(r for r in _list_role_configs_tx(conn) if r.role == role)
            return current, _rebuild(conn, request)

        async with _lock(request):
            current, config = await _require_db(request).run(_tx)
            _swap(request, config)
        return current

    @router.put("/model-policy", response_model=ProvidersListResponse)
    async def update_model_policy(
        payload: ModelPolicyRequest, request: Request
    ) -> ProvidersListResponse:
        env_key = _env_key(request)
        bind_port = getattr(request.app.state, "bind_port", None)

        def _tx(conn: sqlite3.Connection) -> list[ProviderDTO]:
            if payload.free_only:
                blocked: list[str] = []
                for role in _list_role_configs_tx(conn):
                    for t in role.targets:
                        target = ModelTarget(
                            name=t.target_name,
                            provider=t.provider,
                            model=t.model,
                            base_url=t.base_url,
                            api_key=SecretStr(""),
                            extra_body=t.extra_body,
                        )
                        try:
                            assert_target_billing_allowed(target, env={}, self_bind_port=bind_port)
                        except PaidModelNotAllowedError:
                            blocked.append(role.role)
                            break
                if blocked:
                    raise HTTPException(
                        status_code=409, detail=f"Paid models in use by: {', '.join(blocked)}"
                    )
            AppSettingsRepository.set(
                conn, PAID_MODELS_SETTING_KEY, "off" if payload.free_only else "on"
            )
            _audit(
                conn, request, "model_policy.updated", "global", {"free_only": payload.free_only}
            )
            return _list_providers(conn, env_key)

        async with _lock(request):
            items = await _require_db(request).run(_tx)
            set_paid_models_choice(not payload.free_only)
        return _answer(items)

    return router


__all__ = ["create_providers_router", "load_paid_models_choice"]
