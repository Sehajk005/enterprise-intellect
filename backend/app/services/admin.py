"""Admin console service: create invites (1.6.1)."""

from datetime import timedelta

from app.core.clock import Clock, utc_now
from app.core.config import Settings
from app.core.errors import ForbiddenError
from app.core.logging import get_request_id
from app.core.security import generate_invite_code, hash_invite_code
from app.models.enums import AuditAction, UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.invites import InviteRepository
from app.schemas.admin import InviteOut
from app.services.auth import CurrentUser


class AdminService:
    def __init__(
        self,
        invites: InviteRepository,
        audit: AuditLogRepository,
        settings: Settings,
        *,
        clock: Clock = utc_now,
    ) -> None:
        self._invites = invites
        self._audit = audit
        self._settings = settings
        self._clock = clock

    async def create_invite(self, current: CurrentUser, expires_in_days: int | None) -> InviteOut:
        """New single-use invite for the admin's organization; the code is returned only here."""
        if current.scope.role is not UserRole.ADMIN:
            raise ForbiddenError()
        days = expires_in_days if expires_in_days is not None else self._settings.invite_ttl_days
        expires_at = self._clock() + timedelta(days=days)
        code = generate_invite_code()
        invite = await self._invites.create(
            current.scope, code_hash=hash_invite_code(code), expires_at=expires_at
        )
        await self._audit.record(
            current.scope,
            AuditAction.INVITE_CREATE,
            detail={"invite_id": str(invite.id), "invite_expires_at": expires_at.isoformat()},
            request_id=get_request_id(),
        )
        return InviteOut(code=code, expires_at=expires_at)
