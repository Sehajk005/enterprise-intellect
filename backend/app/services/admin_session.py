"""Admin session service: set the admin passkey (1.5.1), unlock with it (1.5.2), lock the
account after repeated wrong passkeys (1.5.3), and check an unlocked session (1.5.4).
"""

from datetime import datetime, timedelta
from typing import Final, NoReturn

import anyio
import anyio.to_thread
from pydantic import SecretStr

from app.core.clock import Clock, utc_now
from app.core.config import Settings
from app.core.errors import (
    AdminLockedError,
    AdminSessionRequiredError,
    ConflictError,
    ForbiddenError,
    PasskeyRejectedError,
)
from app.core.logging import get_request_id
from app.core.security import (
    create_admin_token,
    decode_admin_token,
    hash_password,
    verify_password,
)
from app.models.enums import AuditAction, UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.users import UserRepository
from app.schemas.auth import AdminTokenOut
from app.services.auth import CurrentUser

PASSKEY_ALREADY_SET_MESSAGE: Final = "An admin passkey is already set."
PASSKEY_NOT_SET_MESSAGE: Final = "No admin passkey is set yet."
WRONG_PASSKEY_TEMPLATE: Final = "Incorrect passkey ({left} attempts left)"
LOCKED_TEMPLATE: Final = "Admin Mode is locked for {minutes} minutes."
_REASON_WRONG: Final = "wrong_passkey"
_REASON_LOCKED: Final = "locked"

# argon2 verify uses about 64 MiB. Separate from AuthService._LOGIN_GATE, so login and unlock
# together can run up to 8 verifies. A waiting unlock already holds a DB connection.
_PASSKEY_GATE = anyio.CapacityLimiter(4)


class AdminSessionService:
    def __init__(
        self,
        users: UserRepository,
        audit: AuditLogRepository,
        settings: Settings,
        *,
        clock: Clock = utc_now,
    ) -> None:
        self._users = users
        self._audit = audit
        self._settings = settings
        self._clock = clock

    def resolve_admin_session(self, current: CurrentUser, admin_token: str | None) -> CurrentUser:
        """Return ``current`` if it holds an unlocked admin session (TRD 10), else raise 403."""
        scope = current.scope
        if scope.role is not UserRole.ADMIN or not admin_token:
            raise AdminSessionRequiredError()
        claims = decode_admin_token(self._settings, admin_token)
        if claims.user_id != scope.user_id or claims.organization_id != scope.organization_id:
            raise AdminSessionRequiredError()
        return current

    async def set_passkey(self, current: CurrentUser, passkey: SecretStr) -> None:
        if current.scope.role is not UserRole.ADMIN:
            raise ForbiddenError()
        if current.user.admin_passkey_hash is not None:
            raise ConflictError(PASSKEY_ALREADY_SET_MESSAGE)
        passkey_hash = await anyio.to_thread.run_sync(hash_password, passkey.get_secret_value())
        if not await self._users.set_admin_passkey_hash(current.scope, passkey_hash):
            raise ConflictError(PASSKEY_ALREADY_SET_MESSAGE)

    async def unlock(self, current: CurrentUser, passkey: SecretStr) -> AdminTokenOut:
        if current.scope.role is not UserRole.ADMIN:
            raise ForbiddenError()
        stored = current.user.admin_passkey_hash
        if stored is None:
            raise ConflictError(PASSKEY_NOT_SET_MESSAGE)
        now = self._clock()
        locked_until = current.user.passkey_locked_until
        if locked_until is not None and locked_until > now:
            await self._refuse_locked(current)
        ok = await anyio.to_thread.run_sync(
            verify_password, stored, passkey.get_secret_value(), limiter=_PASSKEY_GATE
        )
        if not ok:
            await self._reject_wrong_passkey(current, now)
        if not await self._users.reset_passkey_failures(current.scope, now=now):
            await self._refuse_locked(current)
        await self._audit.record(
            current.scope, AuditAction.ADMIN_UNLOCK, request_id=get_request_id()
        )
        token = create_admin_token(
            self._settings,
            user_id=current.scope.user_id,
            organization_id=current.scope.organization_id,
        )
        return AdminTokenOut(admin_token=token, expires_in=self._settings.admin_token_ttl_min * 60)

    async def _reject_wrong_passkey(self, current: CurrentUser, now: datetime) -> NoReturn:
        """Count the failure, audit it, then raise 423 (limit reached) or 401 (attempts left)."""
        s = self._settings
        failure = await self._users.record_passkey_failure(
            current.scope,
            now=now,
            max_attempts=s.passkey_max_attempts,
            lock_until=now + timedelta(minutes=s.passkey_lock_min),
        )
        if failure is None:  # a parallel request locked the account meanwhile
            await self._refuse_locked(current)
        await self._audit_failure(current, _REASON_WRONG)
        if failure.locked_until is not None:
            raise self._locked_error()
        left = s.passkey_max_attempts - failure.failed_attempts
        raise PasskeyRejectedError(
            WRONG_PASSKEY_TEMPLATE.format(left=left), details={"attempts_left": left}
        )

    async def _refuse_locked(self, current: CurrentUser) -> NoReturn:
        await self._audit_failure(current, _REASON_LOCKED)
        raise self._locked_error()

    async def _audit_failure(self, current: CurrentUser, reason: str) -> None:
        await self._audit.record(
            current.scope,
            AuditAction.ADMIN_UNLOCK_FAILED,
            detail={"reason": reason},
            request_id=get_request_id(),
        )

    def _locked_error(self) -> AdminLockedError:
        return AdminLockedError(LOCKED_TEMPLATE.format(minutes=self._settings.passkey_lock_min))
