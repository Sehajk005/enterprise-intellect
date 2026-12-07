"""A recording stand-in for ``AuditLogRepository`` (spec 2.4.8)."""

import uuid
from dataclasses import dataclass
from typing import Any

from app.core.scope import Scope
from app.models.enums import AuditAction


@dataclass(frozen=True, slots=True)
class AuditCall:
    scope: Scope
    action: AuditAction
    detail: dict[str, Any] | None
    request_id: str | None
    target_document_id: uuid.UUID | None


class RecordingAuditLog:
    """Records ``record(...)`` calls; raises ``fail`` when told to."""

    def __init__(self, *, fail: BaseException | None = None) -> None:
        self.calls: list[AuditCall] = []
        self.fail = fail

    async def record(
        self,
        scope: Scope,
        action: AuditAction,
        *,
        detail: dict[str, Any] | None = None,
        request_id: str | None = None,
        target_document_id: uuid.UUID | None = None,
    ) -> None:
        if self.fail is not None:
            raise self.fail
        self.calls.append(AuditCall(scope, action, detail, request_id, target_document_id))
