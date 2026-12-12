"""Spec 4.2.1 plan tests U1-U11 (eval EV-02, EV-06, EV-10, EV-11, EV-14..EV-18): document chats.

Stub repositories, no network and no database.
"""

import logging
import uuid
from collections.abc import Collection
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from app.core.errors import (
    CHAT_NOT_FOUND_MESSAGE,
    DOCUMENT_NOT_READY_MESSAGE,
    ChatNotFoundError,
    ConflictError,
    DocumentDeletedError,
    DocumentNotReadyError,
)
from app.core.scope import Scope
from app.core.usage import UsageEvent
from app.models.chat import Chat
from app.models.document import Document
from app.models.enums import DocScope, MessageStatus, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.repositories.chats import ChatSummaryRow
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import VectorMatch, VectorRepository
from app.schemas.chats import MessageIn
from app.services.rag import RagService
from app.services.retrieval import Retriever
from app.services.similarity_gate import KB_EMPTY_REPLY, SimilarityGate
from tests.fakes import FakeLLMProvider

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SCOPE = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)


class ListRecorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


class _Forbidden:
    """Every attribute is a method that fails the test when called."""

    def __getattr__(self, name: str) -> Any:
        async def boom(*args: Any, **kw: Any) -> Any:
            raise AssertionError(f"unexpected call: {name}")

        return boom


def _chat(document_id: uuid.UUID | None, mode: str = "upload") -> Chat:
    return Chat(
        id=uuid.uuid4(),
        organization_id=SCOPE.organization_id,
        user_id=SCOPE.user_id,
        mode=mode,
        title="T",
        document_id=document_id,
        updated_at=NOW,
    )


class _StubChats:
    def __init__(self, row: ChatSummaryRow) -> None:
        self.row = row

    async def get_summary(self, scope: Scope, chat_id: uuid.UUID) -> ChatSummaryRow | None:
        return self.row


class _StubDocuments:
    def __init__(self, document: Document | None) -> None:
        self.document = document
        self.calls: list[tuple[Scope, uuid.UUID]] = []

    async def get_personal(self, scope: Scope, doc_id: uuid.UUID) -> Document | None:
        self.calls.append((scope, doc_id))
        return self.document


def _service(chat: Chat, documents: Any) -> RagService:
    return RagService(
        chats=cast(Any, _StubChats(ChatSummaryRow(chat, None))),
        messages=cast(Any, _Forbidden()),
        users=cast(Any, _Forbidden()),
        usage_log=cast(Any, _Forbidden()),
        documents=cast(Any, documents),
        history=cast(Any, _Forbidden()),
        rewriter=cast(Any, _Forbidden()),
        retriever=cast(Any, _Forbidden()),
        gate=cast(Any, _Forbidden()),
        max_history=6,
    )


def _document(doc_id: uuid.UUID, status: str) -> Document:
    return Document(id=doc_id, status=status)


# U1
def test_ac_4_2_01_document_not_ready_error_shape() -> None:
    err = DocumentNotReadyError()
    assert isinstance(err, ConflictError)
    assert err.status_code == 409
    assert err.code == "document_not_ready"
    assert err.message == DOCUMENT_NOT_READY_MESSAGE


# U2
async def test_ac_4_2_01_foreign_document_is_chat_404_before_any_call() -> None:
    x = uuid.uuid4()
    chat = _chat(x)
    documents = _StubDocuments(None)
    with pytest.raises(ChatNotFoundError) as info:
        await _service(chat, documents).answer(SCOPE, chat.id, "Q")
    assert info.value.code == "not_found"
    assert (
        info.value.message
        == CHAT_NOT_FOUND_MESSAGE
        == ("This chat doesn't exist or you don't have access.")
    )
    assert documents.calls == [(SCOPE, x)]


# U3
@pytest.mark.parametrize("status", ["pending", "processing", "failed", "superseded"])
async def test_ac_4_2_01_not_ready_document_raises_document_not_ready(status: str) -> None:
    x = uuid.uuid4()
    chat = _chat(x)
    with pytest.raises(DocumentNotReadyError) as info:
        await _service(chat, _StubDocuments(_document(x, status))).answer(SCOPE, chat.id, "Q")
    assert info.value.code == "document_not_ready"
    assert info.value.message == DOCUMENT_NOT_READY_MESSAGE


# U4
async def test_error_row_3_own_deleting_document_is_document_deleted() -> None:
    x = uuid.uuid4()
    chat = _chat(x)
    with pytest.raises(DocumentDeletedError):
        await _service(chat, _StubDocuments(_document(x, "deleting"))).answer(SCOPE, chat.id, "Q")

    gone = _chat(None)
    documents = _StubDocuments(None)
    with pytest.raises(DocumentDeletedError):
        await _service(gone, documents).answer(SCOPE, gone.id, "Q")
    assert documents.calls == []


# U5
async def test_fr_4_2_01_ready_document_passes_precheck_lazily() -> None:
    x = uuid.uuid4()
    chat = _chat(x)
    documents = _StubDocuments(_document(x, "ready"))
    stream = await _service(chat, documents).answer(SCOPE, chat.id, "Q")
    assert hasattr(stream, "__aiter__")  # nothing runs until it is iterated
    assert documents.calls == [(SCOPE, x)]


# U6
async def test_kb_chat_never_loads_a_document() -> None:
    chat = _chat(None, mode="kb")
    stream = await _service(chat, _Forbidden()).answer(SCOPE, chat.id, "Q")
    assert hasattr(stream, "__aiter__")


