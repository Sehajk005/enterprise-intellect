"""Usage log writes (Backend Schema section 3). Rows are stamped from the Scope only."""

from typing import Final

from app.core.logging import get_request_id
from app.core.scope import Scope
from app.core.usage import CallbackUsageRecorder, UsageEvent, UsageRecorder
from app.models.usage_log import UsageLog
from app.repositories.base import BaseRepository

_REQUEST_ID_MAX: Final = 64  # usage_log.request_id is VARCHAR(64)


class UsageLogRepository(BaseRepository[UsageLog]):
    model = UsageLog

    async def record(
        self, scope: Scope, event: UsageEvent, *, request_id: str | None = None
    ) -> UsageLog:
        """Append one row. Organization and user come from ``scope`` only; never commits."""
        self._require_scope(scope)
        rid = request_id or get_request_id()
        row = UsageLog(
            organization_id=scope.organization_id,
            user_id=scope.user_id,
            request_id=rid[:_REQUEST_ID_MAX] if rid else None,
            kind=event.kind.value,
            model=event.model,
            input_tokens=event.input_tokens,
            output_tokens=event.output_tokens,
            latency_ms=event.latency_ms,
        )
        return await self.add(scope, row)

    def recorder(self, scope: Scope, *, request_id: str | None = None) -> UsageRecorder:
        """A ``UsageRecorder`` bound to this repository and the caller's scope."""
        self._require_scope(scope)
        return CallbackUsageRecorder(lambda event: self.record(scope, event, request_id=request_id))
