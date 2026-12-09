"""Spec 3.3.2 plan tests 15-24 (eval EV-02..EV-19): errors and disconnects during a stream.

Needs the db container (docker compose up -d db). Real Postgres and the real app wiring;
``InMemoryVectorIndex``, ``FakeEmbeddingProvider`` and ``FakeLLMProvider`` from ``app.state``.
No network. Frames are parsed from raw bytes. Disconnects are simulated with a raw ASGI call that
reports ``spec_version`` 2.3 (as uvicorn does), because httpx ``ASGITransport`` cannot cut a
response short.

Rule R1: a test that expects an open or closed gate first asserts the score of the query that will
be retrieved, through a separate retriever with its own embedding provider.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.errors import GENERIC_500_MESSAGE, UpstreamUnavailableError
from app.core.scope import Scope
from app.core.security import create_access_token, hash_password
from app.core.usage import UsageEvent, UsageRecorder
from app.main import create_app
from app.models import Base, Chat, Document, Message, Organization, UsageLog, User
from app.models.enums import UsageKind, UserRole
from app.providers.fake_embeddings import fake_vector
from app.providers.fake_llm import FakeLLMProvider
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.llm import LLMProvider
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.messages import MessageRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.users import UserRepository
from app.repositories.vectors import ChunkVector, VectorRepository
from app.services.rag import AnswerStarted, AnswerToken, RagService
from app.services.retrieval import Retriever
from app.services.similarity_gate import KB_NOT_FOUND_REPLY
from tests.fakes import FakeEmbeddingProvider

pytestmark = pytest.mark.integration

DIM = 3072
PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/chats"
Q = "How many casual leave days do employees get?"
HR_FILE = "HR_Leave_Policy_v2.pdf"
EMPLOYEE_TEXT = "Employees get 14 days of casual leave per year."
CONTRACTOR_TEXT = "Contractors get 6 days of casual leave per year, unpaid."
TRAVEL_TEXT = "Globex staff fly economy class on all flights."
A_ANSWER = "Employees get 14 days of casual leave [HR_Leave_Policy_v2.pdf p.2]."
UPSTREAM = {
    "code": "upstream_unavailable",
    "message": "The assistant is temporarily unavailable, please try again.",
}
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

Sessions = async_sessionmaker[AsyncSession]
Event = tuple[str, dict[str, Any]]


class _Recorder:
    async def record(self, event: UsageEvent) -> None:
        return None


def parse_frames(raw: bytes) -> list[Event]:
    frames = raw.split(b"\n\n")
    assert frames[-1] == b"", "the stream must end with a blank line"
    events: list[Event] = []
    for frame in frames[:-1]:
        lines = frame.split(b"\n")
        assert len(lines) == 2, frame
        assert lines[0].startswith(b"event: ") and lines[1].startswith(b"data: "), frame
        events.append(
            (lines[0][len(b"event: ") :].decode(), json.loads(lines[1][len(b"data: ") :]))
        )
    return events


@dataclass
class Reply:
    status: int
    headers: httpx.Headers
    raw: bytes

    def events(self) -> list[Event]:
        assert self.status == 200, self.raw
        assert self.headers.get("content-type", "").startswith("text/event-stream")
        return parse_frames(self.raw)

    def names(self) -> list[str]:
        return [name for name, _ in self.events()]


@dataclass
class Env:
    app: FastAPI
    http: httpx.AsyncClient
    sessions: Sessions
    settings: Settings
    llm: FakeLLMProvider
    embeddings: FakeEmbeddingProvider
    index: InMemoryVectorIndex
    orgs: dict[int, Organization]
    users: dict[str, User]
    hr: Document

    def headers(self, who: str, **extra: str) -> dict[str, str]:
        user = self.users[who]
        token = create_access_token(
            self.settings,
            user_id=user.id,
            organization_id=user.organization_id,
            role=UserRole(user.role),
        )
        return {"Authorization": f"Bearer {token}", **extra}

    def scope(self, who: str) -> Scope:
        user = self.users[who]
        return Scope(
            organization_id=user.organization_id, user_id=user.id, role=UserRole(user.role)
        )

    def vectors(self, session: AsyncSession) -> VectorRepository:
        return VectorRepository(session, self.index, dimension=DIM)

    def service(self, session: AsyncSession, llm: LLMProvider | None = None) -> RagService:
        return RagService.from_settings(
            self.settings,
            llm=llm or self.llm,
            embeddings=self.embeddings,
            chats=ChatRepository(session),
            messages=MessageRepository(session),
            users=UserRepository(session),
            documents=DocumentRepository(session),
            vectors=self.vectors(session),
            usage_log=UsageLogRepository(session),
        )

    async def score(self, who: str, query: str) -> float:
        """Rule R1: own embedding provider, so the service's fakes see nothing."""
        async with self.sessions() as s:
            retriever = Retriever(
                FakeEmbeddingProvider(dimension=DIM),
                self.vectors(s),
                DocumentRepository(s),
                top_k=self.settings.top_k,
            )
            found = await retriever.retrieve(self.scope(who), query, usage=_Recorder())
        return found[0].score if found else 0.0

    async def new_chat(self, who: str = "a") -> uuid.UUID:
        owner = self.users[who]
        chat = Chat(
            organization_id=owner.organization_id,
            user_id=owner.id,
            mode="kb",
            title="New chat",
            updated_at=T0,
        )
        async with self.sessions() as s:
            s.add(chat)
            await s.commit()
        return chat.id

    async def post(
        self, chat_id: uuid.UUID, content: str = Q, *, who: str = "a", request_id: str | None = None
    ) -> Reply:
        extra = {"X-Request-ID": request_id} if request_id else {}
        async with self.http.stream(
            "POST",
            f"{URL}/{chat_id}/messages",
            headers=self.headers(who, **extra),
            json={"content": content},
        ) as resp:
            raw = b"".join([chunk async for chunk in resp.aiter_bytes()])
            return Reply(resp.status_code, resp.headers, raw)

    async def messages(self, chat_id: uuid.UUID) -> list[Message]:
        async with self.sessions() as s:
            statement = (
                select(Message).where(Message.chat_id == chat_id).order_by(Message.created_at)
            )
            return list((await s.scalars(statement)).all())

    async def chat(self, chat_id: uuid.UUID) -> Chat:
        async with self.sessions() as s:
            return (await s.scalars(select(Chat).where(Chat.id == chat_id))).one()

    async def usage_kinds(self, request_id: str) -> list[str]:
        async with self.sessions() as s:
            statement = select(UsageLog.kind).where(UsageLog.request_id == request_id)
            return sorted((await s.scalars(statement)).all())

    @property
    def checked_out(self) -> int:
        return int(self.app.state.db_engine.pool.checkedout())


