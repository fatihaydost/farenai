"""REST router for M5 workspace settings: write-only secrets, model configs, preferences & usage."""

from __future__ import annotations

import asyncio
import copy
import sqlite3
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import SecretStr

from faren.api.dto import (
    DailyTokenUsagePointDTO,
    EditableProviderKind,
    ModelConfigRoleUpdateRequest,
    ModelConfigRoleUpdateResponse,
    ModelConfigsListResponse,
    ModelTargetDTO,
    PreferencesDTO,
    PreferencesUpdateRequest,
    RoleModelConfigDTO,
    SecretCreateRequest,
    SecretDeleteResponse,
    SecretMetadataDTO,
    SecretsListResponse,
    SecretUpdateRequest,
    WorkspaceUsageResponse,
)
from faren.fetch.ssrf import FetchPolicy
from faren.llm.model_config import (
    ModelConfigRepository,
    ModelConfigRow,
    PaidModelNotAllowedError,
    are_paid_models_allowed,
    assert_target_billing_allowed,
    default_free_router_config,
)
from faren.llm.models import ModelTarget, RoleName, RouterConfig
from faren.llm.redaction import SecretRedactionRegistry
from faren.llm.router import LLMRouter
from faren.providers import ProviderKeys, ProviderRepository
from faren.storage.db import Database
from faren.storage.repositories import AppSettingsRepository, AuditLogRepository
from faren.storage.secrets import (
    SecretAlreadyExistsError,
    SecretInUseError,
    SecretMetadataRow,
    SecretNotFoundError,
    SecretStore,
    SecretValidationError,
    extract_allowed_loopback_ips,
)

ALL_MODEL_ROLES: tuple[RoleName, ...] = ("explorer", "canary", "repairer", "analyst")


def _require_db(request: Request) -> Database:
    db: Database | None = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="Database is not initialized")
    return db


