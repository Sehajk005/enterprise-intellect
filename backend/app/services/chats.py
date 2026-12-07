"""Chat service: list, create, read, rename and delete the caller's own chats.

Logs nothing: titles and message content are document-derived text.
"""

import uuid
from typing import Final

from app.core.errors import ChatNotFoundError
from app.core.scope import Scope
from app.models.enums import ChatMode
from app.models.message import Message
from app.repositories.chats import ChatRepository, ChatSummaryRow
from app.repositories.messages import MessageRepository
from app.schemas.chats import ChatDetailOut, ChatSummaryOut, MessageOut
from app.schemas.common import Citation

CHAT_LIST_LIMIT: Final = 100  # D11: sidebar cap per mode


def _to_summary(row: ChatSummaryRow) -> ChatSummaryOut:
    chat = row.chat
    return ChatSummaryOut.model_validate(
        {
            "id": chat.id,
            "mode": chat.mode,
            "title": chat.title,
            "document_id": chat.document_id,
            "document_status": row.document_status,
            "updated_at": chat.updated_at,
        }
    )


def _to_message(m: Message) -> MessageOut:
    # rewritten_query, top_score and request_id are internal and never copied.
    return MessageOut.model_validate(
        {
            "id": m.id,
            "role": m.role,
            "content": m.content,
            "status": m.status,
            "citations": [Citation.model_validate(c) for c in m.citations],
            "created_at": m.created_at,
        }
    )


class ChatService:
    def __init__(self, chats: ChatRepository, messages: MessageRepository) -> None:
        self._chats = chats
        self._messages = messages

    async def list_chats(self, scope: Scope, mode: ChatMode) -> list[ChatSummaryOut]:
        rows = await self._chats.list_summaries(scope, mode=mode, limit=CHAT_LIST_LIMIT)
        return [_to_summary(r) for r in rows]

    async def create_kb_chat(self, scope: Scope) -> ChatSummaryOut:
        chat = await self._chats.create_kb(scope)
        return _to_summary(ChatSummaryRow(chat, None))

    async def get_chat(self, scope: Scope, chat_id: uuid.UUID) -> ChatDetailOut:
        row = await self._chats.get_summary(scope, chat_id)
        if row is None:
            raise ChatNotFoundError()
        messages = await self._messages.list_for_chat(scope, chat_id)
        summary = _to_summary(row)
        return ChatDetailOut(**summary.model_dump(), messages=[_to_message(m) for m in messages])

    async def rename_chat(self, scope: Scope, chat_id: uuid.UUID, title: str) -> ChatSummaryOut:
        row = await self._chats.rename(scope, chat_id, title)
        if row is None:
            raise ChatNotFoundError()
        return _to_summary(row)

    async def delete_chat(self, scope: Scope, chat_id: uuid.UUID) -> None:
        if not await self._chats.delete(scope, chat_id):
            raise ChatNotFoundError()