def _user(org: Organization, role: str = "user") -> User:
    return User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash=hash_password(PW),
        role=role,
    )


def _doc(org: Organization, uploader: User, filename: str) -> Document:
    return Document(
        organization_id=org.id,
        uploaded_by=uploader.id,
        filename=filename,
        mime_type="application/pdf",
        size_bytes=10,
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        raw_path="raw/key",
        scope="kb",
        status="ready",
        namespace=org.active_kb_namespace,
    )


@pytest.fixture
async def schema(db_engine: AsyncEngine) -> AsyncIterator[None]:
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield
    finally:
        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
async def env(
    database_url: str, monkeypatch: pytest.MonkeyPatch, db_engine: AsyncEngine, schema: None
) -> AsyncIterator[Env]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    settings = get_settings()
    sessions: Sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    org1, org2 = (Organization(name=n) for n in ("Orbitra", "Globex"))
    users = {
        "a": _user(org1),
        "b": _user(org1),
        "admin": _user(org1, "admin"),
        "c": _user(org2),
    }
    async with sessions() as s:
        for org in (org1, org2):
            s.add(org)
        await s.flush()
        for user in users.values():
            s.add(user)
        await s.commit()

    app = create_app()
    index: InMemoryVectorIndex = app.state.vector_index
    docs: dict[str, Document] = {
        "hr": _doc(org1, users["admin"], HR_FILE),
        "travel": _doc(org2, users["c"], "Globex_Travel.pdf"),
    }
    async with sessions() as s:
        for doc in docs.values():
            s.add(doc)
        await s.commit()
    for key, org, owner, chunks, page in (
        ("hr", org1, "admin", [EMPLOYEE_TEXT, CONTRACTOR_TEXT], 2),
        ("travel", org2, "c", [TRAVEL_TEXT], 1),
    ):
        user = users[owner]
        admin_scope = Scope(organization_id=org.id, user_id=user.id, role=UserRole(user.role))
        async with sessions() as s:
            await VectorRepository(s, index, dimension=DIM).upsert(
                admin_scope,
                docs[key].id,
                [ChunkVector(i, fake_vector(t, DIM), t, page=page) for i, t in enumerate(chunks)],
                chunker_version="sa-1",
                embedding_model="fake-embedding",
            )
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    llm = app.state.llm_provider
    embeddings = app.state.embedding_provider
    assert isinstance(llm, FakeLLMProvider)
    assert isinstance(embeddings, FakeEmbeddingProvider)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield Env(
                app,
                client,
                sessions,
                settings,
                llm,
                embeddings,
                index,
                {1: org1, 2: org2},
                users,
                docs["hr"],
            )
    finally:
        await app.state.db_engine.dispose()


