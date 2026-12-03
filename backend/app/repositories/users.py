"""Users repository."""

from sqlalchemy import select

from app.core.scope import Scope
from app.models import Organization, User
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    model = User

    async def get_organization_name(self, scope: Scope) -> str | None:
        """Name of the caller's own organization, or None when no row exists."""
        self._require_scope(scope)
        result = await self._session.execute(
            select(Organization.name).where(Organization.id == scope.organization_id)
        )
        return result.scalar_one_or_none()

    async def list_by_email_any_org(self, email: str) -> list[User]:
        """Pre-authentication lookup for login only: no token yet, so no Scope.

        ``email`` must already be lowercased. Oldest account first.
        """
        result = await self._session.execute(
            select(User).where(User.email == email).order_by(User.created_at, User.id)
        )
        return list(result.scalars())
