"""M2c REST routes for autonomous exploration, preview approval, probation, replay, and deletion."""

from __future__ import annotations

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response

from faren.agent.service import (
    ExploreConflictError,
    ExploreService,
    ExploreSessionNotFoundError,
    ExploreValidationError,
    LLMNotConfiguredError,
)
from faren.api.dto import (
    ExploreApproveRequest,
    ExploreApproveResponse,
    ExploreRejectRequest,
    ExploreRejectResponse,
    ExploreSessionDTO,
    ExploreStartRequest,
    ExploreStartResponse,
    ProbationStatusResponse,
    ReExploreRequest,
    ReplayRequest,
    ReplayVerificationResponse,
    SourceDetailDTO,
    SourceSummaryDTO,
)
from faren.api.sources_router import (
    build_explore_session_dto,
    build_probation_verification_dto,
    build_source_detail_dto,
)
from faren.sandbox.base import SandboxConfigurationError
from faren.sources.orchestrator import (
    RunAlreadyInProgressError,
    SnapshotNotFoundError,
    SourceNotFoundError,
    SourceNotReadyError,
    SourceRepairInProgressError,
    SourceRunOrchestrator,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    ExploreSessionRepository,
    ProbationVerificationRepository,
    SourceRepository,
)

_EMPTY_APPROVE_REQUEST: ExploreApproveRequest = ExploreApproveRequest()


def _require_db(request: Request) -> Database:
    db: Database | None = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="Database is not initialized")
    return db


def _require_orchestrator(request: Request) -> SourceRunOrchestrator:
    orchestrator: SourceRunOrchestrator | None = getattr(request.app.state, "orchestrator", None)
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Run orchestrator is not initialized")
    return orchestrator


def _require_explore_service(request: Request) -> ExploreService:
    service: ExploreService | None = getattr(request.app.state, "explore_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Explore service is not initialized")
    return service