@dataclass
class Cut:
    frames: list[Event]
    returned: bool = True


async def asgi_post(
    env: Env,
    chat_id: uuid.UUID,
    content: str = Q,
    *,
    cut_after_tokens: int,
    block_send: bool = False,
) -> Cut:
    """A raw ASGI call (spec_version 2.3, like uvicorn). When the ``cut_after_tokens``-th token
    frame is sent, the client disconnects; with ``block_send`` that send never returns."""
    body = json.dumps({"content": content}).encode()
    headers = {**env.headers("a"), "Content-Type": "application/json"}
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": f"{URL}/{chat_id}/messages",
        "raw_path": f"{URL}/{chat_id}/messages".encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            *[(k.lower().encode(), v.encode()) for k, v in headers.items()],
            (b"content-length", str(len(body)).encode()),
        ],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    disconnect = asyncio.Event()
    delivered = False
    frames: list[Event] = []
    tokens = 0

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal tokens
        if message["type"] != "http.response.body" or not message.get("body"):
            return
        frames.extend(parse_frames(message["body"]))
        if frames[-1][0] == "token":
            tokens += 1
            if tokens == cut_after_tokens:
                disconnect.set()
                if block_send:
                    await asyncio.Event().wait()

    await asyncio.wait_for(env.app(scope, receive, send), 10)  # type: ignore[arg-type]
    return Cut(frames)


