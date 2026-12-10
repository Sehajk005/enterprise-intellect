"""Chat repository: every query is limited to the caller's organization AND owner (ISO-03).

Never commits; ``get_db`` owns the transaction.
"""

import uuid
from typing import Any, NamedTuple, cast

from sqlalchemy import ColumnElement, CursorResult, Select, and_, delete, select, update

from app.core.scope import Scope
from app.models.chat import Chat
from app.models.document import Document
from app.models.enums import ChatMode
from app.repositories.base import BaseRepository

NEW_CHAT_TITLE = "New chat"


class ChatSummaryRow(NamedTuple):
    chat: Chat
    document_status: str | None


class ChatRepository(BaseRepository[Chat]):
    model = Chat

    def _owned(self, scope: Scope) -> ColumnElement[bool]:
        """Organization filter AND owner filter; the single place both are written."""
        return and_(self._org_filter(scope), Chat.user_id == scope.user_id)

    def _select(self, scope: Scope) -> Select[Chat]:
        # Overridden so the inherited get / get_or_raise / list_all are owner-scoped too.
        return cast("Select[Chat]", select(Chat).where(self._owned(scope)))

    async def delete(self, scope: Scope, row_id: uuid.UUID) -> bool:
        """False when the caller owns no chat with this id. Messages go by the FK cascade."""
        self._require_scope(scope)
        statement = delete(Chat).where(self._owned(scope), Chat.id == row_id)
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        await self._session.flush()
        return result.rowcount > 0

    async def create_kb(self, scope: Scope) -> Chat:
        chat = Chat(
            organization_id=scope.organization_id,
            user_id=scope.user_id,
            mode=ChatMode.KB.value,
            title=NEW_CHAT_TITLE,
            document_id=None,
        )
        return await self.add(scope, chat)

    def _summary_statement(self, scope: Scope) -> Select[Any]:
        statement = (
            select(Chat, Document.status)
            .outerjoin(
                Document,
                and_(
                    Document.id == Chat.document_id,
                    Document.organization_id == Chat.organization_id,
                ),
            )
            .where(self._owned(scope))
        )
        return cast("Select[Any]", statement)

    def list_statement(self, scope: Scope, *, mode: ChatMode, limit: int) -> Select[Any]:
        return (
            self._summary_statement(scope)
            .where(Chat.mode == mode.value)
            .order_by(Chat.updated_at.desc(), Chat.id.desc())
            .limit(limit)
        )

    async def list_summaries(
        self, scope: Scope, *, mode: ChatMode, limit: int
    ) -> list[ChatSummaryRow]:
        rows = (
            await self._session.execute(self.list_statement(scope, mode=mode, limit=limit))
        ).all()
        return [ChatSummaryRow(chat, status) for chat, status in rows]

    async def get_summary(self, scope: Scope, chat_id: uuid.UUID) -> ChatSummaryRow | None:
        statement = (
            self._summary_statement(scope)
            .where(Chat.id == chat_id)
            .execution_options(populate_existing=True)
        )
        row = (await self._session.execute(statement)).one_or_none()
        return None if row is None else ChatSummaryRow(row[0], row[1])

    async def rename(self, scope: Scope, chat_id: uuid.UUID, title: str) -> ChatSummaryRow | None:
        """Title only. ``updated_at`` is set to itself so renaming keeps the sidebar position."""
        statement = (
            update(Chat)
            .where(self._owned(scope), Chat.id == chat_id)
            .values(title=title, updated_at=Chat.updated_at)
            .returning(Chat.id)
            .execution_options(synchronize_session=False)
        )
        if (await self._session.execute(statement)).scalar_one_or_none() is None:
            return None
        return await self.get_summary(scope, chat_id)
