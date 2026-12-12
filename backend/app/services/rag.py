"""Answer orchestration (FR-3.2-08, FR-3.2-09): one chat turn (Company Knowledge or document chat).

``answer`` checks the chat, then returns the turn as a stream of events: rewrite, retrieve, gate,
``answer-v1`` prompt, model stream, citations, persist. Nothing here commits: the caller owns the
transaction, and every write is flushed before ``AnswerDone``. Provider errors propagate. Logs
counts and enums only, never any question, document, answer, title or organization text.
"""

import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Final, Self

from app.core.config import Settings
from app.core.errors import ChatNotFoundError, DocumentDeletedError, DocumentNotReadyError
from app.core.logging import get_request_id
from app.core.scope import Scope
from app.models.chat import Chat
from app.models.enums import ChatMode, DocStatus, MessageRole, MessageStatus
from app.models.message import Message
from app.prompts import answer_v1
from app.providers.embeddings import EmbeddingProvider
from app.providers.llm import LLMProvider
from app.repositories.chats import NEW_CHAT_TITLE, ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.messages import MessageRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.users import UserRepository
from app.repositories.vectors import VectorRepository
from app.schemas.chats import MessageOut
from app.schemas.common import Citation
from app.services.citations import cite_answer
from app.services.history import HistoryWindow
from app.services.query_rewrite import QueryRewriter
from app.services.retrieval import Retriever
from app.services.similarity_gate import SimilarityGate

TITLE_MAX_CHARS: Final = 60
_TITLE_MIN_CUT: Final = 40  # an earlier last space would lose too much of the question

logger = logging.getLogger("app.services.rag")


@dataclass(frozen=True, slots=True)
class AnswerStarted:
    """Only when the gate is open, right before the model is called."""

    message_id: uuid.UUID  # the id the assistant message will be stored with
    rewritten_query: str | None
    top_score: float | None = None  # internal: kept with a partial answer, never sent in `meta`


@dataclass(frozen=True, slots=True)
class AnswerToken:
    text: str  # one non-empty model chunk, in order


@dataclass(frozen=True, slots=True)
class AnswerDone:
    """Always last; yielded only after every write of the turn is flushed."""

    message: MessageOut


type AnswerEvent = AnswerStarted | AnswerToken | AnswerDone


def chat_title_from(question: str) -> str | None:
    """The question on one line, at most ``TITLE_MAX_CHARS``; ``None`` when it is blank."""
    text = " ".join(question.split())
    if len(text) <= TITLE_MAX_CHARS:
        return text or None
    cut = text[: TITLE_MAX_CHARS - 1]
    space = cut.rfind(" ")
    if space >= _TITLE_MIN_CUT:
        cut = cut[:space]
    return cut.rstrip() + "…"


def _message_out(stored: Message) -> MessageOut:
    return MessageOut.model_validate(
        {
            "id": stored.id,
            "role": stored.role,
            "content": stored.content,
            "status": stored.status,
            "citations": [Citation.model_validate(c) for c in stored.citations],
            "created_at": stored.created_at,
        }
    )


