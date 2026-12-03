"""Users repository."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import ColumnElement, CursorResult, case, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.scope import Scope
from app.models import Organization, User
from app.models.enums import UserRole
from app.repositories.base import BaseRepository


@dataclass(frozen=True, slots=True)
class PasskeyFailure:
    failed_attempts: int  # count after this failure (0 when this failure set the lock)
    locked_until: datetime | None  # set only when this failure set the lock


def _not_locked_at(now: datetime) -> ColumnElement[bool]:
    """WHERE clause: the passkey lock is unset or has ended at ``now``."""
    return or_(User.passkey_locked_until.is_(None), User.passkey_locked_until <= now)


class UserRepository(BaseRepository[User]):
    model = User

    async def get_organization_name(self, scope: Scope) -> str | None:
        """Name of the caller's own organization, or None when no row exists."""
        self._require_scope(scope)
        result = await self._session.execute(
            select(Organization.name).where(Organization.id == scope.organization_id)
        )
        return result.scalar_one_or_none()

    async def set_admin_passkey_hash(self, scope: Scope, passkey_hash: str) -> bool:
        """Store the caller's own passkey hash if none is set. False when one already exists."""
        self._require_scope(scope)
        statement = (
            update(User)
            .where(
                self._org_filter(scope),
                User.id == scope.user_id,
                User.admin_passkey_hash.is_(None),
            )
            .values(admin_passkey_hash=passkey_hash)
            .execution_options(synchronize_session=False)
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        return result.rowcount == 1

    async def record_passkey_failure(
        self, scope: Scope, *, now: datetime, max_attempts: int, lock_until: datetime
    ) -> PasskeyFailure | None:
        """Count one wrong passkey for the caller. None when the account is locked at ``now``."""
        self._require_scope(scope)
        reached = User.passkey_failed_attempts + 1 >= max_attempts
        statement = (
            update(User)
            .where(self._org_filter(scope), User.id == scope.user_id, _not_locked_at(now))
            .values(
                passkey_failed_attempts=case((reached, 0), else_=User.passkey_failed_attempts + 1),
                passkey_locked_until=case((reached, lock_until), else_=None),
            )
            .returning(User.passkey_failed_attempts, User.passkey_locked_until)
            .execution_options(synchronize_session=False)
        )
        row = (await self._session.execute(statement)).one_or_none()
        if row is None:
            return None
        return PasskeyFailure(failed_attempts=int(row[0]), locked_until=row[1])

    async def reset_passkey_failures(self, scope: Scope, *, now: datetime) -> bool:
        """Clear the caller's counter and any ended lock. False when the account is locked."""
        self._require_scope(scope)
        statement = (
            update(User)
            .where(self._org_filter(scope), User.id == scope.user_id, _not_locked_at(now))
            .values(passkey_failed_attempts=0, passkey_locked_until=None)
            .execution_options(synchronize_session=False)
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        return result.rowcount == 1

    async def list_by_email_any_org(self, email: str) -> list[User]:
        """Pre-authentication lookup for login only: no token yet, so no Scope.

        ``email`` must already be lowercased. Oldest account first.
        """
        result = await self._session.execute(
            select(User).where(User.email == email).order_by(User.created_at, User.id)
        )
        return list(result.scalars())

    async def create_user(self, scope: Scope, *, email: str, password_hash: str) -> User | None:
        """Insert a role-`user` account with id scope.user_id in scope's org (signup; no role
        parameter by design). None if the email already exists in that org."""
        self._require_scope(scope)
        row = User(
            id=scope.user_id, email=email, password_hash=password_hash, role=UserRole.USER.value
        )
        try:
            async with self._session.begin_nested():  # SAVEPOINT keeps the session usable
                await self.add(scope, row)
        except IntegrityError as exc:
            if '"uq_users_organization_id_email"' in str(exc.orig):
                return None
            raise
        return row
