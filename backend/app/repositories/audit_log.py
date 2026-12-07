"""Audit log writes (Backend Schema section 3). Append-only; entries are stamped from the Scope."""

import uuid
from typing import Any, Final

from app.core.scope import Scope
from app.models.audit_log import AuditLog
from app.models.enums import AuditAction
from app.repositories.base import BaseRepository

_REQUEST_ID_MAX: Final = 64  # audit_log.request_id is VARCHAR(64); the middleware allows 128


class AuditLogRepository(BaseRepository[AuditLog]):
    model = AuditLog

    async def record(
        self,
        scope: Scope,
        action: AuditAction,
        *,
        detail: dict[str, Any] | None = None,
        request_id: str | None = None,
        target_document_id: uuid.UUID | None = None,
    ) -> AuditLog:
        """Append one entry for the caller. Actor and organization come from ``scope`` only."""
        self._require_scope(scope)
        row = AuditLog(
            organization_id=scope.organization_id,
            actor_user_id=scope.user_id,
            action=AuditAction(action).value,
            target_document_id=target_document_id,
            detail=dict(detail or {}),
            request_id=request_id[:_REQUEST_ID_MAX] if request_id else None,
        )
        return await self.add(scope, row)
