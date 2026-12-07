"""ChatNotFoundError and ChatService with fake repositories (spec 3.1.1, plan tests 6-11)."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.core.errors import ChatNotFoundError, NotFoundError
from app.core.scope import Scope
from app.models.chat import Chat
from app.models.enums import ChatMode, UserRole
from app.models.message import Message
from app.repositories.chats import ChatSummaryRow
from app.services.chats import CHAT_LIST_LIMIT, ChatService

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SCOPE = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)


def _chat(title: str = "T", mode: str = "kb") -> Chat:
    return Chat(
        id=uuid.uuid4(),
        organization_id=SCOPE.organization_id,
        user_id=SCOPE.user_id,
        mode=mode,
        title=title,
        document_id=None,
        updated_at=NOW,
    )


class FakeChats:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.rows: list[ChatSummaryRow] = []
        self.summary: ChatSummaryRow | None = None
        self.renamed: ChatSummaryRow | None = None
        self.deleted = False
        self.created: Chat = _chat("New chat")

    async def list_summaries(self, scope: Scope, *, mode: ChatMode, limit: int) -> Any:
        self.calls.append(("list", (scope, mode, limit)))
        return self.rows

    async def create_kb(self, scope: Scope) -> Chat:
        self.calls.append(("create", scope))
        return self.created

    async def get_summary(self, scope: Scope, chat_id: uuid.UUID) -> ChatSummaryRow | None:
        return self.summary

    async def rename(self, scope: Scope, chat_id: uuid.UUID, title: str) -> ChatSummaryRow | None:
        return self.renamed

    async def delete(self, scope: Scope, chat_id: uuid.UUID) -> bool:
        return self.deleted

    async def get_or_raise(self, *a: Any, **k: Any) -> Any:  # must never be used
        raise AssertionError("get_or_raise must not be called")


class FakeMessages:
    def __init__(self, messages: list[Message] | None = None) -> None:
        self.messages = messages or []
        self.called = False

    async def list_for_chat(self, scope: Scope, chat_id: uuid.UUID) -> list[Message]:
        self.called = True
        return self.messages


def _service(chats: FakeChats, messages: FakeMessages | None = None) -> ChatService:
    return ChatService(chats, messages or FakeMessages())  # type: ignore[arg-type]


def test_chat_not_found_error_shape() -> None:
    err = ChatNotFoundError()
    assert isinstance(err, NotFoundError)
    assert err.status_code == 404
    assert err.code == "not_found"
    assert err.message == "This chat doesn't exist or you don't have access."


async def test_list_chats_uses_mode_and_cap_100() -> None:
    chats = FakeChats()
    chats.rows = [ChatSummaryRow(_chat("a"), None), ChatSummaryRow(_chat("b"), "ready")]
    out = await _service(chats).list_chats(SCOPE, ChatMode.KB)
    assert CHAT_LIST_LIMIT == 100
    assert chats.calls == [("list", (SCOPE, ChatMode.KB, 100))]
    assert [c.title for c in out] == ["a", "b"]
    assert out[1].document_status == "ready"


async def test_create_kb_chat_uses_scope() -> None:
    chats = FakeChats()
    out = await _service(chats).create_kb_chat(SCOPE)
    assert chats.calls == [("create", SCOPE)]
    assert (out.title, out.mode, out.document_id) == ("New chat", "kb", None)


async def test_get_chat_missing_raises_and_skips_messages() -> None:
    chats, messages = FakeChats(), FakeMessages()
    with pytest.raises(ChatNotFoundError):
        await _service(chats, messages).get_chat(SCOPE, uuid.uuid4())
    assert messages.called is False


async def test_get_chat_maps_messages_and_citations() -> None:
    chat = _chat()
    doc_id = uuid.uuid4()
    cit = {
        "document_id": str(doc_id),
        "filename": "HR_Leave_Policy_v2.pdf",
        "page": None,
        "section": "Section 2",
        "chunk_index": 3,
        "score": 0.7734,
    }
    m1 = Message(
        id=uuid.uuid4(), chat_id=chat.id, organization_id=SCOPE.organization_id, role="user",
        content="q", status="complete", citations=[], created_at=NOW,
    )  # fmt: skip
    m2 = Message(
        id=uuid.uuid4(), chat_id=chat.id, organization_id=SCOPE.organization_id,
        role="assistant", content="a", status="complete", citations=[cit], created_at=NOW,
        rewritten_query="RQ", top_score=0.5, request_id="REQ",
    )  # fmt: skip
    chats = FakeChats()
    chats.summary = ChatSummaryRow(chat, None)
    out = await _service(chats, FakeMessages([m1, m2])).get_chat(SCOPE, chat.id)
    assert [m.id for m in out.messages] == [m1.id, m2.id]
    c = out.messages[1].citations[0]
    assert (c.document_id, c.filename, c.page, c.section, c.chunk_index, c.score) == (
        doc_id,
        "HR_Leave_Policy_v2.pdf",
        None,
        "Section 2",
        3,
        0.7734,
    )
    dumped = out.messages[1].model_dump()
    assert not {"rewritten_query", "top_score", "request_id"} & set(dumped)


async def test_rename_and_delete_missing_raise() -> None:
    svc = _service(FakeChats())
    with pytest.raises(ChatNotFoundError):
        await svc.rename_chat(SCOPE, uuid.uuid4(), "x")
    with pytest.raises(ChatNotFoundError):
        await svc.delete_chat(SCOPE, uuid.uuid4())
