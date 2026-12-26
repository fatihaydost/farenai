"""REST route behind the Today page: stored findings of every source, without an LLM call."""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request

from faren.api.dto import TodayItemDTO, TodayLatestDTO, TodayResponse, TodaySourceDTO
from faren.radar.today import load_today
from faren.storage.db import Database
from faren.storage.repositories import AppSettingsRepository
from faren.time import UtcDatetime


def create_today_router() -> APIRouter:
    """Build the router for ``GET /api/today``."""
    router = APIRouter()

    @router.get("/api/today", response_model=TodayResponse)
    async def get_today(
        request: Request,
        since: Annotated[UtcDatetime, Query(description="Start of the reader's day, in UTC.")],
        today: Annotated[date, Query(description="The reader's calendar day.")],
    ) -> TodayResponse:
        db: Database | None = getattr(request.app.state, "db", None)
        if db is None:
            raise HTTPException(status_code=503, detail="Database is not initialized")

        def _load(conn: sqlite3.Connection) -> list[TodaySourceDTO]:
            locale = AppSettingsRepository.get_ui_locale(conn)
            return [
                TodaySourceDTO(
                    source_id=found.source_id,
                    new_count=found.new_count,
                    changed_count=found.changed_count,
                    items=[
                        TodayItemDTO(
                            record_key=item.record_key,
                            kind=item.kind,
                            title=item.title,
                            url=item.url,
                            seen_at=item.seen_at,
                            published=item.published,
                            reason=item.reason,
                        )
                        for item in found.items
                    ],
                    latest=(
                        TodayLatestDTO(
                            title=found.latest.title,
                            url=found.latest.url,
                            published=found.latest.published,
                        )
                        if found.latest is not None
                        else None
                    ),
                )
                for found in load_today(conn, since=since, today=today, locale=locale)
            ]

        return TodayResponse(since=since, sources=await db.run(_load))

    return router
