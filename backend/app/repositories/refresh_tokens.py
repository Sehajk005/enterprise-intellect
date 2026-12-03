"""Refresh-token repository. The table has no organization_id, so it is not a BaseRepository."""

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.scope import Scope
from app.models import RefreshToken, User


class RefreshTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _require_scope(scope: object) -> None:
        if not isinstance(scope, Scope):
            raise TypeError("repository methods take a Scope as their first argument")

    async def add(self, scope: Scope, *, token_hash: str, expires_at: datetime) -> RefreshToken:
        """Store a new token for ``scope.user_id``. Does not commit; ``get_db`` does."""
        self._require_scope(scope)
        row = RefreshToken(user_id=scope.user_id, token_hash=token_hash, expires_at=expires_at)
        self._session.add(row)
        await self._session.flush()
        return row

    async def get_by_hash_with_user(self, token_hash: str) -> tuple[RefreshToken, User] | None:
        """Pre-authentication refresh lookup (plan 1.4.4 Q2): the cookie is the credential.

        Locks the token row so a concurrent refresh with the same cookie waits for this one.
        """
        stmt = (
            select(RefreshToken, User)
            .join(User, User.id == RefreshToken.user_id)
            .where(RefreshToken.token_hash == token_hash)
            .with_for_update(of=RefreshToken)
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        return row[0], row[1]

    async def get_id_by_hash(self, scope: Scope, token_hash: str) -> uuid.UUID | None:
        """Id of the caller's own token with this hash, or None (never another user's)."""
        self._require_scope(scope)
        result = await self._session.execute(
            select(RefreshToken.id).where(
                RefreshToken.token_hash == token_hash, RefreshToken.user_id == scope.user_id
            )
        )
        return result.scalar_one_or_none()

    async def mark_rotated(
        self, scope: Scope, token_id: uuid.UUID, *, replaced_by: uuid.UUID, at: datetime
    ) -> None:
        self._require_scope(scope)
        await self._session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.id == token_id,
                RefreshToken.user_id == scope.user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=at, replaced_by=replaced_by)
            .execution_options(synchronize_session=False)
        )

    async def revoke_chain(self, scope: Scope, token_id: uuid.UUID, *, at: datetime) -> int:
        """Revoke every live token reachable forward along ``replaced_by`` from ``token_id``.

        Locks each row before reading its successor, so a rotation of a chain member that is in
        flight in another transaction is waited for and the token it issued is revoked too.
        """
        self._require_scope(scope)
        revoked = 0
        seen: set[uuid.UUID] = set()
        current: uuid.UUID | None = token_id
        while current is not None and current not in seen:  # `seen` ends a malformed cycle
            seen.add(current)
            row = (
                await self._session.execute(
                    select(RefreshToken.revoked_at, RefreshToken.replaced_by)
                    .where(RefreshToken.id == current, RefreshToken.user_id == scope.user_id)
                    .with_for_update()
                )
            ).one_or_none()
            if row is None:
                break
            if row.revoked_at is None:
                await self._session.execute(
                    update(RefreshToken)
                    .where(RefreshToken.id == current, RefreshToken.user_id == scope.user_id)
                    .values(revoked_at=at)
                    .execution_options(synchronize_session=False)
                )
                revoked += 1
            current = row.replaced_by
        return revoked