def _require_secret_store(request: Request) -> SecretStore:
    store: SecretStore | None = getattr(request.app.state, "secret_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="Secret store is not initialized")
    return store


def _require_fetch_policy(request: Request) -> FetchPolicy:
    policy: FetchPolicy | None = getattr(request.app.state, "fetch_policy", None)
    if policy is None:
        raise HTTPException(status_code=503, detail="Fetch policy is not initialized")
    return policy


def _get_redaction_registry(request: Request) -> SecretRedactionRegistry | None:
    reg = getattr(request.app.state, "redaction_registry", None)
    return reg if isinstance(reg, SecretRedactionRegistry) else None


def _current_redaction_secrets(request: Request) -> tuple[str, ...]:
    reg = _get_redaction_registry(request)
    return reg.snapshot() if reg is not None else ()


def _secret_meta_to_dto(meta: SecretMetadataRow) -> SecretMetadataDTO:
    return SecretMetadataDTO(
        secret_id=meta.secret_id,
        name=meta.name,
        kind=meta.kind,
        allowed_domains=list(meta.allowed_domains),
        created_at=meta.created_at,
        updated_at=meta.updated_at,
        referenced_by_source_ids=list(meta.referenced_by_source_ids),
        referenced_by_mcp_server_ids=list(meta.referenced_by_mcp_server_ids),
    )


def _model_row_to_dto(row: ModelConfigRow) -> ModelTargetDTO | None:
    if row.provider not in ("openrouter", "openai_compat"):
        return None
    provider: EditableProviderKind = (
        "openrouter" if row.provider == "openrouter" else "openai_compat"
    )
    return ModelTargetDTO(
        target_name=row.target_name,
        priority=row.priority,
        provider=provider,
        model=row.model,
        base_url=row.base_url,
        extra_body=copy.deepcopy(row.extra_body),
        supports_structured_output=row.supports_structured_output,
        response_format_mode=row.response_format_mode,
        timeout_s=row.timeout_s,
        max_tokens=row.max_tokens,
        enabled=row.enabled,
    )


def _model_target_to_dto(target: ModelTarget, *, priority: int) -> ModelTargetDTO | None:
    if target.provider not in ("openrouter", "openai_compat"):
        return None
    provider: EditableProviderKind = (
        "openrouter" if target.provider == "openrouter" else "openai_compat"
    )
    return ModelTargetDTO(
        target_name=target.name,
        priority=priority,
        provider=provider,
        model=target.model,
        base_url=target.base_url,
        extra_body=copy.deepcopy(target.extra_body),
        supports_structured_output=target.supports_structured_output,
        response_format_mode=target.response_format_mode,
        timeout_s=target.timeout_s,
        max_tokens=target.max_tokens,
        enabled=True,
    )


def build_effective_router_config(
    conn: sqlite3.Connection,
    *,
    api_key: str | None,
    self_bind_port: int | None = None,
    keys: ProviderKeys | None = None,
) -> RouterConfig | None:
    """Resolve usable per-role chains from ``model_configs`` with per-role default fallback (C1).

    Editing or persisting rows for a single role never wipes defaults for the other three roles.
    """

    provider_keys = keys if keys is not None else ProviderKeys((), None, api_key)
    api_key = provider_keys.openrouter

    defaults: RouterConfig | None = (
        default_free_router_config(api_key=api_key)
        if api_key is not None and api_key.strip()
        else None
    )
    all_db_rows = ModelConfigRepository.list_rows(conn, include_disabled=True)
    rows_by_role: dict[RoleName, list[ModelConfigRow]] = {}
    for row in all_db_rows:
        rows_by_role.setdefault(row.role, []).append(row)

    usable_chains: dict[RoleName, list[ModelTarget]] = {}
    for role in ALL_MODEL_ROLES:
        role_rows = rows_by_role.get(role)
        if role_rows:
            role_targets: list[ModelTarget] = []
            for row in role_rows:
                if not row.enabled:
                    continue
                resolved_key = provider_keys.resolve(row.provider, row.base_url)
                target = ModelTarget(
                    name=row.target_name,
                    provider=row.provider,
                    model=row.model,
                    base_url=row.base_url,
                    api_key=SecretStr(resolved_key or ""),
                    extra_body=copy.deepcopy(row.extra_body),
                    supports_structured_output=row.supports_structured_output,
                    response_format_mode=row.response_format_mode,
                    timeout_s=row.timeout_s,
                    max_tokens=row.max_tokens,
                )
                assert_target_billing_allowed(target, self_bind_port=self_bind_port)
                if target.provider != "openrouter" or bool(target.api_key.get_secret_value()):
                    role_targets.append(target)
            if role_targets:
                usable_chains[role] = role_targets
        elif defaults is not None and role in defaults.chains:
            usable_chains[role] = list(defaults.chains[role])

    if usable_chains:
        return RouterConfig(chains=usable_chains)
    return None


def _list_role_configs_tx(conn: sqlite3.Connection) -> list[RoleModelConfigDTO]:
    defaults = default_free_router_config(api_key="")
    all_db_rows = ModelConfigRepository.list_rows(conn, include_disabled=True)
    rows_by_role: dict[RoleName, list[ModelConfigRow]] = {}
    for row in all_db_rows:
        rows_by_role.setdefault(row.role, []).append(row)

    roles_out: list[RoleModelConfigDTO] = []
    for role in ALL_MODEL_ROLES:
        role_rows = rows_by_role.get(role)
        if role_rows:
            dto_targets = [dto for row in role_rows if (dto := _model_row_to_dto(row)) is not None]
            roles_out.append(RoleModelConfigDTO(role=role, source="database", targets=dto_targets))
        else:
            default_chain = defaults.chains.get(role, [])
            dto_targets = [
                dto
                for idx, target in enumerate(default_chain, start=1)
                if (dto := _model_target_to_dto(target, priority=idx)) is not None
            ]
            roles_out.append(RoleModelConfigDTO(role=role, source="default", targets=dto_targets))
    return roles_out


def _load_preferences(conn: sqlite3.Connection) -> PreferencesDTO:
    return PreferencesDTO(
        ui_locale=AppSettingsRepository.get_ui_locale(conn),
        summarize_changes=AppSettingsRepository.get_summarize_changes(conn),
    )


def create_settings_router() -> APIRouter:
    """Create the M5 workspace settings router (secrets, model configs, preferences, usage)."""
    router = APIRouter(prefix="/api", tags=["settings"])

    # ------------------------------------------------------------------
    # Write-only Tier 1 Secrets CRUD (S2 / C2 / C3)
    # ------------------------------------------------------------------

    @router.get("/secrets", response_model=SecretsListResponse)
    async def list_secrets(request: Request) -> SecretsListResponse:
        db = _require_db(request)
        store = _require_secret_store(request)
        items = await db.run(store.list_metadata)
        return SecretsListResponse(items=[_secret_meta_to_dto(meta) for meta in items])

    @router.post(
        "/secrets",
        response_model=SecretMetadataDTO,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_secret(
        payload: SecretCreateRequest,
        request: Request,
    ) -> SecretMetadataDTO:
        db = _require_db(request)
        store = _require_secret_store(request)
        policy = _require_fetch_policy(request)
        allowed_loopback_ips = extract_allowed_loopback_ips(policy)

        reg = _get_redaction_registry(request)
        active_secrets = (
            *_current_redaction_secrets(request),
            *([payload.value] if payload.value.strip() else []),
        )

        def _tx(conn: sqlite3.Connection) -> SecretMetadataRow:
            now = datetime.now(UTC)
            meta = store.create(
                conn,
                name=payload.name,
                kind=payload.kind,
                value=payload.value,
                allowed_domains=payload.allowed_domains,
                allowed_loopback_ips=allowed_loopback_ips,
                now=now,
            )
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="secret.created",
                resource_type="secret",
                resource_id=meta.secret_id,
                detail={
                    "name": meta.name,
                    "kind": meta.kind,
                    "allowed_domains": list(meta.allowed_domains),
                },
                created_at=now,
                secrets=active_secrets,
            )
            return meta

        try:
            meta = await db.run(_tx)
        except SecretValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except SecretAlreadyExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if reg is not None and payload.value.strip():
            reg.add_one(payload.value)
        return _secret_meta_to_dto(meta)

    @router.put("/secrets/{name}", response_model=SecretMetadataDTO)
    async def update_secret(
        name: str,
        payload: SecretUpdateRequest,
        request: Request,
    ) -> SecretMetadataDTO:
        db = _require_db(request)
        store = _require_secret_store(request)
        policy = _require_fetch_policy(request)
        allowed_loopback_ips = extract_allowed_loopback_ips(policy)

        reg = _get_redaction_registry(request)
        active_secrets = (
            *_current_redaction_secrets(request),
            *([payload.value] if payload.value is not None and payload.value.strip() else []),
        )

        def _tx(conn: sqlite3.Connection) -> SecretMetadataRow:
            now = datetime.now(UTC)
            meta, rotated = store.update(
                conn,
                name=name,
                kind=payload.kind,
                value=payload.value,
                allowed_domains=payload.allowed_domains,
                allowed_loopback_ips=allowed_loopback_ips,
                now=now,
            )
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="secret.updated",
                resource_type="secret",
                resource_id=meta.secret_id,
                detail={
                    "name": meta.name,
                    "kind": meta.kind,
                    "allowed_domains": list(meta.allowed_domains),
                    "value_rotated": rotated is not None,
                },
                created_at=now,
                secrets=active_secrets,
            )
            return meta

        try:
            meta = await db.run(_tx)
        except SecretNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SecretValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except SecretInUseError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if reg is not None and payload.value is not None and payload.value.strip():
            reg.add_one(payload.value)
        return _secret_meta_to_dto(meta)

    @router.delete("/secrets/{name}", response_model=SecretDeleteResponse)
    async def delete_secret(name: str, request: Request) -> SecretDeleteResponse:
        db = _require_db(request)
        store = _require_secret_store(request)
        active_secrets = _current_redaction_secrets(request)

        def _tx(conn: sqlite3.Connection) -> SecretMetadataRow:
            now = datetime.now(UTC)
            deleted = store.delete(conn, name=name)
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="secret.deleted",
                resource_type="secret",
                resource_id=deleted.secret_id,
                detail={"name": deleted.name, "kind": deleted.kind},
                created_at=now,
                secrets=active_secrets,
            )
            return deleted

        try:
            deleted = await db.run(_tx)
        except SecretNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SecretValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except SecretInUseError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return SecretDeleteResponse(deleted=True, name=deleted.name)

    # ------------------------------------------------------------------
    # Per-Role Model Configs + Safe Live Hot-Reload (S6 / C1 / r3)
    # ------------------------------------------------------------------

    @router.get("/model-configs", response_model=ModelConfigsListResponse)
    async def list_model_configs(request: Request) -> ModelConfigsListResponse:
        db = _require_db(request)
        roles = await db.run(_list_role_configs_tx)
        paid_allowed = are_paid_models_allowed()
        llm_configured = bool(getattr(request.app.state, "llm_configured", False))
        return ModelConfigsListResponse(
            paid_models_allowed=paid_allowed,
            llm_configured=llm_configured,
            roles=roles,
        )

    @router.put("/model-configs/{role}", response_model=ModelConfigRoleUpdateResponse)
    async def update_role_model_configs(
        role: RoleName,
        payload: ModelConfigRoleUpdateRequest,
        request: Request,
    ) -> ModelConfigRoleUpdateResponse:
        db = _require_db(request)
        bind_port: int | None = getattr(request.app.state, "bind_port", None)
        api_key: str | None = getattr(request.app.state, "openrouter_api_key", None)
        store: SecretStore | None = getattr(request.app.state, "secret_store", None)
        active_secrets = _current_redaction_secrets(request)

        # Pre-validate uniqueness, enabled count, B-R1 billing guard, and SSRF base_url rules.
        seen_names: set[str] = set()
        now = datetime.now(UTC)
        rows_to_persist: list[ModelConfigRow] = []
        ordered_targets = sorted(
            payload.targets, key=lambda item: (item.priority, item.target_name)
        )

        for item in ordered_targets:
            if item.target_name in seen_names:
                raise HTTPException(
                    status_code=422,
                    detail=f"Duplicate target_name {item.target_name!r} for role {role!r}",
                )
            seen_names.add(item.target_name)
            try:
                candidate_target = ModelTarget(
                    name=item.target_name,
                    provider=item.provider,
                    model=item.model,
                    base_url=item.base_url,
                    api_key=SecretStr(""),
                    extra_body=copy.deepcopy(item.extra_body),
                    supports_structured_output=item.supports_structured_output,
                    response_format_mode=item.response_format_mode,
                    timeout_s=item.timeout_s,
                    max_tokens=item.max_tokens,
                )
                assert_target_billing_allowed(candidate_target, self_bind_port=bind_port)
            except (PaidModelNotAllowedError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            rows_to_persist.append(
                ModelConfigRow(
                    role=role,
                    priority=item.priority,
                    target_name=item.target_name,
                    provider=item.provider,
                    model=item.model,
                    base_url=item.base_url,
                    extra_body=copy.deepcopy(item.extra_body),
                    supports_structured_output=item.supports_structured_output,
                    response_format_mode=item.response_format_mode,
                    timeout_s=item.timeout_s,
                    max_tokens=item.max_tokens,
                    enabled=item.enabled,
                    updated_at=now,
                )
            )

        if not any(row.enabled for row in rows_to_persist):
            raise HTTPException(
                status_code=422,
                detail=f"At least one enabled target is required for role {role!r}",
            )

        config_lock: asyncio.Lock = getattr(request.app.state, "model_config_lock", None) or (
            asyncio.Lock()
        )
        async with config_lock:

            def _commit_tx(
                conn: sqlite3.Connection,
            ) -> tuple[list[ModelConfigRow], RouterConfig | None]:
                persisted = ModelConfigRepository.replace_role_targets(conn, role, rows_to_persist)
                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="model_config.updated",
                    resource_type="model_config",
                    resource_id=role,
                    detail={
                        "role": role,
                        "targets": [
                            {
                                "target_name": row.target_name,
                                "provider": row.provider,
                                "model": row.model,
                                "enabled": row.enabled,
                            }
                            for row in persisted
                        ],
                    },
                    created_at=now,
                    secrets=active_secrets,
                )
                new_router_cfg = build_effective_router_config(
                    conn,
                    api_key=api_key,
                    self_bind_port=bind_port,
                    keys=ProviderKeys(ProviderRepository.load(conn), store, api_key),
                )
                return persisted, new_router_cfg

            try:
                persisted_rows, new_router_cfg = await db.run(_commit_tx)
            except (PaidModelNotAllowedError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            reloaded = False
            active_llm: Any = getattr(request.app.state, "llm", None)
            if isinstance(active_llm, LLMRouter) and new_router_cfg is not None:
                try:
                    active_llm.update_config(new_router_cfg, self_bind_port=bind_port)
                    reloaded = True
                except (PaidModelNotAllowedError, ValueError) as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc

        dto_targets = [dto for row in persisted_rows if (dto := _model_row_to_dto(row)) is not None]
        return ModelConfigRoleUpdateResponse(
            role=role,
            source="database",
            targets=dto_targets,
            reloaded=reloaded,
        )

    # ------------------------------------------------------------------
    # Workspace Preferences (interface language, AI change summaries)
    # ------------------------------------------------------------------

    @router.get("/preferences", response_model=PreferencesDTO)
    async def get_preferences(request: Request) -> PreferencesDTO:
        db = _require_db(request)
        return await db.run(_load_preferences)

    @router.put("/preferences", response_model=PreferencesDTO)
    async def update_preferences(
        payload: PreferencesUpdateRequest,
        request: Request,
    ) -> PreferencesDTO:
        db = _require_db(request)
        active_secrets = _current_redaction_secrets(request)

        def _tx(conn: sqlite3.Connection) -> PreferencesDTO:
            now = datetime.now(UTC)
            if payload.ui_locale is not None:
                AppSettingsRepository.set_ui_locale(conn, payload.ui_locale, updated_at=now)
            if payload.summarize_changes is not None:
                AppSettingsRepository.set_summarize_changes(
                    conn, payload.summarize_changes, updated_at=now
                )
            changed = payload.model_dump(exclude_none=True)
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="preferences.updated",
                resource_type="app_settings",
                resource_id=",".join(changed),
                detail=changed,
                created_at=now,
                secrets=active_secrets,
            )
            return _load_preferences(conn)

        return await db.run(_tx)

    # ------------------------------------------------------------------
    # Workspace-Wide Usage Summary (GET /api/usage, C6)
    # ------------------------------------------------------------------

    @router.get("/usage", response_model=WorkspaceUsageResponse)
    async def get_workspace_usage_endpoint(request: Request) -> WorkspaceUsageResponse:
        db = _require_db(request)
        from faren.sources.spec_manager import get_workspace_usage

        summary = await db.run(get_workspace_usage)
        return WorkspaceUsageResponse(
            days_7d=[
                DailyTokenUsagePointDTO(
                    day_utc=pt.day_utc,
                    tokens=pt.tokens,
                    llm_calls=pt.llm_calls,
                )
                for pt in summary.days_7d
            ],
            total_tokens_7d=summary.total_tokens_7d,
            total_tokens_30d=summary.total_tokens_30d,
            total_llm_calls_7d=summary.total_llm_calls_7d,
            total_llm_calls_30d=summary.total_llm_calls_30d,
            zero_llm_runs_30d=summary.zero_llm_runs_30d,
            total_runs_30d=summary.total_runs_30d,
            steady_state_zero_cost_ratio=summary.steady_state_zero_cost_ratio,
        )

    return router


__all__ = [
    "ALL_MODEL_ROLES",
    "build_effective_router_config",
    "create_settings_router",
]