def create_explore_router() -> APIRouter:
    """Create the FastAPI router exposing the 9 M2c exploration, probation, and replay routes."""
    router = APIRouter(tags=["explore"])

    @router.post(
        "/api/sources/explore",
        status_code=202,
        response_model=ExploreStartResponse,
        responses={
            409: {"description": "Another exploration session is already running."},
            422: {"description": "Invalid source name, URL, goal, or literal-IP SSRF rejection."},
            503: {"description": "No LLM provider is configured."},
        },
    )
    async def start_source_explore(
        body: ExploreStartRequest,
        request: Request,
    ) -> ExploreStartResponse:
        service = _require_explore_service(request)
        try:
            source_row, session_row = await service.start_new_source_explore(
                name=body.name,
                seed_url=body.seed_url,
                goal=body.goal,
                fetch_tier=body.fetch_tier,
                secret_header_refs=body.secret_header_refs,
            )
        except ExploreValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ExploreConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except LLMNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        source_dto = SourceSummaryDTO(
            source_id=source_row.source_id,
            name=source_row.name,
            seed_url=source_row.seed_url,
            active_spec_version=source_row.active_spec_version,
            extractor_kind=None,
            fetch_tier=None,
            graduation_state=source_row.graduation_state,
            health_state=source_row.health_state,
            is_stale=source_row.is_stale,
            baseline_established=source_row.baseline_established,
            consecutive_suspect_runs=source_row.consecutive_suspect_runs,
            active_record_count=0,
            probation_verified_runs=source_row.probation_verified_runs,
            probation_required_runs=source_row.probation_required_runs,
            latest_explore_state=session_row.state,
            last_run_at=source_row.last_run_at,
            last_healthy_at=source_row.last_healthy_at,
            last_run_status=None,
            radar_id=source_row.radar_id,
            schedule_enabled=source_row.schedule_enabled,
            schedule_interval_s=source_row.schedule_interval_s,
            notify_on_gone=source_row.notify_on_gone,
            next_run_at=source_row.next_run_at,
            consecutive_fetch_errors=source_row.consecutive_fetch_errors,
        )
        return ExploreStartResponse(
            source=source_dto,
            session=build_explore_session_dto(session_row),
        )

    @router.get(
        "/api/sources/{source_id}/explore-session",
        response_model=ExploreSessionDTO,
        responses={404: {"description": "Source or latest explore session not found."}},
    )
    async def get_source_explore_session(
        source_id: str,
        request: Request,
    ) -> ExploreSessionDTO:
        db = _require_db(request)

        def _load(conn: sqlite3.Connection) -> ExploreSessionDTO | None:
            source = SourceRepository.get(conn, source_id)
            if source is None:
                return None
            session = ExploreSessionRepository.latest_for_source(conn, source.source_id)
            if session is None:
                return None
            return build_explore_session_dto(session)

        dto = await db.run(_load)
        if dto is None:
            raise HTTPException(
                status_code=404,
                detail=f"Explore session not found for source: {source_id!r}",
            )
        return dto

    @router.get(
        "/api/explore-sessions/{session_id}",
        response_model=ExploreSessionDTO,
        responses={404: {"description": "Explore session not found."}},
    )
    async def get_explore_session(
        session_id: str,
        request: Request,
    ) -> ExploreSessionDTO:
        db = _require_db(request)

        def _load(conn: sqlite3.Connection) -> ExploreSessionDTO | None:
            session = ExploreSessionRepository.get(conn, session_id)
            if session is None:
                return None
            return build_explore_session_dto(session)

        dto = await db.run(_load)
        if dto is None:
            raise HTTPException(
                status_code=404,
                detail=f"Explore session not found: {session_id!r}",
            )
        return dto

    @router.post(
        "/api/explore-sessions/{session_id}/approve",
        response_model=ExploreApproveResponse,
        responses={
            404: {"description": "Explore session or source not found."},
            409: {"description": "Session cannot be approved or source is busy."},
        },
    )
    async def approve_explore_session(
        session_id: str,
        request: Request,
        body: Annotated[ExploreApproveRequest, Body()] = _EMPTY_APPROVE_REQUEST,
    ) -> ExploreApproveResponse:
        db = _require_db(request)
        service = _require_explore_service(request)

        try:
            updated_source, updated_session, _saved_spec = await service.approve_session(
                session_id,
                untracked_fields=body.untracked_fields,
                schedule_enabled=body.schedule_enabled,
                schedule_interval_s=body.schedule_interval_s,
            )
        except ExploreValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ExploreSessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ExploreConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        def _load_detail(conn: sqlite3.Connection) -> SourceDetailDTO | None:
            current_source = SourceRepository.get(conn, updated_source.source_id)
            if current_source is None:
                return None
            return build_source_detail_dto(conn, current_source)

        detail = await db.run(_load_detail)
        if detail is None:
            raise HTTPException(
                status_code=500,
                detail=(
                    f"Failed to reload source {updated_source.source_id!r} "
                    "after committing approval"
                ),
            )
        return ExploreApproveResponse(
            source=detail,
            session=build_explore_session_dto(updated_session),
        )

    @router.post(
        "/api/explore-sessions/{session_id}/reject",
        response_model=ExploreRejectResponse,
        responses={
            404: {"description": "Explore session or source not found."},
            409: {"description": "Session cannot be rejected or another explore is running."},
            422: {"description": "Invalid feedback note."},
            503: {"description": "No LLM provider is configured for retry."},
        },
    )
    async def reject_explore_session(
        session_id: str,
        body: ExploreRejectRequest,
        request: Request,
    ) -> ExploreRejectResponse:
        service = _require_explore_service(request)

        try:
            rejected_row, next_row = await service.reject_session(
                session_id,
                feedback_note=body.feedback_note,
                retry=body.retry,
            )
        except ExploreSessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ExploreConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ExploreValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LLMNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        return ExploreRejectResponse(
            rejected_session=build_explore_session_dto(rejected_row),
            next_session=build_explore_session_dto(next_row) if next_row is not None else None,
        )

    @router.post(
        "/api/sources/{source_id}/re-explore",
        status_code=202,
        response_model=ExploreSessionDTO,
        responses={
            404: {"description": "Source not found."},
            409: {"description": "Source is busy, Schema Lock conflict, or explore running."},
            422: {"description": "Invalid feedback note."},
            503: {"description": "No LLM provider is configured."},
        },
    )
    async def reexplore_source(
        source_id: str,
        body: ReExploreRequest,
        request: Request,
    ) -> ExploreSessionDTO:
        service = _require_explore_service(request)

        try:
            session_row = await service.start_reexplore(
                source_id,
                feedback_note=body.feedback_note,
                confirm_schema_reset=body.confirm_schema_reset,
                fetch_tier=body.fetch_tier,
                seed_url=body.seed_url,
                secret_header_refs=body.secret_header_refs,
            )
        except ExploreSessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ExploreConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ExploreValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LLMNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        return build_explore_session_dto(session_row)

    @router.post(
        "/api/sources/{source_id}/replay",
        response_model=ReplayVerificationResponse,
        responses={
            404: {"description": "Source or owned snapshot bundle not found."},
            409: {
                "description": (
                    "Source is not in 'probation' state or another operation is in progress."
                )
            },
            503: {
                "description": (
                    "Sandbox runner is misconfigured or unavailable for this extractor."
                )
            },
        },
    )
    async def replay_source_verification(
        source_id: str,
        body: ReplayRequest,
        request: Request,
    ) -> ReplayVerificationResponse:
        orchestrator = _require_orchestrator(request)

        try:
            result = await orchestrator.replay_source(source_id, body.bundle_id)
        except (SourceNotFoundError, SnapshotNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (
            SourceNotReadyError,
            RunAlreadyInProgressError,
            SourceRepairInProgressError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SandboxConfigurationError as exc:
            detail = str(exc).strip() or "Sandbox runner is not configured for this extractor"
            raise HTTPException(status_code=503, detail=detail) from exc

        return ReplayVerificationResponse(
            source_id=result.source_id,
            bundle_id=result.bundle_id,
            spec_version=result.spec_version,
            outcome=result.outcome,
            probation_verified_runs=result.probation_verified_runs,
            probation_required_runs=result.probation_required_runs,
            graduation_state=result.graduation_state,
            overlap_score=result.overlap_score,
            grounded_canary_count=result.grounded_canary_count,
            llm_calls=result.llm_calls,
            total_tokens=result.total_tokens,
            detail=result.detail,
        )

    @router.get(
        "/api/sources/{source_id}/probation",
        response_model=ProbationStatusResponse,
        responses={404: {"description": "Source not found."}},
    )
    async def get_source_probation(
        source_id: str,
        request: Request,
    ) -> ProbationStatusResponse:
        db = _require_db(request)

        def _load(conn: sqlite3.Connection) -> ProbationStatusResponse | None:
            source = SourceRepository.get(conn, source_id)
            if source is None:
                return None
            verifications = ProbationVerificationRepository.list_for_source(conn, source.source_id)
            latest_failure_row = (
                ProbationVerificationRepository.latest_failure_for_source(
                    conn,
                    source.source_id,
                    spec_version=source.active_spec_version,
                )
                if source.active_spec_version is not None
                else None
            )
            return ProbationStatusResponse(
                source_id=source.source_id,
                active_spec_version=source.active_spec_version,
                graduation_state=source.graduation_state,
                probation_verified_runs=source.probation_verified_runs,
                probation_required_runs=source.probation_required_runs,
                verifications=[build_probation_verification_dto(row) for row in verifications],
                latest_failure=(
                    build_probation_verification_dto(latest_failure_row)
                    if latest_failure_row is not None
                    else None
                ),
            )

        status = await db.run(_load)
        if status is None:
            raise HTTPException(status_code=404, detail=f"Source not found: {source_id!r}")
        return status

    @router.delete(
        "/api/sources/{source_id}",
        status_code=204,
        response_class=Response,
        responses={
            404: {"description": "Source not found."},
            409: {
                "description": (
                    "Source is approved and confirm=true was not given, or it is busy, "
                    "being repaired or being explored."
                )
            },
        },
    )
    async def delete_unapproved_source(
        source_id: str,
        request: Request,
        confirm: Annotated[bool, Query()] = False,
    ) -> Response:
        """Delete a draft source; an approved one needs ``?confirm=true`` and loses its history."""
        service = _require_explore_service(request)

        try:
            await service.delete_source(source_id, allow_approved=confirm)
        except ExploreSessionNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ExploreConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return Response(status_code=204)

    return router


__all__ = ["create_explore_router"]
