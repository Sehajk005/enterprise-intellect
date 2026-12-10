"""DocumentDeletedError and the RagService pre-check (spec 4.1.3, U1-U5)."""

import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from app.core.errors import (
    DOCUMENT_DELETED_MESSAGE,
    ChatNotFoundError,
    ConflictError,
    DocumentDeletedError,
)
from app.core.scope import Scope
from app.models.chat import Chat
from app.models.enums import UserRole
from app.repositories.chats import ChatSummaryRow
from app.services.rag import UPLOAD_CHAT_UNAVAILABLE_MESSAGE, RagService

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SCOPE = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)


def _chat(document_id: uuid.UUID | None) -> Chat:
    return Chat(
        id=uuid.uuid4(),
        organization_id=SCOPE.organization_id,
        user_id=SCOPE.user_id,
        mode="upload",
        title="T",
        document_id=document_id,
        updated_at=NOW,
    )


class _StubChats:
    def __init__(self, row: ChatSummaryRow | None) -> None:
        self.row = row
        self.calls: list[str] = []

    async def get_summary(self, scope: Scope, chat_id: uuid.UUID) -> ChatSummaryRow | None:
        self.calls.append("get_summary")
        return self.row

    async def get(self, scope: Scope, chat_id: uuid.UUID) -> Chat | None:
        self.calls.append("get")
        return None if self.row is None else self.row.chat


class _Forbidden:
    """Every attribute is a method that fails the test when called."""

    def __getattr__(self, name: str) -> Any:
        async def boom(*args: Any, **kw: Any) -> Any:
            raise AssertionError(f"unexpected call: {name}")

        return boom


def _service(chats: _StubChats) -> RagService:
    return RagService(
        chats=cast(Any, chats),
        messages=cast(Any, _Forbidden()),
        users=cast(Any, _Forbidden()),
        usage_log=cast(Any, _Forbidden()),
        history=cast(Any, _Forbidden()),
        rewriter=cast(Any, _Forbidden()),
        retriever=cast(Any, _Forbidden()),
        gate=cast(Any, _Forbidden()),
        max_history=6,
    )


def test_d3_document_deleted_error_shape() -> None:
    err = DocumentDeletedError()
    assert isinstance(err, ConflictError)
    assert err.status_code == 409
    assert err.code == "document_deleted"
    assert err.message == DOCUMENT_DELETED_MESSAGE


async def test_ac_4_1_03_upload_chat_without_document_refuses_message() -> None:
    chats = _StubChats(ChatSummaryRow(_chat(None), None))
    with pytest.raises(DocumentDeletedError):
        await _service(chats).answer(SCOPE, chats.row.chat.id, "Q")  # type: ignore[union-attr]


async def test_upload_chat_with_deleting_document_refuses_message() -> None:
    chats = _StubChats(ChatSummaryRow(_chat(uuid.uuid4()), "deleting"))
    with pytest.raises(DocumentDeletedError):
        await _service(chats).answer(SCOPE, chats.row.chat.id, "Q")  # type: ignore[union-attr]


async def test_upload_chat_with_live_document_keeps_placeholder_409() -> None:
    chats = _StubChats(ChatSummaryRow(_chat(uuid.uuid4()), "ready"))
    with pytest.raises(ConflictError) as info:
        await _service(chats).answer(SCOPE, chats.row.chat.id, "Q")  # type: ignore[union-attr]
    assert not isinstance(info.value, DocumentDeletedError)
    assert info.value.code == "conflict"
    assert info.value.message == UPLOAD_CHAT_UNAVAILABLE_MESSAGE


async def test_missing_or_foreign_chat_404_before_document_check() -> None:
    chats = _StubChats(None)
    with pytest.raises(ChatNotFoundError):
        await _service(chats).answer(SCOPE, uuid.uuid4(), "Q")
