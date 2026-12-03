"""Base repository: every query is limited to the caller's organization (TRD section 3).

Repositories never commit or roll back; ``get_db`` owns the transaction. Only the organization
boundary is enforced here. Per-user filtering belongs to the concrete repositories, on top of
``_select(scope)``.
"""

import uuid
from typing import Any, Protocol, cast

from sqlalchemy import ColumnElement, CursorResult, Select, delete, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.errors import NotFoundError
from app.core.scope import Scope
from app.models.base import Base


class ScopeMismatchError(RuntimeError):
    """Programming error: a write named another organization, or ``add`` got an existing row."""


class _OrgOwned(Protocol):
    organization_id: uuid.UUID | None


class BaseRepository[ModelT: Base]:
    """Subclasses set ``model`` to a table that has an ``organization_id`` column.

    Every query a subclass writes must start from ``_select(scope)`` (or, for UPDATE and DELETE,
    filter on ``_org_filter(scope)``).
    """

    model: type[ModelT]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        model: type[Base] | None = getattr(cls, "model", None)
        if model is None:
            raise TypeError(f"{cls.__name__} must set the model class attribute")
        if "organization_id" not in model.__table__.c:
            raise TypeError(f"{cls.__name__}: {model.__name__} has no organization_id column")

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @staticmethod
    def _require_scope(scope: object) -> None:
        """Stops untyped callers, which mypy cannot see, before any SQL runs."""
        if not isinstance(scope, Scope):
            raise TypeError("repository methods take a Scope as their first argument")

    def _column(self, name: str) -> InstrumentedAttribute[Any]:
        return cast("InstrumentedAttribute[Any]", getattr(self.model, name))

    def _org_filter(self, scope: Scope) -> ColumnElement[bool]:
        """The single place the tenant filter is written."""
        # Checked here too, so subclass queries built on this or ``_select`` inherit the guard.
        self._require_scope(scope)
        return self._column("organization_id") == scope.organization_id

    def _select(self, scope: Scope) -> Select[ModelT]:
        return select(self.model).where(self._org_filter(scope))

    async def get(self, scope: Scope, row_id: uuid.UUID) -> ModelT | None:
        self._require_scope(scope)
        # Not session.get(): the identity map would skip the organization filter.
        statement = self._select(scope).where(self._column("id") == row_id)
        return (await self._session.execute(statement)).scalar_one_or_none()

    async def get_or_raise(self, scope: Scope, row_id: uuid.UUID) -> ModelT:
        """A missing row and another organization's row raise the same error."""
        self._require_scope(scope)
        row = await self.get(scope, row_id)
        if row is None:
            raise NotFoundError()
        return row

    async def list_all(self, scope: Scope) -> list[ModelT]:
        self._require_scope(scope)
        statement = self._select(scope).order_by(self._column("created_at"), self._column("id"))
        return list((await self._session.scalars(statement)).all())

    async def add(self, scope: Scope, obj: ModelT) -> ModelT:
        """Inserts a new row stamped with the caller's organization.

        Other foreign keys are not checked.
        """
        self._require_scope(scope)
        # A loaded row could belong to another organization and be re-pointed in memory;
        # flushing it would UPDATE that row into the caller's organization.
        state = sa_inspect(obj)
        if not (state.transient or state.pending):
            raise ScopeMismatchError("add() only inserts new rows")
        row = cast(_OrgOwned, obj)
        if row.organization_id is None:
            row.organization_id = scope.organization_id
        elif row.organization_id != scope.organization_id:
            raise ScopeMismatchError("row belongs to a different organization than the Scope")
        self._session.add(obj)
        await self._session.flush()
        return obj

    async def delete(self, scope: Scope, row_id: uuid.UUID) -> bool:
        """False when no row with this id exists in the caller's organization."""
        self._require_scope(scope)
        statement = delete(self.model).where(self._org_filter(scope), self._column("id") == row_id)
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        await self._session.flush()
        return result.rowcount > 0
