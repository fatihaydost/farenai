"""Push the alert of a source that now waits for the user, next to the in-app alert."""

from __future__ import annotations

import asyncio
import logging

from faren.events import EventPublisher, HealthChangedEvent, SSEEvent
from faren.notify.telegram import TelegramService
from faren.storage.db import Database
from faren.storage.repositories import AlertRepository, AppSettingsRepository

logger = logging.getLogger(__name__)


class IncidentNotifyingPublisher:
    """Forward every event, and send the stored alert when a source needs attention.

    The alert is written in the same transaction as the event, and events are published after
    the commit, so the alert is always there by the time this runs.
    """

    def __init__(self, inner: EventPublisher, *, db: Database, telegram: TelegramService) -> None:
        self._inner = inner
        self._db = db
        self._telegram = telegram
        self._tasks: set[asyncio.Task[None]] = set()

    def publish(self, event: SSEEvent) -> int:
        """Publish ``event`` and schedule the push without blocking the caller."""
        delivered = self._inner.publish(event)
        if (
            isinstance(event, HealthChangedEvent)
            and event.source_id is not None
            and event.payload.new_state == "needs_attention"
            and self._telegram.configured
        ):
            task = asyncio.create_task(self._push(event.source_id, event.run_id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return delivered

    async def _push(self, source_id: str, run_id: str | None) -> None:
        try:
            alert, locale = await self._db.run(
                lambda conn: (
                    AlertRepository.latest_incident(conn, source_id, run_id=run_id),
                    AppSettingsRepository.get_ui_locale(conn),
                )
            )
            if alert is not None:
                await self._telegram.send_alert_now(brief=None, alert=alert, locale=locale)
        except Exception:
            logger.warning("Incident push failed for source %s", source_id, exc_info=True)


__all__ = ["IncidentNotifyingPublisher"]
