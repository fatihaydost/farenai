"""Non-blocking HITL Pending Action Queue Service with atomic CAS and shared locking (M6b H2)."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from faren.actions.mcp_client import McpClientManager
from faren.actions.models import (
    MCP_TOOL_CALL_ERROR_MAX_BYTES,
    MCP_TOOL_CALL_RESULT_MAX_BYTES,
    McpServerRecord,
    missing_tool_params,
    redact_and_truncate_utf8,
    serialize_bounded_redacted_args,
)
from faren.actions.registry import McpServerBusyError, McpServerLockRegistry
from faren.ids import new_ulid
from faren.llm.redaction import redact_secrets
from faren.storage.db import Database
from faren.storage.repositories import (
    PENDING_ACTION_DECISION_NOTE_MAX_CHARS,
    PENDING_ACTION_RETENTION_DAYS,
    AuditLogRepository,
    McpServerRepository,
    McpServerRow,
    McpToolCallRepository,
    McpToolCallRow,
    McpToolPolicy,
    PendingActionRepository,
    PendingActionRow,
    PendingActionStatus,
)
from faren.time import validate_utc_datetime

logger = logging.getLogger(__name__)

DEFAULT_PENDING_ACTION_TTL_DAYS: int = 7


class ActionQueueError(Exception):
    """Base domain error for ``ActionQueueService`` operations."""


class ActionNotFoundError(ActionQueueError):
    """Raised when a ``pending_actions`` row does not exist (404)."""


class ActionConflictError(ActionQueueError):
    """Raised on non-pending, expired, missing/deleted server/tool, or busy server lock (409)."""


class ActionForbiddenError(ActionQueueError):
    """Raised when server is disabled or persisted tool policy is ``disabled`` (403)."""


class ActionValidationError(ActionQueueError):
    """Raised on invalid JSON-object arguments, oversized payload, or invalid note/filter (422)."""


@dataclass(frozen=True, slots=True)
class _ClaimBlocked:
    reason: str


@dataclass(frozen=True, slots=True)
class _ClaimIncomplete:
    reason: str


@dataclass(frozen=True, slots=True)
class _ClaimConflict:
    reason: str


@dataclass(frozen=True, slots=True)
class _ClaimNotFound:
    reason: str


@dataclass(frozen=True, slots=True)
class _ClaimAcquired:
    action: PendingActionRow
    server: McpServerRow


_ClaimOutcome = _ClaimAcquired | _ClaimBlocked | _ClaimIncomplete | _ClaimConflict | _ClaimNotFound


def _validate_decision_note(note: str | None) -> str | None:
    if note is None:
        return None
    if not isinstance(note, str):
        raise ActionValidationError("decision_note must be a string")
    for ch in note:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            if ch not in ("\n", "\r", "\t"):
                raise ActionValidationError("decision_note must not contain control characters")
    cleaned = " ".join(note.split()).strip()
    if not cleaned:
        return None
    if len(cleaned) > PENDING_ACTION_DECISION_NOTE_MAX_CHARS:
        raise ActionValidationError(
            f"decision_note exceeds maximum length ({PENDING_ACTION_DECISION_NOTE_MAX_CHARS} chars)"
        )
    return cleaned


def _parse_stored_args_object(raw_json: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ActionValidationError("Stored proposed arguments are not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ActionValidationError("Action arguments must be a JSON object")
    return dict(parsed)


class ActionQueueService:
    """Authoritative HITL Pending Action Queue sharing McpServerLockRegistry with ToolRegistry."""

    def __init__(
        self,
        *,
        db: Database,
        client: McpClientManager,
        locks: McpServerLockRegistry | None = None,
        secrets_provider: Callable[[], Iterable[str]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._client = client
        self._locks = locks if locks is not None else McpServerLockRegistry()
        self._secrets_provider = secrets_provider
        self._clock = clock if clock is not None else (lambda: datetime.now(UTC))

    def _now(self) -> datetime:
        return validate_utc_datetime(self._clock())

    def _active_secrets(self) -> tuple[str, ...]:
        if self._secrets_provider is None:
            return ()
        try:
            return tuple(s for s in self._secrets_provider() if s)
        except Exception:
            return ()

    def _scrub_error(self, message: str, secrets: tuple[str, ...]) -> str:
        return redact_and_truncate_utf8(
            message,
            max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
            secrets=secrets,
        )

    async def startup_maintenance(
        self,
        *,
        retention_days: int = PENDING_ACTION_RETENTION_DAYS,
    ) -> tuple[int, int, int]:
        """Run exact M6b I4 startup order: (1) orphan sweep, (2) expire overdue, (3) 90d prune."""
        now = self._now()
        cutoff = now - timedelta(days=retention_days)
        active_secrets = self._active_secrets()

        def _tx(conn: sqlite3.Connection) -> tuple[int, int, int]:
            orphans = PendingActionRepository.fail_orphaned_executing(
                conn,
                now=now,
                error_message="interrupted_by_shutdown",
                secrets=active_secrets,
            )
            expired = PendingActionRepository.expire_overdue(
                conn,
                now=now,
                secrets=active_secrets,
            )
            pruned = PendingActionRepository.prune_terminal_older_than(
                conn,
                cutoff=cutoff,
            )
            return orphans, expired, pruned

        return await self._db.run(_tx)

    async def list_actions(
        self,
        *,
        status: PendingActionStatus | None = None,
        radar_id: str | None = None,
        limit: int = 50,
    ) -> tuple[list[PendingActionRow], int]:
        """List actions newest-first alongside authoritative workspace ``pending_count`` (C1/I1)."""
        if isinstance(limit, bool) or limit < 1 or limit > 100:
            raise ActionValidationError("limit must be an integer between 1 and 100")
        if radar_id is not None and not radar_id.strip():
            raise ActionValidationError("radar_id must not be empty")
        now = self._now()
        active_secrets = self._active_secrets()

        def _tx(conn: sqlite3.Connection) -> tuple[list[PendingActionRow], int]:
            PendingActionRepository.expire_overdue(conn, now=now, secrets=active_secrets)
            items = PendingActionRepository.list_filtered(
                conn,
                status=status,
                radar_id=radar_id.strip() if radar_id is not None else None,
                limit=limit,
            )
            pending_count = PendingActionRepository.count_pending(conn)
            return items, pending_count

        try:
            return await self._db.run(_tx)
        except ValueError as exc:
            raise ActionValidationError(str(exc)) from exc

    async def get_action(self, action_id: str) -> PendingActionRow:
        """Return one pending action by ID (running lazy expiry first, C1/r1)."""
        if not isinstance(action_id, str) or not action_id.strip():
            raise ActionValidationError("action_id must not be empty")
        now = self._now()
        active_secrets = self._active_secrets()

        def _tx(conn: sqlite3.Connection) -> PendingActionRow | None:
            PendingActionRepository.expire_overdue(conn, now=now, secrets=active_secrets)
            return PendingActionRepository.get(conn, action_id.strip())

        row = await self._db.run(_tx)
        if row is None:
            raise ActionNotFoundError(f"Action {action_id!r} was not found")
        return row

    async def reject_action(
        self,
        action_id: str,
        *,
        decision_note: str | None = None,
    ) -> PendingActionRow:
        """Atomically transition an unexpired ``pending`` action to ``rejected`` without locking."""
        if not isinstance(action_id, str) or not action_id.strip():
            raise ActionValidationError("action_id must not be empty")
        clean_id = action_id.strip()
        clean_note = _validate_decision_note(decision_note)
        now = self._now()
        active_secrets = self._active_secrets()
        scrubbed_note = (
            redact_secrets(clean_note, active_secrets) if clean_note is not None else None
        )

        def _tx(conn: sqlite3.Connection) -> PendingActionRow | _ClaimConflict | _ClaimNotFound:
            PendingActionRepository.expire_overdue(conn, now=now, secrets=active_secrets)
            existing = PendingActionRepository.get(conn, clean_id)
            if existing is None:
                return _ClaimNotFound(f"Action {clean_id!r} was not found")
            if existing.status != "pending":
                return _ClaimConflict(
                    f"Action {clean_id!r} cannot be rejected because status is {existing.status!r}"
                )
            rejected = PendingActionRepository.reject_pending(
                conn,
                action_id=clean_id,
                decision_note=scrubbed_note,
                decided_at=now,
            )
            if rejected is None:
                return _ClaimConflict(f"Action {clean_id!r} is no longer pending")
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="action.rejected",
                resource_type="pending_action",
                resource_id=clean_id,
                detail={
                    "server_id": rejected.server_id,
                    "tool_name": rejected.tool_name,
                    "has_note": scrubbed_note is not None,
                },
                created_at=now,
                secrets=active_secrets,
            )
            return rejected

        result = await self._db.run(_tx)
        if isinstance(result, _ClaimNotFound):
            raise ActionNotFoundError(result.reason)
        if isinstance(result, _ClaimConflict):
            raise ActionConflictError(result.reason)
        return result

    async def approve_action(
        self,
        action_id: str,
        *,
        arguments: dict[str, Any] | None = None,
        decision_note: str | None = None,
    ) -> PendingActionRow:
        """Validate, lock, CAS-claim, execute via MCP, and settle an approved action (C1/H2)."""
        if not isinstance(action_id, str) or not action_id.strip():
            raise ActionValidationError("action_id must not be empty")
        clean_id = action_id.strip()
        clean_note = _validate_decision_note(decision_note)
        active_secrets = self._active_secrets()
        scrubbed_note = (
            redact_secrets(clean_note, active_secrets) if clean_note is not None else None
        )

        # C1: Validate optional edited arguments BEFORE acquiring lock or mutating DB (422).
        edited_args_json: str | None = None
        if arguments is not None:
            if not isinstance(arguments, dict):
                raise ActionValidationError("arguments must be a JSON object")
            try:
                edited_args_json = serialize_bounded_redacted_args(
                    arguments,
                    secrets=active_secrets,
                )
            except ValueError as exc:
                raise ActionValidationError(str(exc)) from exc

        # Pre-lock lazy expiry & read: reject 404, non-pending, expired, or server_id IS NULL (409).
        pre_now = self._now()

        def _pre_read_tx(
            conn: sqlite3.Connection,
        ) -> PendingActionRow | _ClaimConflict | _ClaimNotFound:
            PendingActionRepository.expire_overdue(conn, now=pre_now, secrets=active_secrets)
            existing = PendingActionRepository.get(conn, clean_id)
            if existing is None:
                return _ClaimNotFound(f"Action {clean_id!r} was not found")
            if existing.status != "pending":
                return _ClaimConflict(
                    f"Action {clean_id!r} cannot be approved because status is {existing.status!r}"
                )
            if existing.server_id is None:
                return _ClaimConflict(
                    f"Action {clean_id!r} cannot be approved because its MCP server was deleted"
                )
            return existing

        pre_result = await self._db.run(_pre_read_tx)
        if isinstance(pre_result, _ClaimNotFound):
            raise ActionNotFoundError(pre_result.reason)
        if isinstance(pre_result, _ClaimConflict):
            raise ActionConflictError(pre_result.reason)

        target_server_id = pre_result.server_id
        if target_server_id is None:
            raise ActionConflictError(
                f"Action {clean_id!r} cannot be approved because its MCP server was deleted"
            )

        if arguments is not None and edited_args_json is not None:
            effective_arguments = dict(arguments)
            executed_args_json = edited_args_json
        else:
            effective_arguments = _parse_stored_args_object(pre_result.proposed_args_json)
            try:
                executed_args_json = serialize_bounded_redacted_args(
                    effective_arguments,
                    secrets=active_secrets,
                )
            except ValueError as exc:
                raise ActionValidationError(str(exc)) from exc

        # C1: Acquire shared per-server lock and hold across ENTIRE claim -> call_tool -> settle.
        try:
            lock_ctx = self._locks.acquire(target_server_id)
            async with lock_ctx:
                return await self._claim_execute_and_settle_locked(
                    action_id=clean_id,
                    expected_server_id=target_server_id,
                    effective_arguments=effective_arguments,
                    executed_args_json=executed_args_json,
                    decision_note=scrubbed_note,
                )
        except McpServerBusyError as exc:
            raise ActionConflictError(str(exc)) from exc

    async def _claim_execute_and_settle_locked(
        self,
        *,
        action_id: str,
        expected_server_id: str,
        effective_arguments: dict[str, Any],
        executed_args_json: str,
        decision_note: str | None,
    ) -> PendingActionRow:
        claim_secrets = self._active_secrets()

        def _claim_tx(conn: sqlite3.Connection) -> _ClaimOutcome:
            tx_now = self._now()
            PendingActionRepository.expire_overdue(conn, now=tx_now, secrets=claim_secrets)
            current = PendingActionRepository.get(conn, action_id)
            if current is None:
                return _ClaimNotFound(f"Action {action_id!r} was not found")
            if current.status != "pending":
                return _ClaimConflict(
                    f"Action {action_id!r} cannot be approved because status is {current.status!r}"
                )
            if current.expires_at <= tx_now:
                PendingActionRepository.expire_overdue(conn, now=tx_now, secrets=claim_secrets)
                return _ClaimConflict(f"Action {action_id!r} has expired")
            if current.server_id is None or current.server_id != expected_server_id:
                return _ClaimConflict(
                    f"Action {action_id!r} cannot be approved because its MCP server changed "
                    "or was deleted"
                )
            server_row = McpServerRepository.get(conn, current.server_id)
            if server_row is None:
                return _ClaimConflict(
                    f"MCP server {current.server_id!r} no longer exists for action {action_id!r}"
                )
            server_record = McpServerRecord.from_row(server_row)
            known_tools = {tool.name for tool in server_record.discovered_tools}
            if current.tool_name not in known_tools:
                return _ClaimConflict(
                    f"Tool {current.tool_name!r} is no longer discovered on MCP server "
                    f"{server_row.server_id!r}"
                )

            effective_policy: McpToolPolicy = server_record.tool_policies.get(
                current.tool_name, "disabled"
            )
            block_reason: str | None = None
            if not server_record.enabled:
                block_reason = (
                    f"MCP server {server_row.server_id!r} is disabled; enable it before approving "
                    "this action"
                )
            elif effective_policy not in {"require_approval", "read_only"}:
                block_reason = (
                    f"Tool {current.tool_name!r} has policy={effective_policy!r}; disabled tools "
                    "cannot be executed"
                )

            if block_reason is not None:
                call_id = f"mc_{new_ulid(int(tx_now.timestamp() * 1000))}"
                bounded_err = self._scrub_error(block_reason, claim_secrets)
                McpToolCallRepository.insert(
                    conn,
                    McpToolCallRow(
                        call_id=call_id,
                        server_id=server_row.server_id,
                        tool_name=current.tool_name,
                        invocation_kind="approved_action",
                        args_json=executed_args_json,
                        status="blocked",
                        result_preview=None,
                        error_message=bounded_err,
                        duration_ms=0,
                        created_at=tx_now,
                    ),
                )
                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="action.blocked",
                    resource_type="pending_action",
                    resource_id=action_id,
                    detail={
                        "server_id": server_row.server_id,
                        "tool_name": current.tool_name,
                        "policy": effective_policy,
                        "enabled": server_record.enabled,
                        "tool_call_id": call_id,
                    },
                    created_at=tx_now,
                    secrets=claim_secrets,
                )
                return _ClaimBlocked(block_reason)

            tool = next(t for t in server_record.discovered_tools if t.name == current.tool_name)
            missing = missing_tool_params(tool.input_schema, effective_arguments)
            if missing:
                # The action stays pending, so the user can fill in the gap and approve again.
                return _ClaimIncomplete(f"missing_arguments: {', '.join(missing)}")

            claimed = PendingActionRepository.claim_for_execution(
                conn,
                action_id=action_id,
                executed_args_json=executed_args_json,
                decision_note=decision_note,
                now=tx_now,
            )
            if claimed is None:
                return _ClaimConflict(
                    f"Action {action_id!r} could not be claimed (already decided or expired)"
                )
            return _ClaimAcquired(action=claimed, server=server_row)

        outcome = await self._db.run(_claim_tx)
        if isinstance(outcome, _ClaimNotFound):
            raise ActionNotFoundError(outcome.reason)
        if isinstance(outcome, _ClaimConflict):
            raise ActionConflictError(outcome.reason)
        if isinstance(outcome, _ClaimBlocked):
            raise ActionForbiddenError(outcome.reason)
        if isinstance(outcome, _ClaimIncomplete):
            raise ActionValidationError(outcome.reason)

        claimed_action = outcome.action
        server_row = outcome.server

        # Execute external MCP tool outside SQLite while still holding per-server lock.
        try:
            output = await self._client.call_tool(
                server_row,
                tool_name=claimed_action.tool_name,
                arguments=effective_arguments,
            )
        except BaseException as exc:
            # r2: Shield emergency settle inside its own try/except so original
            # AssertionError/CancelledError is NEVER masked by a secondary DB error.
            emergency_now = self._now()
            emergency_secrets = self._active_secrets()
            exc_type_name = type(exc).__name__
            emergency_msg = self._scrub_error(
                f"Action execution interrupted ({exc_type_name}): {exc}",
                emergency_secrets,
            )

            def _emergency_settle_tx(conn: sqlite3.Connection) -> None:
                PendingActionRepository.settle_execution(
                    conn,
                    action_id=action_id,
                    status="failed",
                    tool_call_id=None,
                    result_preview=None,
                    error_message=emergency_msg,
                    executed_at=emergency_now,
                )
                AuditLogRepository.insert(
                    conn,
                    actor="system",
                    action="action.failed",
                    resource_type="pending_action",
                    resource_id=action_id,
                    detail={
                        "server_id": server_row.server_id,
                        "tool_name": claimed_action.tool_name,
                        "error_type": exc_type_name,
                    },
                    created_at=emergency_now,
                    secrets=emergency_secrets,
                )

            try:
                await asyncio.shield(self._db.run(_emergency_settle_tx))
            except Exception as settle_exc:
                logger.warning(
                    "Emergency settle failed for action %s (%s): %s",
                    action_id,
                    type(settle_exc).__name__,
                    redact_secrets(str(settle_exc), emergency_secrets),
                )
            raise

        settle_now = self._now()
        fresh_secrets = self._active_secrets()
        call_id = f"mc_{new_ulid(int(settle_now.timestamp() * 1000))}"
        final_status: Literal["executed", "failed"] = (
            "executed" if output.status == "ok" else "failed"
        )
        safe_preview = (
            redact_and_truncate_utf8(
                output.result_preview,
                max_bytes=MCP_TOOL_CALL_RESULT_MAX_BYTES,
                secrets=fresh_secrets,
            )
            if output.result_preview is not None
            else None
        )
        safe_error = (
            redact_and_truncate_utf8(
                output.error_message,
                max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                secrets=fresh_secrets,
            )
            if output.error_message is not None
            else None
        )

        def _settle_tx(conn: sqlite3.Connection) -> PendingActionRow:
            persisted_call_id: str | None = None
            if McpServerRepository.get(conn, server_row.server_id) is not None:
                McpToolCallRepository.insert(
                    conn,
                    McpToolCallRow(
                        call_id=call_id,
                        server_id=server_row.server_id,
                        tool_name=claimed_action.tool_name,
                        invocation_kind="approved_action",
                        args_json=executed_args_json,
                        status=output.status,
                        result_preview=safe_preview,
                        error_message=safe_error,
                        duration_ms=output.duration_ms,
                        created_at=settle_now,
                    ),
                )
                persisted_call_id = call_id

            settled = PendingActionRepository.settle_execution(
                conn,
                action_id=action_id,
                status=final_status,
                tool_call_id=persisted_call_id,
                result_preview=safe_preview,
                error_message=safe_error,
                executed_at=settle_now,
            )
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="action.executed" if final_status == "executed" else "action.failed",
                resource_type="pending_action",
                resource_id=action_id,
                detail={
                    "server_id": server_row.server_id,
                    "tool_name": claimed_action.tool_name,
                    "tool_call_id": persisted_call_id,
                    "call_status": output.status,
                    "duration_ms": output.duration_ms,
                },
                created_at=settle_now,
                secrets=fresh_secrets,
            )
            if settled is None:
                refetched = PendingActionRepository.get(conn, action_id)
                if refetched is None:
                    raise ActionNotFoundError(f"Action {action_id!r} disappeared during settlement")
                return refetched
            return settled

        return await self._db.run(_settle_tx)


__all__ = [
    "DEFAULT_PENDING_ACTION_TTL_DAYS",
    "ActionConflictError",
    "ActionForbiddenError",
    "ActionNotFoundError",
    "ActionQueueError",
    "ActionQueueService",
    "ActionValidationError",
]
