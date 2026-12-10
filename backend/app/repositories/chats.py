"""Chat repository: every query is limited to the caller's organization AND owner (ISO-03).

Never commits; ``get_db`` owns the transaction.
"""

import uuid
from collections.abc import Collection
from typing import Any, NamedTuple, cast

from sqlalchemy import ColumnElement, CursorResult, Select, and_, delete, select, update

from app.core.scope import Scope
from app.models.chat import Chat
from app.models.document import Document
from app.models.enums import ChatMode, DocScope
from app.repositories.base import BaseRepository, ScopeMismatchError

NEW_CHAT_TITLE = "New chat"


class ChatSummaryRow(NamedTuple):
    chat: Chat
    document_status: str | None


class ChatRepository(BaseRepository[Chat]):
    model = Chat

    def _owned(self, scope: Scope) -> ColumnElement[bool]:
        """Organization filter AND owner filter; the single place both are written."""
        return and_(self._org_filter(scope), Chat.user_id == scope.user_id)

    @staticmethod
    def _own_personal_documents(scope: Scope) -> tuple[ColumnElement[bool], ...]:
        """Filters limiting a document query to the caller's own personal documents."""
        return (
            Document.organization_id == scope.organization_id,
            Document.scope == DocScope.PERSONAL.value,
            Document.owner_user_id == scope.user_id,
        )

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

    async def create_upload(self, scope: Scope, *, document_id: uuid.UUID) -> Chat:
        """The chat of one personal upload; the document must be the caller's own personal one."""
        self._require_scope(scope)
        owned = await self._session.scalar(
            select(Document.id).where(
                *self._own_personal_documents(scope), Document.id == document_id
            )
        )
        if owned is None:
            raise ScopeMismatchError("document is not the caller's personal document")
        chat = Chat(
            organization_id=scope.organization_id,
            user_id=scope.user_id,
            mode=ChatMode.UPLOAD.value,
            title=NEW_CHAT_TITLE,
            document_id=document_id,
        )
        return await self.add(scope, chat)

    async def find_upload_chat_for_group(
        self, scope: Scope, *, version_group_id: uuid.UUID
    ) -> Chat | None:
        """The caller's upload chat of a personal version group, whichever version it points to."""
        self._require_scope(scope)
        statement = (
            select(Chat)
            .join(
                Document,
                and_(
                    Document.id == Chat.document_id,
                    Document.organization_id == Chat.organization_id,
                ),
            )
            .where(
                self._owned(scope),
                Chat.mode == ChatMode.UPLOAD.value,
                Document.scope == DocScope.PERSONAL.value,
                Document.owner_user_id == scope.user_id,
                Document.version_group_id == version_group_id,
            )
            .order_by(Chat.created_at, Chat.id)
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def repoint_upload_chats(
        self,
        scope: Scope,
        *,
        from_document_ids: Collection[uuid.UUID],
        to_document_id: uuid.UUID,
    ) -> int:
        """Move the caller's upload chats from superseded versions to the new one.

        Title, messages and ``updated_at`` are untouched. Never commits.
        """
        self._require_scope(scope)
        if not from_document_ids:
            return 0
        target_group = await self._session.scalar(
            select(Document.version_group_id).where(
                *self._own_personal_documents(scope), Document.id == to_document_id
            )
        )
        if target_group is None:
            raise ScopeMismatchError("document is not the caller's personal document")
        sources = select(Document.id).where(
            *self._own_personal_documents(scope),
            Document.id.in_(list(from_document_ids)),
            Document.version_group_id == target_group,
        )
        statement = (
            update(Chat)
            .where(
                self._owned(scope),
                Chat.mode == ChatMode.UPLOAD.value,
                Chat.document_id.in_(sources),
            )
            .values(document_id=to_document_id, updated_at=Chat.updated_at)
            .returning(Chat.id)
            .execution_options(synchronize_session=False)
        )
        moved = (await self._session.execute(statement)).scalars().all()
        await self._session.flush()
        return len(moved)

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
