"""Invite writes (Backend Schema section 3). Rows are stamped from the Scope."""

import uuid
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, select, update

from app.core.scope import Scope
from app.models.invite import Invite
from app.repositories.base import BaseRepository


class InviteRepository(BaseRepository[Invite]):
    model = Invite

    async def create(self, scope: Scope, *, code_hash: str, expires_at: datetime) -> Invite:
        """Insert an invite for the caller's organization; only the code's hash is stored."""
        self._require_scope(scope)
        row = Invite(code_hash=code_hash, expires_at=expires_at, created_by=scope.user_id)
        return await self.add(scope, row)

    async def get_by_hash_for_update(self, code_hash: str) -> Invite | None:
        """Pre-authentication signup lookup: the invite code is the credential, so no Scope yet
        (plan 1.6.2 Q3). Locks the row so a concurrent signup with the same code waits."""
        result = await self._session.execute(
            select(Invite).where(Invite.code_hash == code_hash).with_for_update()
        )
        return result.scalar_one_or_none()

    async def mark_used(self, scope: Scope, invite_id: uuid.UUID, *, at: datetime) -> bool:
        """Spend the invite for scope.user_id. False if not in scope's org or already used."""
        self._require_scope(scope)
        statement = (
            update(Invite)
            .where(self._org_filter(scope), Invite.id == invite_id, Invite.used_at.is_(None))
            .values(used_by=scope.user_id, used_at=at)
            .execution_options(synchronize_session=False)
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        return result.rowcount == 1