class HangingLLM:
    """Streams three tokens, then waits forever. Records how the stream ended."""

    def __init__(self) -> None:
        self.pulled = 0
        self.cancelled = False
        self.closed = False

    @property
    def model(self) -> str:
        return "hanging-llm"

    async def generate(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> str:
        return ""

    async def stream(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> AsyncIterator[str]:
        try:
            for piece in ("Employees ", "get ", "14 "):
                self.pulled += 1
                yield piece
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        finally:
            self.closed = True


class RecordingLLM:
    """Streams five tokens; records whether the stream was closed."""

    PIECES = ("Employees ", "get ", "14 ", "days ", "a year.")

    def __init__(self) -> None:
        self.closed = False

    @property
    def model(self) -> str:
        return "recording-llm"

    async def generate(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> str:
        return ""

    async def stream(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> AsyncIterator[str]:
        try:
            for piece in self.PIECES:
                yield piece
        finally:
            self.closed = True


# 15 (EV-02) AC-3.3-02
async def test_fake_llm_fails_after_3_tokens_AC_3_3_02(env: Env) -> None:
    assert await env.score("a", Q) >= 0.5  # R1
    chat_id = await env.new_chat("a")
    env.llm.script(["Employees ", "get ", "14 ", UpstreamUnavailableError()])
    reply = await env.post(chat_id, Q, request_id="req-ac-02")
    events = reply.events()
    assert [n for n, _ in events] == ["meta", "token", "token", "token", "error"]
    assert events[-1][1] == UPSTREAM
    assert not any("citations" in data for _, data in events)

    rows = await env.messages(chat_id)
    assert [(r.role, r.status) for r in rows] == [("user", "complete"), ("assistant", "error")]
    user_row, assistant = rows
    assert user_row.content == Q
    assert str(assistant.id) == events[0][1]["message_id"]
    assert assistant.content == "Employees get 14 "
    assert assistant.citations == []
    assert assistant.rewritten_query is None
    assert assistant.top_score is not None and assistant.top_score >= 0.5
    assert assistant.request_id == "req-ac-02"

    detail = await env.http.get(f"{URL}/{chat_id}", headers=env.headers("a"))
    shown = detail.json()["messages"][1]
    assert (shown["id"], shown["status"], shown["content"], shown["citations"]) == (
        str(assistant.id),
        "error",
        "Employees get 14 ",
        [],
    )
    assert (await env.chat(chat_id)).title == "New chat"
    assert await env.usage_kinds("req-ac-02") == ["embed_query"]
    async with env.sessions() as s:
        stored = (
            await s.scalars(
                select(Message).where(
                    Message.request_id == "req-ac-02", Message.role == "assistant"
                )
            )
        ).all()
    assert [m.status for m in stored] == ["error"]


# 16 (EV-03)
async def test_upstream_fails_before_first_token_stores_empty_error_edge_2(env: Env) -> None:
    assert await env.score("a", Q) >= 0.5  # R1
    chat_id = await env.new_chat("a")
    env.llm.script(UpstreamUnavailableError())
    reply = await env.post(chat_id, Q)
    events = reply.events()
    assert [n for n, _ in events] == ["meta", "error"]
    rows = await env.messages(chat_id)
    assert [(r.role, r.status) for r in rows] == [("user", "complete"), ("assistant", "error")]
    assert str(rows[1].id) == events[0][1]["message_id"]
    assert rows[1].content == "" and rows[1].citations == []


# 17 (EV-04)
async def test_failure_before_meta_stores_question_and_empty_error_Q1(env: Env) -> None:
    chat_id = await env.new_chat("a")
    env.embeddings.fail_with = UpstreamUnavailableError()
    reply = await env.post(chat_id, Q)
    events = reply.events()
    assert [n for n, _ in events] == ["error"]
    assert events[0][1] == UPSTREAM
    assert env.llm.calls == []
    rows = await env.messages(chat_id)
    assert [(r.role, r.status, r.content) for r in rows] == [
        ("user", "complete", Q),
        ("assistant", "error", ""),
    ]


# 18 (EV-07)
async def test_unexpected_error_mid_stream_stores_partial_FR_3_3_04(env: Env) -> None:
    assert await env.score("a", Q) >= 0.5  # R1
    chat_id = await env.new_chat("a")
    env.llm.script(["Employees ", RuntimeError("boom secret text")])
    reply = await env.post(chat_id, Q)
    events = reply.events()
    assert [n for n, _ in events] == ["meta", "token", "error"]
    assert events[-1][1] == {"code": "internal_error", "message": GENERIC_500_MESSAGE}
    assert b"boom secret text" not in reply.raw
    rows = await env.messages(chat_id)
    assert (rows[1].status, rows[1].content) == ("error", "Employees ")


# 19 (EV-14)
async def test_client_disconnect_while_model_streams_FR_3_3_05(env: Env) -> None:
    assert await env.score("a", Q) >= 0.5  # R1
    llm = HangingLLM()
    env.app.state.llm_provider = llm
    chat_id = await env.new_chat("a")
    cut = await asgi_post(env, chat_id, cut_after_tokens=3)
    assert env.checked_out == 0  # checked before any other await
    assert [n for n, _ in cut.frames] == ["meta", "token", "token", "token"]
    assert (llm.cancelled, llm.closed, llm.pulled) == (True, True, 3)
    rows = await env.messages(chat_id)
    assert [(r.role, r.status) for r in rows] == [("user", "complete"), ("assistant", "error")]
    assert str(rows[1].id) == cut.frames[0][1]["message_id"]
    assert rows[1].content == "Employees get 14 "
    assert rows[1].citations == []


# 20 (EV-15)
async def test_client_disconnect_while_sending_FR_3_3_05_IN_02(env: Env) -> None:
    assert await env.score("a", Q) >= 0.5  # R1
    llm = RecordingLLM()
    env.app.state.llm_provider = llm
    chat_id = await env.new_chat("a")
    cut = await asgi_post(env, chat_id, cut_after_tokens=2, block_send=True)
    assert env.checked_out == 0
    assert [n for n, _ in cut.frames] == ["meta", "token", "token"]
    rows = await env.messages(chat_id)
    assistants = [r for r in rows if r.role == "assistant"]
    assert [(r.status, r.content) for r in assistants] == [("error", "Employees get ")]
    assert llm.closed


# 21 (EV-18)
async def test_retry_after_failed_turn_completes(env: Env) -> None:
    assert await env.score("a", Q) >= 0.5  # R1
    chat_id = await env.new_chat("a")
    env.llm.script(UpstreamUnavailableError())
    failed = await env.post(chat_id, Q)
    assert failed.names() == ["meta", "error"]

    assert await env.score("a", Q) >= 0.5  # R1 on the rewritten query (the same text)
    before = len(env.llm.calls)
    env.llm.script(Q, A_ANSWER)  # first reply is the rewrite, the second is the answer
    retry = (await env.post(chat_id, Q)).events()
    assert retry[0][0] == "meta" and retry[0][1]["rewritten_query"] == Q
    assert retry[-1][0] == "done"
    message = retry[-1][1]["message"]
    assert message["status"] == "complete"
    assert [(c["filename"], c["page"]) for c in message["citations"]] == [(HR_FILE, 2)]
    calls = env.llm.calls[before:]
    assert [c.kind for c in calls] == [UsageKind.REWRITE, UsageKind.ANSWER]
    history_block = calls[1].user.split("Conversation so far (for context only):")[1]
    assert Q in history_block.split("Question:")[0]

    rows = await env.messages(chat_id)
    assert [(r.role, r.status) for r in rows] == [
        ("user", "complete"),
        ("assistant", "error"),
        ("user", "complete"),
        ("assistant", "complete"),
    ]
    assert (await env.chat(chat_id)).title == Q


# 22 (EV-17)
async def test_record_interrupted_answer_is_owner_scoped(env: Env) -> None:
    chat_id = await env.new_chat("a")
    before = await env.chat(chat_id)
    for who in ("b", "c"):  # same org, other org
        async with env.sessions() as s:
            kept = await env.service(s).record_interrupted_answer(
                env.scope(who),
                chat_id,
                message_id=uuid.uuid4(),
                content="stolen",
                rewritten_query=None,
                top_score=None,
                request_id="req-22",
            )
            assert kept is False
            count = len((await s.scalars(select(Message).where(Message.chat_id == chat_id))).all())
            assert count == 0
            await s.rollback()
    assert await env.messages(chat_id) == []
    assert (await env.chat(chat_id)).updated_at == before.updated_at

    message_id = uuid.uuid4()
    async with env.sessions() as s:
        kept = await env.service(s).record_interrupted_answer(
            env.scope("a"),
            chat_id,
            message_id=message_id,
            content="part",
            rewritten_query=None,
            top_score=None,
            request_id="req-22",
        )
        assert kept is True
        await s.commit()
    rows = await env.messages(chat_id)
    assert len(rows) == 1
    row = rows[0]
    assert (row.id, row.role, row.status, row.content) == (
        message_id,
        "assistant",
        "error",
        "part",
    )
    assert row.citations == [] and row.request_id == "req-22"
    assert (await env.chat(chat_id)).updated_at > before.updated_at


# 23 (EV-16)
async def test_rag_closes_model_stream_when_turn_is_closed(env: Env) -> None:
    assert await env.score("a", Q) >= 0.5  # R1
    chat_id = await env.new_chat("a")
    llm = RecordingLLM()
    async with env.sessions() as s:
        events = await env.service(s, llm).answer(env.scope("a"), chat_id, Q, request_id="r23")
        assert isinstance(events, AsyncGenerator)
        async for event in events:
            if isinstance(event, AnswerToken):
                break
            assert isinstance(event, AnswerStarted)
        assert not llm.closed
        await events.aclose()
        assert llm.closed
        await s.rollback()


# 24 (EV-19)
async def test_failed_and_disconnected_turns_log_no_text(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert await env.score("a", Q) >= 0.5  # R1
    chat_one = await env.new_chat("a")
    env.llm.script(["Employees ", "get ", "14 ", UpstreamUnavailableError()])
    await env.post(chat_one, Q)
    env.app.state.llm_provider = HangingLLM()
    chat_two = await env.new_chat("a")
    await asgi_post(env, chat_two, cut_after_tokens=3)

    baseline = set(logging.LogRecord("n", 0, "p", 0, "m", None, None).__dict__) | {
        "message",
        "asctime",
        "taskName",
    }
    forbidden = (Q, "Employees ", "Employees get 14", HR_FILE, "boom secret text")
    stream_records = []
    for record in caplog.records:
        blob = record.getMessage() + repr(
            {k: v for k, v in vars(record).items() if k not in baseline}
        )
        for text in forbidden:
            assert text not in blob, (record.name, text)
        if record.name == "app.services.message_stream":
            stream_records.append(record)
    kept = [r for r in stream_records if getattr(r, "kept", None) is True]
    assert any(
        getattr(r, "tokens", None) == 3 and getattr(r, "phase", None) == "streaming" for r in kept
    )
    assert any(r.getMessage() == "chat stream disconnected" for r in stream_records)
    allowed = {"code", "error_type", "phase", "tokens", "kept", "_ei_request_id"}
    for record in stream_records:
        extras = set(vars(record)) - baseline
        if record.getMessage() in {"chat stream failed", "chat stream disconnected"}:
            assert extras <= allowed, extras


# EV-05
async def test_partial_naming_a_source_is_stored_without_citations(env: Env) -> None:
    assert await env.score("a", Q) >= 0.5  # R1
    chat_id = await env.new_chat("a")
    env.llm.script(
        ["Employees get 14 days ", "[HR_Leave_Policy_v2.pdf p.2].", UpstreamUnavailableError()]
    )
    reply = await env.post(chat_id, Q)
    events = reply.events()
    assert [n for n, _ in events] == ["meta", "token", "token", "error"]
    assert not any("citations" in data for _, data in events)
    rows = await env.messages(chat_id)
    assert (rows[1].status, rows[1].citations) == ("error", [])


# EV-06
async def test_partial_equal_to_not_found_reply_is_stored_as_error(env: Env) -> None:
    assert await env.score("a", Q) >= 0.5  # R1
    chat_id = await env.new_chat("a")
    env.llm.script(
        ["I couldn't find ", "this in the company documents.", UpstreamUnavailableError()]
    )
    reply = await env.post(chat_id, Q)
    assert reply.names() == ["meta", "token", "token", "error"]
    rows = await env.messages(chat_id)
    assert rows[1].status == "error"
    assert rows[1].content == KB_NOT_FOUND_REPLY
    assert rows[1].citations == []
    detail = await env.http.get(f"{URL}/{chat_id}", headers=env.headers("a"))
    assert detail.json()["messages"][1]["status"] == "error"