class RagService:
    def __init__(
        self,
        *,
        chats: ChatRepository,
        messages: MessageRepository,
        users: UserRepository,
        usage_log: UsageLogRepository,
        documents: DocumentRepository,
        history: HistoryWindow,
        rewriter: QueryRewriter,
        retriever: Retriever,
        gate: SimilarityGate,
        max_history: int,
    ) -> None:
        self._chats = chats
        self._messages = messages
        self._users = users
        self._usage_log = usage_log
        self._documents = documents
        self._history = history
        self._rewriter = rewriter
        self._retriever = retriever
        self._gate = gate
        self._max_history = max_history

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        llm: LLMProvider,
        embeddings: EmbeddingProvider,
        chats: ChatRepository,
        messages: MessageRepository,
        users: UserRepository,
        documents: DocumentRepository,
        vectors: VectorRepository,
        usage_log: UsageLogRepository,
    ) -> Self:
        return cls(
            chats=chats,
            messages=messages,
            users=users,
            usage_log=usage_log,
            documents=documents,
            history=HistoryWindow.from_settings(settings, messages),
            rewriter=QueryRewriter.from_settings(settings, llm),
            retriever=Retriever.from_settings(settings, embeddings, vectors, documents),
            gate=SimilarityGate.from_settings(settings, llm, documents),
            max_history=settings.history_messages,
        )

    async def answer(
        self, scope: Scope, chat_id: uuid.UUID, question: str, *, request_id: str | None = None
    ) -> AsyncIterator[AnswerEvent]:
        """Raises 404 / 409 here, before the caller opens a stream; nothing is written and no
        provider is called until the returned iterator is consumed."""
        row = await self._chats.get_summary(scope, chat_id)
        if row is None:
            raise ChatNotFoundError()
        chat = row.chat
        doc_id: uuid.UUID | None = None
        if chat.mode == ChatMode.UPLOAD:
            doc_id = await self._ready_document_id(scope, chat)
        rid = request_id or get_request_id()  # captured now, inside the request context
        return self._run(scope, chat.id, chat.title, question, rid, doc_id=doc_id)

    async def _ready_document_id(self, scope: Scope, chat: Chat) -> uuid.UUID:
        """The chat's own ``ready`` personal document. The owner is checked before the status,
        so nothing about another user's document leaks. The id comes from the chat row only."""
        if chat.document_id is None:
            raise DocumentDeletedError()
        doc = await self._documents.get_personal(scope, chat.document_id)
        if doc is None:
            raise ChatNotFoundError()
        if doc.status == DocStatus.DELETING.value:
            raise DocumentDeletedError()
        if doc.status != DocStatus.READY.value:
            raise DocumentNotReadyError()
        return doc.id

    async def record_interrupted_answer(
        self,
        scope: Scope,
        chat_id: uuid.UUID,
        *,
        message_id: uuid.UUID | None,
        content: str,
        rewritten_query: str | None,
        top_score: float | None,
        request_id: str | None,
    ) -> bool:
        """Stores the assistant side of a failed or cut-off turn: status ``error``, the text
        streamed so far (may be empty) and no citations (CHAT-05). ``False`` when the caller no
        longer owns the chat. Never commits and never logs text."""
        stored = await self._messages.insert(
            scope,
            chat_id,
            message_id=message_id,
            role=MessageRole.ASSISTANT,
            content=content,
            status=MessageStatus.ERROR,
            citations=(),
            rewritten_query=rewritten_query,
            top_score=top_score,
            request_id=request_id,
        )
        return stored is not None

    async def _run(
        self,
        scope: Scope,
        chat_id: uuid.UUID,
        title: str,
        question: str,
        request_id: str | None,
        *,
        doc_id: uuid.UUID | None,
    ) -> AsyncIterator[AnswerEvent]:
        usage = self._usage_log.recorder(scope, request_id=request_id)
        user_message = await self._messages.insert(
            scope, chat_id, role=MessageRole.USER, content=question, request_id=request_id
        )
        if user_message is None:  # the chat was deleted meanwhile
            raise ChatNotFoundError()
        history = await self._history.load(scope, chat_id, exclude_message_id=user_message.id)
        rewrite = await self._rewriter.rewrite(question, history, usage=usage)
        matches = await self._retriever.retrieve(scope, rewrite.query, usage=usage, doc_id=doc_id)
        decision = await self._gate.check(scope, matches, doc_id=doc_id)

        message_id = uuid.uuid4()
        citations: Sequence[Citation] = ()
        prompt_version: str | None = None
        if decision.reply is not None and decision.status is not None:  # closed: no model call
            content, status = decision.reply, decision.status
        else:
            org_name = await self._users.get_organization_name(scope)
            if org_name is None:  # unreachable: the user row has a foreign key to it
                raise RuntimeError("the caller's organization does not exist")
            prompt = answer_v1.render(
                org_name=org_name,
                question=question,  # the rewritten query is only the search query
                chunks=decision.matches,
                history=history,
                max_history=self._max_history,
                not_found_text=decision.not_found_text,
            )
            prompt_version = prompt.version
            yield AnswerStarted(message_id, rewrite.rewritten_query, decision.top_score)
            parts: list[str] = []
            pieces = self._gate.open_stream(decision, prompt, usage=usage)
            try:
                async for piece in pieces:
                    if piece:
                        parts.append(piece)
                        yield AnswerToken(piece)
            finally:
                aclose = getattr(pieces, "aclose", None)
                if aclose is not None:
                    await aclose()  # generation stops when the turn is closed (FR-3.3-05)
            reply = "".join(parts)
            content, status = decision.not_found_text, MessageStatus.NOT_FOUND
            if reply.strip():
                cited = cite_answer(reply, decision.matches, not_found_text=decision.not_found_text)
                if cited.status is MessageStatus.COMPLETE:
                    content, status, citations = reply, cited.status, cited.citations

        stored = await self._messages.insert(
            scope,
            chat_id,
            message_id=message_id,
            role=MessageRole.ASSISTANT,
            content=content,
            status=status,
            citations=citations,
            rewritten_query=rewrite.rewritten_query,
            top_score=decision.top_score,
            request_id=request_id,
        )
        if stored is None:
            raise ChatNotFoundError()
        new_title = chat_title_from(question) if title == NEW_CHAT_TITLE else None
        if new_title is not None:
            await self._chats.rename(scope, chat_id, new_title)

        logger.info(
            "rag answer",
            extra={
                "gate_outcome": decision.outcome,
                "status": status.value,
                "rewrite_outcome": rewrite.outcome,
                "history_turns": len(history),
                "matches": len(matches),
                "top_score": decision.top_score,
                "citations": len(citations),
                "prompt_version": prompt_version,
                "title_set": new_title is not None,
            },
        )
        yield AnswerDone(_message_out(stored))