# -- retriever --------------------------------------------------------------------------------
def _match(doc: uuid.UUID, idx: int, score: float, text: str = "t") -> VectorMatch:
    return VectorMatch(
        doc_id=doc,
        chunk_index=idx,
        score=score,
        doc_version=1,
        filename="SECRET-NAME.pdf",
        page=1,
        section=None,
        chunker_version="sa-1",
        embedding_model="m",
        text=text,
    )


class _StubVectors:
    def __init__(self, matches: list[VectorMatch]) -> None:
        self.matches = matches
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def query(self, *args: Any, **kwargs: Any) -> list[VectorMatch]:
        self.calls.append((args, kwargs))
        return list(self.matches)


class _StubReady:
    def __init__(self, ready: set[uuid.UUID]) -> None:
        self.ready = ready
        self.calls: list[tuple[Scope, set[uuid.UUID], DocScope]] = []

    async def ready_ids(
        self, scope: Scope, doc_ids: Collection[uuid.UUID], *, doc_scope: DocScope
    ) -> set[uuid.UUID]:
        self.calls.append((scope, set(doc_ids), doc_scope))
        return set(self.ready)


def _retriever(vectors: _StubVectors, documents: _StubReady) -> Retriever:
    return Retriever(
        FakeEmbeddingProvider(dimension=8),
        cast(VectorRepository, vectors),
        cast(DocumentRepository, documents),
        top_k=5,
    )


# U7 (EV-10)
async def test_fr_4_2_02_retriever_document_branch(caplog: pytest.LogCaptureFixture) -> None:
    d, e, f = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    matches = [
        _match(d, 0, 0.6, "C-MARKER"),
        _match(e, 0, 0.7, "C-MARKER"),
        _match(f, 0, 0.95, "C-MARKER"),
        _match(d, 1, 0.8, "C-MARKER"),
    ]
    vectors, documents = _StubVectors(matches), _StubReady({d, e})
    scope = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
    with caplog.at_level(logging.DEBUG):
        got = await _retriever(vectors, documents).retrieve(
            scope, "Q-MARKER question", usage=ListRecorder(), doc_id=d
        )

    assert len(vectors.calls) == 1
    args, kwargs = vectors.calls[0]
    assert args[0] is scope and args[2] == 5
    assert kwargs == {"doc_id": d}
    assert [c[2] for c in documents.calls] == [DocScope.PERSONAL]
    assert [(m.doc_id, m.score) for m in got] == [(d, 0.8), (d, 0.6)]

    infos = [
        r
        for r in caplog.records
        if r.name == "app.services.retrieval" and r.levelno == logging.INFO
    ]
    assert [r.getMessage() for r in infos] == ["document retrieval"]
    record = infos[0]
    keys = {"top_k", "returned", "dropped_not_ready", "kept", "top_score"}
    assert (record.top_k, record.returned, record.kept) == (5, 4, 2)  # type: ignore[attr-defined]
    assert record.dropped_not_ready == 2  # type: ignore[attr-defined]
    assert record.top_score == 0.8  # type: ignore[attr-defined]
    for r in caplog.records:
        blob = r.getMessage() + repr(r.__dict__)
        assert not any(
            marker in blob for marker in ("Q-MARKER", "C-MARKER", "SECRET-NAME", str(d), str(e))
        )
    extras = {k for k in record.__dict__ if k in keys}
    assert extras == keys


# U8 (EV-11)
async def test_retriever_kb_branch_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    d = uuid.uuid4()
    vectors, documents = _StubVectors([_match(d, 0, 0.9)]), _StubReady({d})
    scope = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
    with caplog.at_level(logging.INFO):
        await _retriever(vectors, documents).retrieve(scope, "q", usage=ListRecorder())
    args, kwargs = vectors.calls[0]
    assert len(args) == 3 and args[0] is scope and args[2] == 5
    assert kwargs == {}
    assert [c[2] for c in documents.calls] == [DocScope.KB]
    messages = [r.getMessage() for r in caplog.records if r.name == "app.services.retrieval"]
    assert messages == ["kb retrieval"]


# -- gate -------------------------------------------------------------------------------------
class _NoKbCheck:
    async def has_ready(self, scope: Scope, *, doc_scope: DocScope) -> bool:
        raise AssertionError("a document chat must not ask about the knowledge base")


def _gate(threshold: float = 0.7) -> SimilarityGate:
    return SimilarityGate(
        FakeLLMProvider(), cast(DocumentRepository, _NoKbCheck()), threshold=threshold
    )


# U9 (EV-14)
async def test_gate_document_chat_no_matches_never_checks_kb() -> None:
    decision = await _gate().check(SCOPE, [], doc_id=uuid.uuid4())
    assert decision.outcome == "no_matches"
    assert decision.reply is not None and decision.reply != KB_EMPTY_REPLY
    assert decision.status is MessageStatus.NOT_FOUND
    assert decision.matches == ()


# U10 (EV-15)
@pytest.mark.parametrize(("score", "outcome"), [(0.69, "below_threshold"), (0.7, "open")])
async def test_d11_gate_same_threshold_for_document_chats(score: float, outcome: str) -> None:
    d = uuid.uuid4()
    gate = _gate(0.7)
    with_doc = await gate.check(SCOPE, [_match(d, 0, score)], doc_id=d)
    without = await gate.check(SCOPE, [_match(d, 0, score)])
    assert with_doc.outcome == without.outcome == outcome


# U11 (EV-06)
def test_iso_02_message_in_ignores_ids_in_body() -> None:
    parsed = MessageIn.model_validate(
        {
            "content": "Q",
            "doc_id": str(uuid.uuid4()),
            "document_id": str(uuid.uuid4()),
            "namespace": "org_x_user_y",
        }
    )
    assert parsed.model_dump() == {"content": "Q"}
