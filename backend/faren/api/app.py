"""FastAPI application factory for FarenAI's localhost-only v1 API."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import os
import sqlite3
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Final

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import TypeAdapter
from pydantic.json_schema import models_json_schema

from faren import __version__
from faren.actions.mcp_client import McpClientManager
from faren.actions.queue import ActionQueueService
from faren.actions.registry import McpServerLockRegistry, ToolRegistry
from faren.agent.analyst import AnalystService
from faren.agent.health_canary import HealthCanary
from faren.agent.repairer import RepairerService
from faren.agent.service import (
    DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET,
    FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV,
    ExploreService,
)
from faren.api.actions_router import create_actions_router
from faren.api.dto import (
    ActionApproveRequest,
    ActionRejectRequest,
    AlertDTO,
    AlertLinkDTO,
    AlertReadAllRequest,
    AlertReadRequest,
    AlertsListResponse,
    AlertsReadAllResponse,
    BriefDTO,
    BriefItemScoreDTO,
    BriefsListResponse,
    CanaryDiffRowDTO,
    ChangeEventDTO,
    ChangeEventsListResponse,
    DailyTokenUsagePointDTO,
    DryRunResultDTO,
    ExploreApproveRequest,
    ExploreApproveResponse,
    ExploreCandidateSpecSummaryDTO,
    ExploreRejectRequest,
    ExploreRejectResponse,
    ExploreSessionDTO,
    ExploreStartRequest,
    ExploreStartResponse,
    FeedbackCreateRequest,
    FeedbackDTO,
    FeedbackListResponse,
    HealthResponse,
    LatestRunSummaryDTO,
    ManualSpecEditPayloadDTO,
    ManualSpecEditResponse,
    McpDiscoveredToolDTO,
    McpServerCreateRequest,
    McpServerDeleteResponse,
    McpServerDiscoverRequest,
    McpServerDTO,
    McpServersListResponse,
    McpServerUpdateRequest,
    McpToolCallDTO,
    McpToolCallsListResponse,
    McpToolTestRequest,
    ModelConfigRoleUpdateRequest,
    ModelConfigRoleUpdateResponse,
    ModelConfigsListResponse,
    ModelTargetDTO,
    PendingActionDTO,
    PendingActionsListResponse,
    PreferenceDistillRequest,
    PreferenceDistillResponse,
    PreferenceRuleCreateRequest,
    PreferenceRuleDeleteResponse,
    PreferenceRuleDTO,
    PreferenceRuleListResponse,
    PreferenceRuleUpdateRequest,
    PreferencesDTO,
    PreferencesUpdateRequest,
    ProbationStatusResponse,
    ProbationVerificationDTO,
    RadarBatchRunRequest,
    RadarBatchStartResponse,
    RadarCreateRequest,
    RadarDetailDTO,
    RadarsListResponse,
    RadarSummaryDTO,
    RadarUpdateRequest,
    RecordDTO,
    RecordsListResponse,
    ReExploreRequest,
    RepairAttemptSummaryDTO,
    ReplayRequest,
    ReplayVerificationResponse,
    RoleModelConfigDTO,
    RunEventDTO,
    RunTriggerRequest,
    RunTriggerResponse,
    SandboxImagePinSource,
    SecretCreateRequest,
    SecretDeleteResponse,
    SecretMetadataDTO,
    SecretsListResponse,
    SecretUpdateRequest,
    SkillCreateRequest,
    SkillDeleteResponse,
    SkillDTO,
    SkillExportResponse,
    SkillImportRequest,
    SkillsListResponse,
    SkillUpdateRequest,
    SnapshotBundleSummaryDTO,
    SnapshotDocMetaDTO,
    SnapshotPreviewResponse,
    SnapshotsListResponse,
    SourceDetailDTO,
    SourceRebaselineRequest,
    SourceRebaselineResponse,
    SourceRepairStartResponse,
    SourceRepairTriggerRequest,
    SourceScheduleUpdateRequest,
    SourceSpecDetailDTO,
    SourceSpecDiffResponse,
    SourceSpecListResponse,
    SourceSpecVersionSummaryDTO,
    SourceSummaryDTO,
    SourceUsageSummaryDTO,
    SourceXRayResponse,
    SpecRollbackRequest,
    SpecRollbackResponse,
    TelegramPollCallbacksRequest,
    TelegramPollCallbacksResponse,
    TelegramSettingsUpdateRequest,
    TelegramStatusDTO,
    TelegramTestRequest,
    TelegramTestResponse,
    TemplateCardDTO,
    TemplateInstallSkillRequest,
    TemplateListResponse,
    WorkspaceUsageResponse,
)
from faren.api.explore_router import create_explore_router
from faren.api.hosted import SessionMiddleware, create_auth_router, mount_interface
from faren.api.mcp_router import create_mcp_router
from faren.api.preferences_router import create_preferences_router
from faren.api.providers_router import create_providers_router, load_paid_models_choice
from faren.api.radars_router import create_radars_router
from faren.api.security import (
    LocalhostGuardMiddleware,
    build_allowed_origin_ports,
    validate_port_allowlist,
)
from faren.api.settings_router import build_effective_router_config, create_settings_router
from faren.api.skills_router import create_skills_router
from faren.api.sources_router import create_sources_router
from faren.api.sse import EventBus, create_sse_router
from faren.api.telegram_router import create_telegram_router
from faren.api.templates_router import create_templates_router
from faren.api.today_router import create_today_router
from faren.api.xray_router import create_xray_router
from faren.browser.config import (
    DEFAULT_BROWSER_DOCKER_BIN,
    BrowserRunnerConfig,
    BrowserSandboxMode,
    parse_allow_no_sandbox_env,
)
from faren.browser.fetcher import BrowserFetcher, BrowserHealthInfo
from faren.browser.image_builder import resolve_browser_image_id
from faren.events import SSEEvent
from faren.fetch.dispatcher import AcquisitionDispatcher, PlanFetcherProtocol
from faren.fetch.http_fetcher import Tier1HttpFetcher
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import (
    FAREN_DEV_LOOPBACK_ORIGINS_ENV,
    FetchPolicy,
    format_dev_loopback_allow,
    parse_dev_loopback_origins,
)
from faren.hosting import SessionSigner
from faren.llm.budget_store import SqliteTokenBudgetStore
from faren.llm.model_config import (
    DEFAULT_SECRETS_ENV_PATH,
    FAREN_SECRETS_PATH_ENV,
    load_openrouter_api_key,
    set_paid_models_choice,
)
from faren.llm.models import RouterConfig
from faren.llm.openai_transport import OpenAICompatTransport
from faren.llm.rate_limit import KeyedRpmLimiter
from faren.llm.redaction import SecretRedactionRegistry, install_log_record_redaction
from faren.llm.router import LLMRouter
from faren.notify.incidents import IncidentNotifyingPublisher
from faren.notify.preferences import PreferenceRuleService
from faren.notify.telegram import TelegramService, load_telegram_config
from faren.providers import ProviderKeys, ProviderRepository
from faren.radar.batch_runner import RadarBatchService
from faren.radar.scheduler import RadarScheduler
from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxRequest,
    SandboxRunner,
    SandboxRunResult,
)
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sandbox.dispatcher import DispatchingSandboxRunner
from faren.sandbox.docker_config import DockerSandboxConfig
from faren.sandbox.docker_runner import (
    DEFAULT_MAX_CONCURRENT_SANDBOXES,
    DockerSandboxRunner,
    ReapReport,
)
from faren.sandbox.image_builder import (
    FAREN_SANDBOX_IMAGE_DIGEST_ENV,
    SANDBOX_IMAGE_ID_FILENAME,
)
from faren.skills.service import SkillService
from faren.sources.builtin_extractors import create_default_builtin_registry
from faren.sources.locks import SourceLockRegistry
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.sources.spec_manager import SpecManager
from faren.storage.db import Database, resolve_default_db_path
from faren.storage.instance_lock import (
    INSTANCE_LOCK_FILENAME,
    DataDirInstanceLock,
    InstanceLockError,
)
from faren.storage.repositories import (
    AlertRepository,
    AppSettingsRepository,
    AuditLogRepository,
    ExploreSessionRepository,
    McpToolCallRepository,
    RadarBriefRepository,
    RepairAttemptRepository,
    RunEventRepository,
    RunRepository,
    SourceRepository,
    TelegramCallbackTokenRepository,
)
from faren.storage.secrets import (
    DatabaseSecretResolver,
    SecretStore,
    load_or_create_master_key,
)
from faren.testing.forbidden_llm import ForbiddenLLM

logger = logging.getLogger(__name__)

DEFAULT_LLM_REQUESTS_PER_MINUTE: float = 20.0
DEFAULT_LLM_RPM_BURST: int = 4
DEFAULT_RETENTION_DAYS: int = 90
DEFAULT_MAX_CONCURRENT_BACKGROUND_RUNS: int = 2
DEFAULT_SCHEDULER_TICK_INTERVAL_S: float = 5.0


class _UnsetType(Enum):
    """Sentinel type distinguishing omitted parameters from explicit ``None``."""

    UNSET = "UNSET"


_UNSET: Final = _UnsetType.UNSET

_SSE_UNION_ADAPTER: TypeAdapter[SSEEvent] = TypeAdapter(SSEEvent)

_API_DTO_MODELS: tuple[type[Any], ...] = (
    HealthResponse,
    LatestRunSummaryDTO,
    CanaryDiffRowDTO,
    ProbationVerificationDTO,
    SourceSummaryDTO,
    SourceDetailDTO,
    RepairAttemptSummaryDTO,
    SourceRebaselineRequest,
    SourceRebaselineResponse,
    SourceRepairTriggerRequest,
    SourceRepairStartResponse,
    SourceScheduleUpdateRequest,
    RecordDTO,
    RecordsListResponse,
    ChangeEventDTO,
    ChangeEventsListResponse,
    RunTriggerRequest,
    RunTriggerResponse,
    ExploreCandidateSpecSummaryDTO,
    ExploreSessionDTO,
    ExploreStartRequest,
    ExploreStartResponse,
    ExploreApproveRequest,
    ExploreApproveResponse,
    ExploreRejectRequest,
    ExploreRejectResponse,
    ReExploreRequest,
    ReplayRequest,
    ReplayVerificationResponse,
    ProbationStatusResponse,
    BriefItemScoreDTO,
    BriefDTO,
    BriefsListResponse,
    RadarSummaryDTO,
    RadarDetailDTO,
    RadarsListResponse,
    RadarCreateRequest,
    RadarUpdateRequest,
    RadarBatchRunRequest,
    RadarBatchStartResponse,
    AlertLinkDTO,
    AlertDTO,
    AlertsListResponse,
    AlertReadRequest,
    AlertReadAllRequest,
    AlertsReadAllResponse,
    FeedbackDTO,
    FeedbackCreateRequest,
    FeedbackListResponse,
    DailyTokenUsagePointDTO,
    SourceUsageSummaryDTO,
    WorkspaceUsageResponse,
    RunEventDTO,
    SourceXRayResponse,
    SourceSpecVersionSummaryDTO,
    SourceSpecListResponse,
    SourceSpecDetailDTO,
    SourceSpecDiffResponse,
    DryRunResultDTO,
    ManualSpecEditPayloadDTO,
    ManualSpecEditResponse,
    SpecRollbackRequest,
    SpecRollbackResponse,
    SnapshotDocMetaDTO,
    SnapshotBundleSummaryDTO,
    SnapshotsListResponse,
    SnapshotPreviewResponse,
    SecretMetadataDTO,
    SecretsListResponse,
    SecretCreateRequest,
    SecretUpdateRequest,
    SecretDeleteResponse,
    ModelTargetDTO,
    RoleModelConfigDTO,
    ModelConfigsListResponse,
    ModelConfigRoleUpdateRequest,
    ModelConfigRoleUpdateResponse,
    PreferencesDTO,
    PreferencesUpdateRequest,
    McpDiscoveredToolDTO,
    McpServerDTO,
    McpServersListResponse,
    McpServerCreateRequest,
    McpServerUpdateRequest,
    McpServerDeleteResponse,
    McpServerDiscoverRequest,
    McpToolTestRequest,
    McpToolCallDTO,
    McpToolCallsListResponse,
    PendingActionDTO,
    PendingActionsListResponse,
    ActionApproveRequest,
    ActionRejectRequest,
    SkillDTO,
    SkillsListResponse,
    SkillCreateRequest,
    SkillUpdateRequest,
    SkillDeleteResponse,
    SkillExportResponse,
    SkillImportRequest,
    PreferenceRuleDTO,
    PreferenceRuleListResponse,
    PreferenceRuleCreateRequest,
    PreferenceRuleUpdateRequest,
    PreferenceRuleDeleteResponse,
    PreferenceDistillRequest,
    PreferenceDistillResponse,
    TelegramStatusDTO,
    TelegramSettingsUpdateRequest,
    TelegramTestRequest,
    TelegramTestResponse,
    TelegramPollCallbacksRequest,
    TelegramPollCallbacksResponse,
    TemplateCardDTO,
    TemplateListResponse,
    TemplateInstallSkillRequest,
)


class _UnavailableCodeSandboxRunner:
    """Fail-closed ``SandboxRunner`` used when sandbox pin/config validation fails at startup."""

    def __init__(self, reason: str) -> None:
        self._reason = reason

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        if request.extractor.kind != "code":
            raise SandboxConfigurationError(
                f"_UnavailableCodeSandboxRunner only accepts extractor kind='code', "
                f"got {request.extractor.kind!r}"
            )
        return SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            logs=[],
            exit_code=-1,
            oom_killed=False,
            duration_s=0.0,
            stderr_tail=self._reason,
        )


def _validate_bind_port(bind_port: int) -> int:
    if (
        isinstance(bind_port, bool)
        or not isinstance(bind_port, int)
        or not (1 <= bind_port <= 65535)
    ):
        raise ValueError(f"Invalid bind_port {bind_port!r}; expected int in 1..65535")
    return bind_port


def _resolve_default_snapshot_dir(resolved_db_path: Path) -> Path:
    if str(resolved_db_path) == ":memory:":
        return resolve_default_db_path().expanduser().resolve().parent / "snapshots"
    return resolved_db_path.expanduser().resolve().parent / "snapshots"


def _resolve_default_sandbox_run_dir(resolved_db_path: Path) -> Path:
    if str(resolved_db_path) == ":memory:":
        return resolve_default_db_path().expanduser().resolve().parent / "sandbox-runs"
    return resolved_db_path.expanduser().resolve().parent / "sandbox-runs"


def _resolve_lifespan_paths(
    *,
    resolved_db_path: Path,
    snapshot_dir: Path | None,
    sandbox_run_base_dir: Path | None,
    ephemeral_mem_root: str | None,
) -> tuple[Path, Path, Path | None]:
    """Resolve snapshot, sandbox run, and persisted Image ID paths synchronously."""
    if str(resolved_db_path) == ":memory:":
        mem_root = Path(ephemeral_mem_root).resolve() if ephemeral_mem_root is not None else None
        resolved_snapshot_dir = (
            snapshot_dir
            if snapshot_dir is not None
            else (
                mem_root / "snapshots"
                if mem_root is not None
                else _resolve_default_snapshot_dir(resolved_db_path)
            )
        )
        resolved_sandbox_run_dir = (
            sandbox_run_base_dir.expanduser().resolve()
            if sandbox_run_base_dir is not None
            else (
                mem_root / "sandbox-runs"
                if mem_root is not None
                else _resolve_default_sandbox_run_dir(resolved_db_path)
            )
        )
        return resolved_snapshot_dir, resolved_sandbox_run_dir, None

    data_dir = resolved_db_path.expanduser().resolve().parent
    resolved_snapshot_dir = (
        snapshot_dir
        if snapshot_dir is not None
        else _resolve_default_snapshot_dir(resolved_db_path)
    )
    resolved_sandbox_run_dir = _resolve_sandbox_run_dir(sandbox_run_base_dir, resolved_db_path)
    return resolved_snapshot_dir, resolved_sandbox_run_dir, data_dir


def _resolve_browser_run_dir(
    browser_run_base_dir: Path | None,
    resolved_sandbox_run_dir: Path,
) -> Path:
    if browser_run_base_dir is not None:
        return browser_run_base_dir.expanduser().resolve()
    return resolved_sandbox_run_dir.parent / "browser-runs"


def _resolve_sandbox_run_dir(
    sandbox_run_base_dir: Path | None,
    resolved_db_path: Path,
) -> Path:
    if sandbox_run_base_dir is not None:
        return sandbox_run_base_dir.expanduser().resolve()
    return _resolve_default_sandbox_run_dir(resolved_db_path)


async def _close_runner_safely(runner: object) -> None:
    close_fn = getattr(runner, "close", None)
    if not callable(close_fn):
        return
    try:
        outcome = close_fn()
        if inspect.isawaitable(outcome):
            await outcome
    except Exception:
        logger.warning(
            "Failed to close sandbox runner %s during shutdown",
            type(runner).__name__,
            exc_info=True,
        )


def _resolve_startup_fetch_policy(
    fetch_policy: FetchPolicy | None,
    *,
    bind_port: int,
) -> FetchPolicy:
    if fetch_policy is not None:
        if not isinstance(fetch_policy, FetchPolicy):
            raise TypeError(
                f"fetch_policy must be a FetchPolicy or None, got {type(fetch_policy).__name__}"
            )
        for allow_ip, allow_port in sorted(fetch_policy.dev_loopback_allow):
            if allow_port == bind_port:
                formatted = (
                    f"[{allow_ip}]:{allow_port}" if ":" in allow_ip else f"{allow_ip}:{allow_port}"
                )
                raise ValueError(
                    f"Dev loopback origin {formatted!r} matches FarenAI self API port {bind_port}"
                )
        return fetch_policy

    raw_env = os.environ.get(FAREN_DEV_LOOPBACK_ORIGINS_ENV)
    dev_loopback_allow = parse_dev_loopback_origins(raw_env, self_api_port=bind_port)
    return FetchPolicy(dev_loopback_allow=dev_loopback_allow)


def _validate_positive_budget(value: int, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer, got {value!r}")
    return value


def _resolve_global_daily_token_budget(explicit: int | None) -> int:
    """Resolve non-None positive global daily token budget from arg, env, or default (m1)."""
    if explicit is not None:
        return _validate_positive_budget(explicit, label="global_daily_token_budget")

    raw_env = os.environ.get(FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV)
    if raw_env is None or not raw_env.strip():
        return DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET

    stripped = raw_env.strip()
    if not stripped.isascii() or not stripped.isdigit():
        raise ValueError(
            f"Invalid {FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV}={raw_env!r}; "
            "expected a positive integer"
        )
    parsed = int(stripped)
    if parsed <= 0:
        raise ValueError(
            f"Invalid {FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV}={raw_env!r}; "
            "expected a positive integer"
        )
    return parsed


def _build_lifespan_router_config(
    conn: sqlite3.Connection,
    *,
    api_key: str | None,
    self_bind_port: int | None = None,
    keys: ProviderKeys | None = None,
) -> RouterConfig | None:
    """Resolve usable LLMRouter chains with per-role fallback to OpenRouter defaults (M5 C1)."""
    return build_effective_router_config(
        conn,
        api_key=api_key,
        self_bind_port=self_bind_port,
        keys=keys,
    )


def _extract_openrouter_api_key_from_config(config: RouterConfig) -> str | None:
    for chain in config.chains.values():
        for target in chain:
            if target.provider == "openrouter":
                raw = target.api_key.get_secret_value().strip()
                if raw:
                    return raw
    return None


def _collect_router_secrets(
    config: RouterConfig,
    *,
    api_key: str | None,
) -> tuple[str, ...]:
    secrets: list[str] = []
    if api_key:
        secrets.append(api_key)
    for chain in config.chains.values():
        for target in chain:
            raw = target.api_key.get_secret_value()
            if raw:
                secrets.append(raw)
    return tuple(dict.fromkeys(secrets))


class _FarenFastAPI(FastAPI):
    """FastAPI subclass that registers discriminated SSE union and M1 DTO schemas in OpenAPI."""

    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is not None:
            return self.openapi_schema
        schema = super().openapi()
        components = schema.setdefault("components", {})
        schemas = components.setdefault("schemas", {})

        sse_union_schema = _SSE_UNION_ADAPTER.json_schema(
            mode="serialization",
            ref_template="#/components/schemas/{model}",
        )
        sse_defs: dict[str, Any] = sse_union_schema.pop("$defs", {})
        for name, model_schema in sse_defs.items():
            schemas.setdefault(name, model_schema)
        sse_union_schema.setdefault("title", "SSEEvent")
        schemas["SSEEvent"] = sse_union_schema

        _, dto_defs_container = models_json_schema(
            [(model, "serialization") for model in _API_DTO_MODELS],
            ref_template="#/components/schemas/{model}",
        )
        dto_defs: dict[str, Any] = dto_defs_container.get("$defs", {})
        for name, model_schema in dto_defs.items():
            schemas.setdefault(name, model_schema)

        return schema


def create_app(
    *,
    db_path: Path | None = None,
    heartbeat_interval_s: float = 5.0,
    bind_port: int = 8000,
    allowed_origin_ports: Iterable[int] | None = None,
    event_bus: EventBus | None = None,
    fetch_policy: FetchPolicy | None = None,
    snapshot_dir: Path | None = None,
    sandbox_run_base_dir: Path | None = None,
    browser_run_base_dir: Path | None = None,
    docker_bin: str | None = None,
    docker_runner: SandboxRunner | None = None,
    sandbox_runner: SandboxRunner | None = None,
    browser_fetcher: PlanFetcherProtocol | None = None,
    llm: Any = None,
    secrets_env_path: Path | None = None,
    master_key_path: Path | None = None,
    global_daily_token_budget: int | None = None,
    enable_scheduler: bool = False,
    scheduler_tick_interval_s: float = DEFAULT_SCHEDULER_TICK_INTERVAL_S,
    analyst_service: AnalystService | None = None,
    analyst_llm: Any = _UNSET,
    enable_self_healing: bool | None = None,
    mcp_transport: httpx.AsyncBaseTransport | None = None,
    telegram_transport: httpx.AsyncBaseTransport | None = None,
    session_signer: SessionSigner | None = None,
    public_origins: Iterable[str] = (),
    ui_dir: Path | None = None,
) -> FastAPI:
    """Create the FarenAI FastAPI app without opening SQLite or touching disk before lifespan."""
    if (
        isinstance(heartbeat_interval_s, bool)
        or not math.isfinite(heartbeat_interval_s)
        or heartbeat_interval_s <= 0.0
    ):
        raise ValueError(
            f"heartbeat_interval_s must be a positive finite number, got {heartbeat_interval_s!r}"
        )
    if not isinstance(enable_scheduler, bool):
        raise TypeError(f"enable_scheduler must be a bool, got {type(enable_scheduler).__name__}")
    if enable_self_healing is not None and not isinstance(enable_self_healing, bool):
        raise TypeError(
            f"enable_self_healing must be a bool or None, got {type(enable_self_healing).__name__}"
        )
    if (
        isinstance(scheduler_tick_interval_s, bool)
        or not math.isfinite(scheduler_tick_interval_s)
        or scheduler_tick_interval_s <= 0.0
    ):
        raise ValueError(
            "scheduler_tick_interval_s must be a positive finite number, "
            f"got {scheduler_tick_interval_s!r}"
        )
    if analyst_service is not None and not isinstance(analyst_service, AnalystService):
        raise TypeError(
            f"analyst_service must be an AnalystService or None, "
            f"got {type(analyst_service).__name__}"
        )
    if analyst_service is not None and analyst_llm is not _UNSET:
        raise ValueError("Cannot specify both analyst_service and analyst_llm")
    if sandbox_runner is not None and docker_runner is not None:
        raise ValueError("Cannot specify both sandbox_runner and docker_runner")
    if sandbox_runner is not None and not isinstance(sandbox_runner, SandboxRunner):
        raise TypeError(
            f"sandbox_runner must implement SandboxRunner, got {type(sandbox_runner).__name__}"
        )
    if docker_runner is not None and not isinstance(docker_runner, SandboxRunner):
        raise TypeError(
            f"docker_runner must implement SandboxRunner, got {type(docker_runner).__name__}"
        )
    if sandbox_run_base_dir is not None and not isinstance(sandbox_run_base_dir, Path):
        raise TypeError(
            "sandbox_run_base_dir must be a Path or None, "
            f"got {type(sandbox_run_base_dir).__name__}"
        )
    if browser_run_base_dir is not None and not isinstance(browser_run_base_dir, Path):
        raise TypeError(
            "browser_run_base_dir must be a Path or None, "
            f"got {type(browser_run_base_dir).__name__}"
        )
    if browser_fetcher is not None and not isinstance(browser_fetcher, PlanFetcherProtocol):
        raise TypeError(
            "browser_fetcher must implement PlanFetcherProtocol, "
            f"got {type(browser_fetcher).__name__}"
        )
    if docker_bin is not None and not isinstance(docker_bin, str):
        raise TypeError(f"docker_bin must be a str or None, got {type(docker_bin).__name__}")
    if secrets_env_path is not None and not isinstance(secrets_env_path, Path):
        raise TypeError(
            f"secrets_env_path must be a Path or None, got {type(secrets_env_path).__name__}"
        )
    if master_key_path is not None and not isinstance(master_key_path, Path):
        raise TypeError(
            f"master_key_path must be a Path or None, got {type(master_key_path).__name__}"
        )
    if global_daily_token_budget is not None:
        _validate_positive_budget(global_daily_token_budget, label="global_daily_token_budget")

    public_origins = frozenset(public_origins)
    if session_signer is None and (public_origins or ui_dir is not None):
        raise ValueError("A public address needs a session_signer")

    valid_bind_port = _validate_bind_port(bind_port)
    validated_ports = (
        build_allowed_origin_ports(valid_bind_port)
        if allowed_origin_ports is None
        else validate_port_allowlist(allowed_origin_ports)
    )
    bus = event_bus if event_bus is not None else EventBus()

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        fastapi_app.state.shutting_down = False
        fastapi_app.state.startup_lock_error = None
        active_policy = _resolve_startup_fetch_policy(fetch_policy, bind_port=valid_bind_port)
        dev_allow_list = format_dev_loopback_allow(active_policy.dev_loopback_allow)
        if dev_allow_list:
            logger.warning(
                "%s active; SSRF guard permits loopback fetches to: %s",
                FAREN_DEV_LOOPBACK_ORIGINS_ENV,
                ", ".join(dev_allow_list),
            )

        resolved_db_path = db_path if db_path is not None else resolve_default_db_path()
        is_memory_db = str(resolved_db_path) == ":memory:"
        ephemeral_mem_dir: tempfile.TemporaryDirectory[str] | None = None
        instance_lock: DataDirInstanceLock | None = None
        sandbox_run_dir_lock: DataDirInstanceLock | None = None
        if is_memory_db and (snapshot_dir is None or sandbox_run_base_dir is None):
            ephemeral_mem_dir = tempfile.TemporaryDirectory(prefix="faren-mem-")

        try:
            resolved_snapshot_dir, resolved_sandbox_run_dir, data_dir = _resolve_lifespan_paths(
                resolved_db_path=resolved_db_path,
                snapshot_dir=snapshot_dir,
                sandbox_run_base_dir=sandbox_run_base_dir,
                ephemeral_mem_root=ephemeral_mem_dir.name
                if ephemeral_mem_dir is not None
                else None,
            )
            try:
                if data_dir is not None:
                    instance_lock = DataDirInstanceLock(data_dir / INSTANCE_LOCK_FILENAME)
                    instance_lock.acquire()
                    persisted_image_id_path: Path | None = data_dir / SANDBOX_IMAGE_ID_FILENAME
                else:
                    persisted_image_id_path = None

                if sandbox_run_base_dir is not None and (
                    data_dir is None or not resolved_sandbox_run_dir.is_relative_to(data_dir)
                ):
                    sandbox_run_dir_lock = DataDirInstanceLock(
                        resolved_sandbox_run_dir / INSTANCE_LOCK_FILENAME
                    )
                    sandbox_run_dir_lock.acquire()
            except InstanceLockError as lock_exc:
                fastapi_app.state.startup_lock_error = lock_exc
                raise

            db = Database(resolved_db_path)
            created_sandbox_runner: SandboxRunner | None = None
            created_builtin_runner: BuiltinExtractorRunner | None = None
            created_docker_runner: DockerSandboxRunner | None = None
            active_browser_fetcher: PlanFetcherProtocol | None = None
            created_llm_transport: OpenAICompatTransport | None = None
            uninstall_log_redaction: Callable[[], None] | None = None
            active_analyst_service: AnalystService | None = None
            telegram_service: TelegramService | None = None
            active_repair_service: RepairerService | None = None
            radar_batch_service: RadarBatchService | None = None
            radar_scheduler: RadarScheduler | None = None
            explore_service: ExploreService | None = None
            try:
                await db.initialize()
                swept_count = await db.run(
                    lambda conn: RunRepository.sweep_stale_running(
                        conn,
                        finished_at=datetime.now(UTC),
                    )
                )
                if swept_count > 0:
                    logger.warning(
                        "Swept %d stale 'running' run(s) to 'interrupted' on startup",
                        swept_count,
                    )

                swept_explore_count = await db.run(
                    lambda conn: ExploreSessionRepository.sweep_stale_running(
                        conn,
                        finished_at=datetime.now(UTC),
                    )
                )
                if swept_explore_count > 0:
                    logger.warning(
                        "Swept %d stale 'running' explore session(s) to 'failed' on startup",
                        swept_explore_count,
                    )

                llm_budget_store = SqliteTokenBudgetStore(db)
                (
                    expired_budget_count,
                    pruned_budget_count,
                ) = await llm_budget_store.expire_stale_reservations()
                if expired_budget_count > 0:
                    logger.warning(
                        "Expired %d stale 'reserved' llm_budget_ledger row(s) on startup",
                        expired_budget_count,
                    )
                if pruned_budget_count > 0:
                    logger.info(
                        "Pruned %d old terminal llm_budget_ledger row(s) on startup",
                        pruned_budget_count,
                    )

                # M5 S1/C3/C4: Resolve external Fernet master key, hydrate DB secrets & live logs.
                master_key = load_or_create_master_key(
                    master_key_path=master_key_path,
                    is_memory_db=is_memory_db,
                )
                secret_store = SecretStore(master_key)
                secret_resolver = DatabaseSecretResolver(db, secret_store)
                persisted_secret_values = await db.run(
                    secret_store.list_all_plaintext_for_redaction
                )
                redaction_registry = SecretRedactionRegistry(persisted_secret_values)
                uninstall_log_redaction = install_log_record_redaction(
                    provider=redaction_registry.snapshot
                )

                snapshot_store = SnapshotStore(resolved_snapshot_dir)
                http_fetcher = Tier1HttpFetcher(
                    policy=active_policy,
                    secret_resolver=secret_resolver,
                    secrets_provider=redaction_registry.snapshot,
                )

                if browser_fetcher is not None:
                    active_browser_fetcher = browser_fetcher
                elif sandbox_runner is None:
                    resolved_browser_run_dir = _resolve_browser_run_dir(
                        browser_run_base_dir, resolved_sandbox_run_dir
                    )
                    expected_browser_image_id: str | None = None
                    try:
                        expected_browser_image_id = resolve_browser_image_id(data_dir=data_dir)
                    except ValueError as br_cfg_exc:
                        logger.error(
                            "Invalid faren-browser image pin (rebuild with "
                            "`uv run faren browser build`): %s",
                            br_cfg_exc,
                        )
                    browser_config = BrowserRunnerConfig(
                        run_base_dir=resolved_browser_run_dir,
                        allow_no_sandbox=parse_allow_no_sandbox_env(),
                        expected_image_id=expected_browser_image_id,
                        docker_bin=docker_bin or DEFAULT_BROWSER_DOCKER_BIN,
                    )
                    active_browser_fetcher = BrowserFetcher(
                        config=browser_config,
                        policy=active_policy,
                        data_dir=data_dir,
                    )

                if active_browser_fetcher is not None:
                    reap_browser_fn = getattr(active_browser_fetcher, "reap_orphans", None)
                    if callable(reap_browser_fn):
                        try:
                            reap_br_outcome = reap_browser_fn()
                            if inspect.isawaitable(reap_br_outcome):
                                await reap_br_outcome
                        except Exception:
                            logger.warning(
                                "Startup orphan browser reap failed; continuing without browser",
                                exc_info=True,
                            )
                    check_br_health_fn = getattr(
                        active_browser_fetcher, "check_health_status", None
                    )
                    if callable(check_br_health_fn):
                        try:
                            br_health_outcome = check_br_health_fn(force=True)
                            if inspect.isawaitable(br_health_outcome):
                                await br_health_outcome
                        except Exception:
                            logger.warning(
                                "Startup browser health probe failed",
                                exc_info=True,
                            )

                fetcher = AcquisitionDispatcher(
                    http_fetcher=http_fetcher,
                    browser_fetcher=active_browser_fetcher,
                )

                sandbox_semaphore: asyncio.Semaphore | None = None
                active_docker_runner: SandboxRunner | None = None
                active_sandbox_runner: SandboxRunner
                sandbox_image_pin_source: SandboxImagePinSource = "none"
                if sandbox_runner is not None:
                    active_sandbox_runner = sandbox_runner
                else:
                    created_builtin_runner = BuiltinExtractorRunner(
                        create_default_builtin_registry(),
                        snapshot_store.open_reader,
                    )
                    if docker_runner is not None:
                        active_docker_runner = docker_runner
                    else:
                        sandbox_semaphore = asyncio.Semaphore(DEFAULT_MAX_CONCURRENT_SANDBOXES)
                        env_image_digest = os.environ.get(
                            FAREN_SANDBOX_IMAGE_DIGEST_ENV, ""
                        ).strip()
                        try:
                            docker_config = DockerSandboxConfig.from_env(
                                resolved_sandbox_run_dir,
                                persisted_image_id_path=persisted_image_id_path,
                                docker_bin=docker_bin,
                            )
                        except ValueError as cfg_exc:
                            reason = (
                                f"Invalid Docker sandbox configuration/pin "
                                f"(rebuild with `uv run faren sandbox build`): {cfg_exc}"
                            )
                            logger.error(
                                "%s; continuing with built-in extractors available",
                                reason,
                            )
                            active_docker_runner = _UnavailableCodeSandboxRunner(reason)
                            sandbox_image_pin_source = "none"
                        else:
                            if docker_config.expected_image_id is None:
                                sandbox_image_pin_source = "none"
                            elif env_image_digest:
                                sandbox_image_pin_source = "env"
                            else:
                                sandbox_image_pin_source = "file"
                            created_docker_runner = DockerSandboxRunner(
                                config=docker_config,
                                reader_factory=snapshot_store.open_reader,
                                semaphore=sandbox_semaphore,
                            )
                            active_docker_runner = created_docker_runner

                    reap_fn = getattr(active_docker_runner, "reap_orphans", None)
                    if callable(reap_fn):
                        try:
                            reap_outcome = reap_fn()
                            reap_report = (
                                await reap_outcome
                                if inspect.isawaitable(reap_outcome)
                                else reap_outcome
                            )
                        except Exception:
                            logger.warning(
                                "Startup orphan sandbox reap failed; continuing without Docker",
                                exc_info=True,
                            )
                        else:
                            if isinstance(reap_report, ReapReport):
                                if not reap_report.docker_available:
                                    logger.warning(
                                        "Docker sandbox unavailable during startup orphan reap "
                                        "(run_base_dir=%s, stale_run_dirs_removed=%d); "
                                        "continuing with built-in extractors available",
                                        resolved_sandbox_run_dir,
                                        reap_report.run_dirs_removed,
                                    )
                                elif (
                                    reap_report.containers_removed > 0
                                    or reap_report.run_dirs_removed > 0
                                ):
                                    logger.warning(
                                        "Reaped %d orphan sandbox container(s) and %d stale "
                                        "run dir(s) on startup",
                                        reap_report.containers_removed,
                                        reap_report.run_dirs_removed,
                                    )

                    active_sandbox_runner = DispatchingSandboxRunner(
                        builtin_runner=created_builtin_runner,
                        code_runner=active_docker_runner,
                    )
                    created_sandbox_runner = active_sandbox_runner

                logger.info("Sandbox image pin source: %s", sandbox_image_pin_source)

                explicit_secrets_env = os.environ.get(FAREN_SECRETS_PATH_ENV, "").strip()
                resolved_secrets_path = (
                    secrets_env_path
                    if secrets_env_path is not None
                    else (None if explicit_secrets_env else DEFAULT_SECRETS_ENV_PATH)
                )
                telegram_config, telegram_secrets = load_telegram_config(
                    secrets_path=secrets_env_path,
                    dev_loopback_allow=active_policy.dev_loopback_allow,
                    self_bind_port=valid_bind_port,
                )
                if telegram_secrets:
                    redaction_registry.add(telegram_secrets)

                set_paid_models_choice(await db.run(load_paid_models_choice))

                llm_clock = time.monotonic
                active_llm: Any
                llm_configured: bool
                openrouter_api_key: str | None = None
                target_secrets: tuple[str, ...] = ()
                if llm is not None:
                    active_llm = llm
                    llm_configured = not isinstance(llm, ForbiddenLLM)
                    if isinstance(llm, LLMRouter):
                        target_secrets = _collect_router_secrets(llm.config, api_key=None)
                        openrouter_api_key = _extract_openrouter_api_key_from_config(llm.config)
                        redaction_registry.add(target_secrets)
                else:
                    global_budget = _resolve_global_daily_token_budget(global_daily_token_budget)
                    api_key = load_openrouter_api_key(secrets_path=resolved_secrets_path)
                    openrouter_api_key = api_key
                    if api_key:
                        redaction_registry.add_one(api_key)
                    provider_keys = await db.run(
                        lambda conn: ProviderKeys(
                            ProviderRepository.load(conn), secret_store, api_key
                        )
                    )
                    redaction_registry.add(provider_keys.values())
                    router_config = await db.run(
                        lambda conn: _build_lifespan_router_config(
                            conn,
                            api_key=api_key,
                            self_bind_port=valid_bind_port,
                            keys=provider_keys,
                        )
                    )
                    if router_config is None:
                        active_llm = None
                        llm_configured = False
                        logger.info(
                            "LLM router not configured (no OPENROUTER_API_KEY and no enabled "
                            "model_configs); starting with exploration and Canary disabled"
                        )
                    else:
                        target_secrets = _collect_router_secrets(router_config, api_key=api_key)
                        redaction_registry.add(target_secrets)
                        rpm_limiter = KeyedRpmLimiter(
                            DEFAULT_LLM_REQUESTS_PER_MINUTE,
                            burst=DEFAULT_LLM_RPM_BURST,
                            clock=llm_clock,
                        )
                        created_llm_transport = OpenAICompatTransport()
                        active_llm = LLMRouter(
                            router_config,
                            created_llm_transport,
                            budget_store=llm_budget_store,
                            rpm_limiter=rpm_limiter,
                            global_daily_token_budget=global_budget,
                            clock=llm_clock,
                        )
                        llm_configured = True

                effective_analyst_llm = active_llm if analyst_llm is _UNSET else analyst_llm
                analyst_secrets = target_secrets
                if isinstance(effective_analyst_llm, LLMRouter) and (
                    effective_analyst_llm is not active_llm
                ):
                    extra_analyst_secrets = _collect_router_secrets(
                        effective_analyst_llm.config, api_key=None
                    )
                    redaction_registry.add(extra_analyst_secrets)
                    analyst_secrets = tuple(
                        dict.fromkeys((*target_secrets, *extra_analyst_secrets))
                    )

                # m1: Startup 0-LLM orphan repair sweep (runs even if LLM is currently disabled).
                def _sweep_orphaned_repairs(conn: sqlite3.Connection) -> tuple[int, int]:
                    sweep_now = datetime.now(UTC)
                    failed_rows = RepairAttemptRepository.fail_orphaned_running(
                        conn,
                        finished_at=sweep_now,
                        detail="interrupted_by_shutdown",
                    )
                    reset_sources = SourceRepository.reset_stuck_repair_states(
                        conn,
                        updated_at=sweep_now,
                    )
                    return len(failed_rows), len(reset_sources)

                swept_repairs, swept_stuck_sources = await db.run(_sweep_orphaned_repairs)
                if swept_repairs > 0 or swept_stuck_sources > 0:
                    logger.warning(
                        "Startup repair sweep marked %d running attempt(s) failed and reset %d "
                        "stuck source(s) to needs_attention",
                        swept_repairs,
                        swept_stuck_sources,
                    )

                run_concurrency_semaphore = asyncio.Semaphore(
                    DEFAULT_MAX_CONCURRENT_BACKGROUND_RUNS
                )
                lock_registry = SourceLockRegistry()
                telegram_service = TelegramService(
                    db=db,
                    config=telegram_config,
                    policy=active_policy,
                    self_bind_port=valid_bind_port,
                    transport=telegram_transport,
                    secrets_provider=redaction_registry.snapshot,
                    locale_resolver=AppSettingsRepository.get_ui_locale,
                )
                preference_rule_service = PreferenceRuleService(
                    db=db,
                    llm=effective_analyst_llm,
                    secrets_provider=redaction_registry.snapshot,
                )
                active_analyst_service = (
                    analyst_service
                    if analyst_service is not None
                    else AnalystService(
                        db=db,
                        llm=effective_analyst_llm,
                        event_publisher=bus,
                        secrets=analyst_secrets,
                        locale_resolver=AppSettingsRepository.get_ui_locale,
                        summaries_enabled=AppSettingsRepository.get_summarize_changes,
                        secrets_provider=redaction_registry.snapshot,
                        telegram_notifier=telegram_service,
                    )
                )
                # C8: Preserve ForbiddenLLM when enable_self_healing is None; disable cleanly when
                # llm=None or enable_self_healing=False.
                self_healing_active = (
                    (active_llm is not None)
                    if enable_self_healing is None
                    else (enable_self_healing and active_llm is not None)
                )
                active_health_canary: HealthCanary | None = (
                    HealthCanary(
                        active_llm,
                        db,
                        sandbox_runner=active_sandbox_runner,
                        secrets=target_secrets,
                        secrets_provider=redaction_registry.snapshot,
                    )
                    if self_healing_active
                    else None
                )
                source_events = IncidentNotifyingPublisher(bus, db=db, telegram=telegram_service)
                active_repair_service = (
                    RepairerService(
                        db=db,
                        snapshot_store=snapshot_store,
                        sandbox_runner=active_sandbox_runner,
                        fetcher=fetcher,
                        llm=active_llm,
                        lock_registry=lock_registry,
                        event_publisher=source_events,
                        secrets=target_secrets,
                        secrets_provider=redaction_registry.snapshot,
                    )
                    if self_healing_active
                    else None
                )
                orchestrator = SourceRunOrchestrator(
                    db=db,
                    fetcher=fetcher,
                    snapshot_store=snapshot_store,
                    sandbox_runner=active_sandbox_runner,
                    event_publisher=source_events,
                    llm=active_llm,
                    analyst_service=active_analyst_service,
                    health_canary=active_health_canary,
                    repair_service=active_repair_service,
                    lock_registry=lock_registry,
                    secrets=target_secrets,
                    secrets_provider=redaction_registry.snapshot,
                )
                spec_manager = SpecManager(
                    db=db,
                    snapshot_store=snapshot_store,
                    sandbox=active_sandbox_runner,
                    policy=active_policy,
                    source_locks=lock_registry,
                    event_bus=bus,
                    secrets_provider=redaction_registry.snapshot,
                )
                mcp_locks = McpServerLockRegistry()
                mcp_client = McpClientManager(
                    policy=active_policy,
                    secret_resolver=secret_resolver,
                    secrets_provider=redaction_registry.snapshot,
                    transport=mcp_transport,
                    self_bind_port=valid_bind_port,
                )
                tool_registry = ToolRegistry(
                    db=db,
                    client=mcp_client,
                    policy=active_policy,
                    self_bind_port=valid_bind_port,
                    secrets_provider=redaction_registry.snapshot,
                    locks=mcp_locks,
                )
                action_queue_service = ActionQueueService(
                    db=db,
                    client=mcp_client,
                    locks=mcp_locks,
                    secrets_provider=redaction_registry.snapshot,
                )
                skill_service = SkillService(
                    db=db,
                    secrets_provider=redaction_registry.snapshot,
                )
                radar_batch_service = RadarBatchService(
                    db=db,
                    executor=orchestrator,
                    analyst_service=active_analyst_service,
                    concurrency_semaphore=run_concurrency_semaphore,
                )
                radar_scheduler = RadarScheduler(
                    db=db,
                    executor=orchestrator,
                    concurrency_semaphore=run_concurrency_semaphore,
                    tick_interval_s=scheduler_tick_interval_s,
                )
                explore_service = ExploreService(
                    db=db,
                    fetcher=fetcher,
                    snapshot_store=snapshot_store,
                    sandbox_runner=active_sandbox_runner,
                    orchestrator=orchestrator,
                    fetch_policy=active_policy,
                    event_publisher=bus,
                    llm=active_llm,
                    clock=llm_clock,
                    secrets=target_secrets,
                    secrets_provider=redaction_registry.snapshot,
                )

                # n6 + M5 S5 + M6a M5 + M7 P3: Startup-only retention & expired-token pruning.
                prune_now = datetime.now(UTC)
                retention_cutoff = prune_now - timedelta(days=DEFAULT_RETENTION_DAYS)

                def _prune_retention(
                    conn: sqlite3.Connection,
                ) -> tuple[int, int, int, int, int, int]:
                    pruned_alerts = AlertRepository.prune_older_than(conn, cutoff=retention_cutoff)
                    pruned_briefs = RadarBriefRepository.prune_older_than(
                        conn, cutoff=retention_cutoff
                    )
                    pruned_run_events = RunEventRepository.prune_older_than(
                        conn, cutoff=retention_cutoff
                    )
                    pruned_audit = AuditLogRepository.prune_older_than(
                        conn, cutoff=retention_cutoff
                    )
                    pruned_mcp_calls = McpToolCallRepository.prune_older_than(
                        conn, cutoff=retention_cutoff
                    )
                    pruned_tg_tokens = TelegramCallbackTokenRepository.prune_expired(
                        conn, now=prune_now
                    )
                    return (
                        pruned_briefs,
                        pruned_alerts,
                        pruned_run_events,
                        pruned_audit,
                        pruned_mcp_calls,
                        pruned_tg_tokens,
                    )

                (
                    pruned_briefs,
                    pruned_alerts,
                    pruned_events,
                    pruned_audit,
                    pruned_mcp_calls,
                    pruned_tg_tokens,
                ) = await db.run(_prune_retention)
                if (
                    pruned_briefs > 0
                    or pruned_alerts > 0
                    or pruned_events > 0
                    or pruned_audit > 0
                    or pruned_mcp_calls > 0
                    or pruned_tg_tokens > 0
                ):
                    logger.info(
                        "Pruned %d briefs, %d alerts, %d run_events, %d audit_log, "
                        "%d mcp_tool_calls (> %d days), %d expired telegram tokens on startup",
                        pruned_briefs,
                        pruned_alerts,
                        pruned_events,
                        pruned_audit,
                        pruned_mcp_calls,
                        DEFAULT_RETENTION_DAYS,
                        pruned_tg_tokens,
                    )

                # C3: Crash recovery sweep converting orphaned pending briefs to fallback_host.
                recovered_briefs = await active_analyst_service.sweep_pending_briefs_on_startup()
                if recovered_briefs > 0:
                    logger.warning(
                        "Recovered %d orphaned 'pending' radar_brief(s) via fallback_host on startup",  # noqa: E501
                        recovered_briefs,
                    )

                # M6b I4: Exact pending_actions startup sequence:
                # (1) sweep orphaned 'executing' -> (2) expire overdue 'pending' -> (3) 90d prune.
                (
                    swept_actions,
                    expired_actions,
                    pruned_actions,
                ) = await action_queue_service.startup_maintenance(
                    retention_days=DEFAULT_RETENTION_DAYS
                )
                if swept_actions > 0 or expired_actions > 0 or pruned_actions > 0:
                    logger.info(
                        "Startup pending_actions maintenance: swept %d orphaned executing, "
                        "expired %d overdue, pruned %d terminal (> %d days)",
                        swept_actions,
                        expired_actions,
                        pruned_actions,
                        DEFAULT_RETENTION_DAYS,
                    )

                fastapi_app.state.db = db
                fastapi_app.state.secret_store = secret_store
                fastapi_app.state.redaction_registry = redaction_registry
                fastapi_app.state.spec_manager = spec_manager
                fastapi_app.state.mcp_client = mcp_client
                fastapi_app.state.tool_registry = tool_registry
                fastapi_app.state.action_queue_service = action_queue_service
                fastapi_app.state.skill_service = skill_service
                fastapi_app.state.preference_rule_service = preference_rule_service
                fastapi_app.state.telegram_service = telegram_service
                fastapi_app.state.model_config_lock = asyncio.Lock()
                fastapi_app.state.openrouter_api_key = openrouter_api_key
                fastapi_app.state.instance_lock = instance_lock
                fastapi_app.state.sandbox_run_dir_lock = sandbox_run_dir_lock
                fastapi_app.state.llm_budget_store = llm_budget_store
                fastapi_app.state.llm = active_llm
                fastapi_app.state.llm_configured = llm_configured
                fastapi_app.state.llm_transport = created_llm_transport
                fastapi_app.state.fetch_policy = active_policy
                fastapi_app.state.dev_loopback_allow = dev_allow_list
                fastapi_app.state.snapshot_store = snapshot_store
                fastapi_app.state.http_fetcher = http_fetcher
                fastapi_app.state.browser_fetcher = active_browser_fetcher
                fastapi_app.state.fetcher = fetcher
                fastapi_app.state.sandbox_semaphore = sandbox_semaphore
                fastapi_app.state.run_concurrency_semaphore = run_concurrency_semaphore
                fastapi_app.state.docker_runner = active_docker_runner
                fastapi_app.state.sandbox_runner = active_sandbox_runner
                fastapi_app.state.sandbox_run_base_dir = resolved_sandbox_run_dir
                fastapi_app.state.sandbox_image_pin_source = sandbox_image_pin_source
                fastapi_app.state.analyst_service = active_analyst_service
                fastapi_app.state.health_canary = active_health_canary
                fastapi_app.state.repair_service = active_repair_service
                fastapi_app.state.orchestrator = orchestrator
                fastapi_app.state.radar_batch_service = radar_batch_service
                fastapi_app.state.radar_scheduler = radar_scheduler
                fastapi_app.state.explore_service = explore_service

                # C9 + M7 C3: Start background scheduler & optional Telegram callback check
                # ONLY when explicitly enabled (CLI `faren`).
                if enable_scheduler:
                    radar_scheduler.start()
                    if telegram_service.configured:
                        telegram_service.start_poller()

                yield
            finally:
                fastapi_app.state.shutting_down = True
                shutdown_assertion: AssertionError | None = None

                # C9 + n7 + M4b n3 + M7 C3 strict 2-phase shutdown order:
                # 1. RadarScheduler + TelegramService.stop_poller -> 2. RadarBatchService
                # -> 3. AnalystService -> 4. TelegramService.close -> 5. Repairer/Explore/EventBus
                # /Browser/Sandbox/LLM transport -> 6. uninstall_log_redaction -> 7. Database.
                if radar_scheduler is not None:
                    try:
                        await radar_scheduler.close()
                    except AssertionError as exc:
                        if shutdown_assertion is None:
                            shutdown_assertion = exc
                    except Exception:
                        logger.warning(
                            "Failed to close RadarScheduler during shutdown",
                            exc_info=True,
                        )
                if telegram_service is not None:
                    try:
                        await telegram_service.stop_poller()
                    except AssertionError as exc:
                        if shutdown_assertion is None:
                            shutdown_assertion = exc
                    except Exception:
                        logger.warning(
                            "Failed to stop Telegram poller during shutdown",
                            exc_info=True,
                        )
                if radar_batch_service is not None:
                    try:
                        await radar_batch_service.close()
                    except AssertionError as exc:
                        if shutdown_assertion is None:
                            shutdown_assertion = exc
                    except Exception:
                        logger.warning(
                            "Failed to close RadarBatchService during shutdown",
                            exc_info=True,
                        )
                if active_analyst_service is not None:
                    try:
                        await active_analyst_service.close()
                    except AssertionError as exc:
                        if shutdown_assertion is None:
                            shutdown_assertion = exc
                    except Exception:
                        logger.warning(
                            "Failed to close AnalystService during shutdown",
                            exc_info=True,
                        )
                if telegram_service is not None:
                    try:
                        await telegram_service.close()
                    except AssertionError as exc:
                        if shutdown_assertion is None:
                            shutdown_assertion = exc
                    except Exception:
                        logger.warning(
                            "Failed to close TelegramService during shutdown",
                            exc_info=True,
                        )
                if active_repair_service is not None:
                    try:
                        await active_repair_service.close()
                    except AssertionError as exc:
                        if shutdown_assertion is None:
                            shutdown_assertion = exc
                    except Exception:
                        logger.warning(
                            "Failed to close RepairerService during shutdown",
                            exc_info=True,
                        )
                if explore_service is not None:
                    try:
                        await explore_service.close()
                    except AssertionError as exc:
                        if shutdown_assertion is None:
                            shutdown_assertion = exc
                    except Exception:
                        logger.warning(
                            "Failed to close ExploreService during shutdown",
                            exc_info=True,
                        )
                active_bus: EventBus | None = getattr(fastapi_app.state, "event_bus", None)
                if active_bus is not None:
                    try:
                        active_bus.close_all()
                    except AssertionError as exc:
                        if shutdown_assertion is None:
                            shutdown_assertion = exc
                    except Exception:
                        logger.warning(
                            "Failed to close EventBus during shutdown",
                            exc_info=True,
                        )
                if active_browser_fetcher is not None:
                    aclose_browser_fn = getattr(active_browser_fetcher, "aclose", None)
                    if callable(aclose_browser_fn):
                        try:
                            br_close_res = aclose_browser_fn()
                            if inspect.isawaitable(br_close_res):
                                await br_close_res
                        except Exception:
                            logger.warning(
                                "Failed to close BrowserFetcher during shutdown",
                                exc_info=True,
                            )
                runners_to_close: list[object] = []
                seen_runner_ids: set[int] = set()
                fallback_runners: tuple[object, ...] = (
                    ()
                    if created_sandbox_runner is not None
                    else (created_docker_runner, created_builtin_runner)
                )
                for candidate in (
                    getattr(fastapi_app.state, "sandbox_runner", None),
                    created_sandbox_runner,
                    *fallback_runners,
                ):
                    if candidate is not None and id(candidate) not in seen_runner_ids:
                        seen_runner_ids.add(id(candidate))
                        runners_to_close.append(candidate)
                for candidate in runners_to_close:
                    await _close_runner_safely(candidate)
                if created_llm_transport is not None:
                    try:
                        await created_llm_transport.aclose()
                    except Exception:
                        logger.warning(
                            "Failed to close LLM transport during shutdown",
                            exc_info=True,
                        )
                if uninstall_log_redaction is not None:
                    try:
                        uninstall_log_redaction()
                    except Exception:
                        logger.warning(
                            "Failed to uninstall log redaction during shutdown",
                            exc_info=True,
                        )
                fastapi_app.state.explore_service = None
                fastapi_app.state.telegram_service = None
                fastapi_app.state.preference_rule_service = None
                fastapi_app.state.skill_service = None
                fastapi_app.state.action_queue_service = None
                fastapi_app.state.tool_registry = None
                fastapi_app.state.mcp_client = None
                fastapi_app.state.spec_manager = None
                fastapi_app.state.secret_store = None
                fastapi_app.state.redaction_registry = None
                fastapi_app.state.model_config_lock = None
                fastapi_app.state.openrouter_api_key = None
                set_paid_models_choice(None)
                fastapi_app.state.radar_scheduler = None
                fastapi_app.state.radar_batch_service = None
                fastapi_app.state.orchestrator = None
                fastapi_app.state.repair_service = None
                fastapi_app.state.health_canary = None
                fastapi_app.state.analyst_service = None
                fastapi_app.state.run_concurrency_semaphore = None
                fastapi_app.state.sandbox_runner = None
                fastapi_app.state.docker_runner = None
                fastapi_app.state.sandbox_semaphore = None
                fastapi_app.state.sandbox_run_base_dir = sandbox_run_base_dir
                fastapi_app.state.sandbox_image_pin_source = "none"
                fastapi_app.state.fetcher = None
                fastapi_app.state.browser_fetcher = None
                fastapi_app.state.http_fetcher = None
                fastapi_app.state.snapshot_store = None
                fastapi_app.state.fetch_policy = None
                fastapi_app.state.dev_loopback_allow = []
                fastapi_app.state.llm_transport = None
                fastapi_app.state.llm_configured = False
                fastapi_app.state.llm = None
                fastapi_app.state.llm_budget_store = None
                fastapi_app.state.sandbox_run_dir_lock = None
                fastapi_app.state.instance_lock = None
                fastapi_app.state.db = None
                await db.close()
                if shutdown_assertion is not None:
                    raise shutdown_assertion
        finally:
            if sandbox_run_dir_lock is not None:
                sandbox_run_dir_lock.release()
            if instance_lock is not None:
                instance_lock.release()
            if ephemeral_mem_dir is not None:
                ephemeral_mem_dir.cleanup()

    app = _FarenFastAPI(
        title="FarenAI API",
        version=__version__,
        lifespan=lifespan,
        openapi_url="/openapi.json",
        docs_url=None,
        redoc_url=None,
    )
    app.state.db = None
    app.state.secret_store = None
    app.state.redaction_registry = None
    app.state.spec_manager = None
    app.state.mcp_client = None
    app.state.tool_registry = None
    app.state.action_queue_service = None
    app.state.skill_service = None
    app.state.preference_rule_service = None
    app.state.telegram_service = None
    app.state.model_config_lock = None
    app.state.openrouter_api_key = None
    app.state.instance_lock = None
    app.state.sandbox_run_dir_lock = None
    app.state.startup_lock_error = None
    app.state.llm_budget_store = None
    app.state.llm = None
    app.state.llm_configured = False
    app.state.llm_transport = None
    app.state.db_path = db_path
    app.state.bind_port = valid_bind_port
    app.state.heartbeat_interval_s = heartbeat_interval_s
    app.state.allowed_origin_ports = validated_ports
    app.state.event_bus = bus
    app.state.snapshot_dir = snapshot_dir
    app.state.sandbox_run_base_dir = sandbox_run_base_dir
    app.state.sandbox_image_pin_source = "none"
    app.state.fetch_policy = None
    app.state.dev_loopback_allow = []
    app.state.snapshot_store = None
    app.state.http_fetcher = None
    app.state.browser_fetcher = None
    app.state.fetcher = None
    app.state.sandbox_semaphore = None
    app.state.run_concurrency_semaphore = None
    app.state.docker_runner = None
    app.state.sandbox_runner = None
    app.state.analyst_service = None
    app.state.orchestrator = None
    app.state.radar_batch_service = None
    app.state.radar_scheduler = None
    app.state.enable_scheduler = enable_scheduler
    app.state.explore_service = None
    app.state.shutting_down = False
    app.state.server = None

    if session_signer is not None:
        app.add_middleware(SessionMiddleware, signer=session_signer)
    app.add_middleware(
        LocalhostGuardMiddleware,
        allowed_origin_ports=validated_ports,
        public_origins=public_origins,
    )

    @app.get("/api/health", response_model=HealthResponse, tags=["system"])
    async def health(request: Request) -> HealthResponse:
        db: Database | None = getattr(request.app.state, "db", None)
        if db is None:
            raise HTTPException(status_code=503, detail="Database is not initialized")
        journal_mode = await db.journal_mode()
        schema_version = await db.schema_version()
        dev_allow: list[str] = list(getattr(request.app.state, "dev_loopback_allow", []))
        pin_source: SandboxImagePinSource = getattr(
            request.app.state,
            "sandbox_image_pin_source",
            "none",
        )
        llm_configured = bool(getattr(request.app.state, "llm_configured", False))
        browser_available = False
        browser_sandbox_mode: BrowserSandboxMode = "unavailable"
        active_br = getattr(request.app.state, "browser_fetcher", None)
        if active_br is not None:
            check_fn = getattr(active_br, "check_health_status", None)
            if callable(check_fn):
                br_res = check_fn()
                br_info = await br_res if inspect.isawaitable(br_res) else br_res
                if isinstance(br_info, BrowserHealthInfo):
                    browser_available = br_info.available
                    browser_sandbox_mode = br_info.sandbox_mode
            else:
                get_fn = getattr(active_br, "get_health_status", None)
                if callable(get_fn):
                    br_info = get_fn()
                    if isinstance(br_info, BrowserHealthInfo):
                        browser_available = br_info.available
                        browser_sandbox_mode = br_info.sandbox_mode
        return HealthResponse(
            status="ok",
            version=__version__,
            db_journal_mode=journal_mode,
            schema_version=schema_version,
            dev_loopback_allow=dev_allow,
            sandbox_image_pin_source=pin_source,
            llm_configured=llm_configured,
            browser_available=browser_available,
            browser_sandbox_mode=browser_sandbox_mode,
        )

    app.include_router(create_sse_router())
    app.include_router(create_explore_router())
    app.include_router(create_sources_router())
    app.include_router(create_xray_router())
    app.include_router(create_radars_router())
    app.include_router(create_today_router())
    app.include_router(create_settings_router())
    app.include_router(create_providers_router())
    app.include_router(create_mcp_router())
    app.include_router(create_actions_router())
    app.include_router(create_skills_router())
    app.include_router(create_preferences_router())
    app.include_router(create_telegram_router())
    app.include_router(create_templates_router())
    app.include_router(create_auth_router(session_signer))
    if session_signer is not None:
        mount_interface(app, ui_dir)

    return app


__all__ = ["HealthResponse", "create_app"]
