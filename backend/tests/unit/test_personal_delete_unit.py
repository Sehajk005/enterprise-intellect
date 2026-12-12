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
from app.models.document import Document
from app.models.enums import UserRole
from app.repositories.chats import ChatSummaryRow
from app.services.rag import RagService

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


class _StubDocuments:
    """``get_personal`` returns the configured document (spec 4.2.1 replaced the placeholder)."""

    def __init__(self, status: str | None = None) -> None:
        self.status = status

    async def get_personal(self, scope: Scope, doc_id: uuid.UUID) -> Document | None:
        return None if self.status is None else Document(id=doc_id, status=self.status)


def _service(chats: _StubChats, documents: _StubDocuments | None = None) -> RagService:
    return RagService(
        chats=cast(Any, chats),
        messages=cast(Any, _Forbidden()),
        users=cast(Any, _Forbidden()),
        usage_log=cast(Any, _Forbidden()),
        documents=cast(Any, documents or _StubDocuments()),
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
    chats = _StubChats(ChatSummaryRow(_chat(uuid.uuid4()), None))
    with pytest.raises(DocumentDeletedError):
        await _service(chats, _StubDocuments("deleting")).answer(
            SCOPE,
            chats.row.chat.id,  # type: ignore[union-attr]
            "Q",
        )


async def test_upload_chat_with_ready_document_passes_the_precheck() -> None:
    chats = _StubChats(ChatSummaryRow(_chat(uuid.uuid4()), "ready"))
    stream = await _service(chats, _StubDocuments("ready")).answer(
        SCOPE,
        chats.row.chat.id,  # type: ignore[union-attr]
        "Q",
    )
    assert hasattr(stream, "__aiter__")  # lazy: nothing ran


async def test_missing_or_foreign_chat_404_before_document_check() -> None:
    chats = _StubChats(None)
    with pytest.raises(ChatNotFoundError):
        await _service(chats).answer(SCOPE, uuid.uuid4(), "Q")
