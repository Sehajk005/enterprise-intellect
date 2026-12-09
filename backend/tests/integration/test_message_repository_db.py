"""MessageRepository.insert against a real database (spec 3.1.2, plan tests 8-17)."""

import asyncio
import itertools
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.scope import Scope
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import Base, Chat, Message, Organization, User
from app.models.enums import ChatMode, MessageRole, MessageStatus, UserRole
from app.repositories.chats import ChatRepository
from app.repositories.messages import InvalidCitationsError, MessageRepository
from app.schemas.common import Citation

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
CITATION_KEYS = {"document_id", "filename", "page", "section", "chunk_index", "score"}
MESSAGE_KEYS = {"id", "role", "content", "status", "citations", "created_at"}
PW = "correct-horse-battery"  # pragma: allowlist secret


def _citations() -> list[Citation]:
    return [
        Citation(
            document_id=uuid.uuid4(),
            filename="policy.pdf",
            page=4,
            section="3.2 Contractor leave — casual",
            chunk_index=7,
            score=0.81,
        ),
        Citation(
            document_id=uuid.uuid4(),
            filename="notes.txt",
            page=None,
            section=None,
            chunk_index=0,
            score=0.66,
        ),
    ]


def is_not_found(m: Message) -> bool:
    return m.status == "not_found" and m.citations == []


@dataclass
class _World:
    sessions: async_sessionmaker[AsyncSession]
    users: list[User]
    scope_a: Scope
    scope_b: Scope
    scope_c: Scope

    async def add_chat(self, mode: str = "kb", title: str = "Mine", minutes: int = 0) -> uuid.UUID:
        chat = Chat(
            organization_id=self.scope_a.organization_id,
            user_id=self.scope_a.user_id,
            mode=mode,
            title=title,
            updated_at=T0 + timedelta(minutes=minutes),
        )
        async with self.sessions() as s:
            s.add(chat)
            await s.commit()
        return chat.id

    async def chat_row(self, chat_id: uuid.UUID) -> Chat | None:
        async with self.sessions() as s:
            return (await s.execute(select(Chat).where(Chat.id == chat_id))).scalar_one_or_none()

    async def msg_count(self, chat_id: uuid.UUID | None = None) -> int:
        stmt = select(func.count()).select_from(Message)
        if chat_id is not None:
            stmt = stmt.where(Message.chat_id == chat_id)
        async with self.sessions() as s:
            return int(await s.scalar(stmt) or 0)

    async def read(self, chat_id: uuid.UUID) -> list[Message]:
        async with self.sessions() as s:
            return await MessageRepository(s).list_for_chat(self.scope_a, chat_id)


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
async def world(db_engine: AsyncEngine, schema: None) -> _World:
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    org1, org2 = Organization(id=uuid.uuid4(), name="O1"), Organization(id=uuid.uuid4(), name="O2")
    users = [
        User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role="user",
        )
        for org in (org1, org1, org2)
    ]
    async with sessions() as s:
        for obj in (org1, org2, *users):
            s.add(obj)
            await s.flush()
        await s.commit()
    a, b, c = (Scope(u.organization_id, u.id, UserRole.USER) for u in users)
    return _World(sessions, users, a, b, c)


async def test_ac_3_1_02_messages_return_in_insert_order(world: _World) -> None:
    chat = await world.add_chat()
    async with world.sessions() as s:
        repo = MessageRepository(s)
        for i in range(5):
            role = MessageRole.USER if i % 2 == 0 else MessageRole.ASSISTANT
            assert await repo.insert(world.scope_a, chat, role=role, content=f"m{i}") is not None
        await s.commit()
    async with world.sessions() as s:
        await MessageRepository(s).insert(
            world.scope_a, chat, role=MessageRole.ASSISTANT, content="m5"
        )
        await s.commit()
    rows = await world.read(chat)
    assert [m.content for m in rows] == [f"m{i}" for i in range(6)]
    stamps = [m.created_at for m in rows]
    assert all(a < b for a, b in itertools.pairwise(stamps))


async def test_ac_3_1_02_citations_round_trip_through_jsonb(world: _World) -> None:
    chat = await world.add_chat()
    originals = _citations()
    async with world.sessions() as s:
        repo = MessageRepository(s)
        msg = await repo.insert(
            world.scope_a,
            chat,
            role=MessageRole.ASSISTANT,
            content="answer",
            citations=originals,
        )
        empty = await repo.insert(world.scope_a, chat, role=MessageRole.ASSISTANT, content="none")
        await s.commit()
    assert msg is not None and empty is not None
    async with world.sessions() as s:
        raw = (
            await s.execute(text("SELECT citations FROM messages WHERE id = :id"), {"id": msg.id})
        ).scalar_one()
        raw_empty = (
            await s.execute(text("SELECT citations FROM messages WHERE id = :id"), {"id": empty.id})
        ).scalar_one()
    assert isinstance(raw, list) and len(raw) == 2
    assert all(set(d) == CITATION_KEYS for d in raw)
    assert all(isinstance(d["document_id"], str) for d in raw)
    assert raw[1]["page"] is None and raw[1]["section"] is None
    assert raw_empty == []
    rows = await world.read(chat)
    by_id = {m.id: m for m in rows}
    assert [Citation.model_validate(d) for d in by_id[msg.id].citations] == originals
    assert by_id[empty.id].citations == []


async def test_fr_3_1_05_fields_round_trip(world: _World) -> None:
    chat = await world.add_chat()
    content = "## Q\n<script>x</script> & more"
    async with world.sessions() as s:
        repo = MessageRepository(s)
        await repo.insert(
            world.scope_a, chat, role=MessageRole.USER, content=content, request_id="req-123"
        )
        await repo.insert(
            world.scope_a,
            chat,
            role=MessageRole.ASSISTANT,
            content="a1",
            status=MessageStatus.COMPLETE,
            citations=_citations(),
            rewritten_query="standalone q",
            top_score=0.734,
        )
        await repo.insert(
            world.scope_a,
            chat,
            role=MessageRole.ASSISTANT,
            content="a2",
            status=MessageStatus.NOT_FOUND,
            citations=[],
            top_score=0.12,
        )
        await repo.insert(
            world.scope_a,
            chat,
            role=MessageRole.ASSISTANT,
            content="a3",
            status=MessageStatus.ERROR,
            top_score=0.0,
        )
        await s.commit()
    rows = await world.read(chat)
    assert [m.content for m in rows] == [content, "a1", "a2", "a3"]
    user, complete, not_found, error = rows
    assert (user.role, user.status, user.request_id) == ("user", "complete", "req-123")
    assert user.rewritten_query is None and user.top_score is None
    assert (complete.role, complete.status) == ("assistant", "complete")
    assert complete.rewritten_query == "standalone q"
    assert complete.top_score == pytest.approx(0.734, rel=1e-6)
    assert not_found.status == "not_found"
    assert not_found.top_score == pytest.approx(0.12, rel=1e-6)
    assert error.status == "error"
    assert error.top_score == 0.0 and error.top_score is not None
    for m in rows:
        assert m.organization_id == world.scope_a.organization_id
        assert m.chat_id == chat


async def test_ev_09_not_found_predicate_on_stored_rows(world: _World) -> None:
    chat = await world.add_chat()
    async with world.sessions() as s:
        repo = MessageRepository(s)
        await repo.insert(world.scope_a, chat, role=MessageRole.USER, content="q")
        nf = await repo.insert(
            world.scope_a,
            chat,
            role=MessageRole.ASSISTANT,
            content="not found text",
            status=MessageStatus.NOT_FOUND,
            citations=[],
            top_score=0.12,
        )
        await repo.insert(
            world.scope_a,
            chat,
            role=MessageRole.ASSISTANT,
            content="answer",
            citations=_citations()[:1],
        )
        await s.commit()
    assert nf is not None
    rows = await world.read(chat)
    nf_row = next(m for m in rows if m.id == nf.id)
    complete = rows[-1]
    assert nf_row.status == "not_found"
    assert nf_row.citations == [] and isinstance(nf_row.citations, list)
    assert is_not_found(nf_row) is True
    assert is_not_found(complete) is False
    async with world.sessions() as s:
        raw = (
            await s.execute(
                text("SELECT citations, citations IS NULL FROM messages WHERE id = :id"),
                {"id": nf.id},
            )
        ).one()
    assert raw[0] == [] and raw[1] is False


async def test_fr_3_1_05_insert_bumps_chat_updated_at_and_moves_chat_to_top(
    world: _World,
) -> None:
    x = await world.add_chat(title="X", minutes=0)
    y = await world.add_chat(title="Y", minutes=1)
    async with world.sessions() as s:
        before = await ChatRepository(s).list_summaries(world.scope_a, mode=ChatMode.KB, limit=100)
    assert [r.chat.id for r in before] == [y, x]
    async with world.sessions() as s:
        msg = await MessageRepository(s).insert(
            world.scope_a, x, role=MessageRole.USER, content="hi"
        )
        await s.commit()
    assert msg is not None
    row = await world.chat_row(x)
    assert row is not None
    assert row.updated_at > T0 + timedelta(minutes=1)
    assert row.updated_at == msg.created_at
    assert (row.title, row.mode) == ("X", "kb")
    async with world.sessions() as s:
        after = await ChatRepository(s).list_summaries(world.scope_a, mode=ChatMode.KB, limit=100)
    assert [r.chat.id for r in after] == [x, y]


async def test_iso_03_insert_into_unowned_or_missing_chat_writes_nothing(world: _World) -> None:
    chat = await world.add_chat()
    async with world.sessions() as s:
        repo = MessageRepository(s)
        r_b = await repo.insert(world.scope_b, chat, role=MessageRole.USER, content="x")
        r_c = await repo.insert(world.scope_c, chat, role=MessageRole.USER, content="x")
        r_missing = await repo.insert(
            world.scope_a, uuid.uuid4(), role=MessageRole.USER, content="x"
        )
        await s.commit()
    assert (r_b, r_c, r_missing) == (None, None, None)
    assert await world.msg_count() == 0
    row = await world.chat_row(chat)
    assert row is not None and row.updated_at == T0


async def test_insert_after_chat_deleted_writes_nothing(world: _World) -> None:
    chat = await world.add_chat()
    async with world.sessions() as s:
        assert await ChatRepository(s).delete(world.scope_a, chat) is True
        await s.commit()
    async with world.sessions() as s:
        result = await MessageRepository(s).insert(
            world.scope_a, chat, role=MessageRole.ASSISTANT, content="late"
        )
        await s.commit()
    assert result is None
    assert await world.msg_count(chat) == 0


async def test_chat_delete_waits_for_in_flight_message_write(world: _World) -> None:
    chat = await world.add_chat()
    s1 = world.sessions()
    async with s1 as session1:
        inserted = await MessageRepository(session1).insert(
            world.scope_a, chat, role=MessageRole.ASSISTANT, content="streaming"
        )
        assert inserted is not None

        async def _delete() -> bool:
            async with world.sessions() as session2:
                ok = await ChatRepository(session2).delete(world.scope_a, chat)
                await session2.commit()
                return ok

        task = asyncio.create_task(_delete())
        await asyncio.sleep(0.3)
        assert not task.done()
        await session1.commit()
        deleted = await asyncio.wait_for(task, timeout=5)
    assert deleted is True
    assert await world.chat_row(chat) is None
    assert await world.msg_count(chat) == 0


async def test_fr_3_1_06_invalid_citations_write_nothing(world: _World) -> None:
    chat = await world.add_chat()
    async with world.sessions() as s:
        with pytest.raises(InvalidCitationsError):
            await MessageRepository(s).insert(
                world.scope_a,
                chat,
                role=MessageRole.ASSISTANT,
                content="x",
                citations=[{"document_id": "bad"}],
            )
        await s.rollback()
    assert await world.msg_count() == 0
    row = await world.chat_row(chat)
    assert row is not None and row.updated_at == T0


async def test_request_id_longer_than_64_is_truncated(world: _World) -> None:
    chat = await world.add_chat()
    long_id = ("aB3._-" * 30)[:128]
    short_id = uuid.uuid4().hex
    async with world.sessions() as s:
        repo = MessageRepository(s)
        long_msg = await repo.insert(
            world.scope_a, chat, role=MessageRole.USER, content="l", request_id=long_id
        )
        short_msg = await repo.insert(
            world.scope_a, chat, role=MessageRole.USER, content="s", request_id=short_id
        )
        await s.commit()
    assert long_msg is not None and short_msg is not None
    rows = {m.id: m for m in await world.read(chat)}
    assert rows[long_msg.id].request_id == long_id[:64]
    assert rows[short_msg.id].request_id == short_id


# spec 3.2.8, plan test 31
async def test_insert_uses_given_message_id(world: _World) -> None:
    chat = await world.add_chat()
    mid = uuid.uuid4()
    async with world.sessions() as s:
        repo = MessageRepository(s)
        given = await repo.insert(
            world.scope_a, chat, role=MessageRole.ASSISTANT, content="given", message_id=mid
        )
        generated = await repo.insert(
            world.scope_a, chat, role=MessageRole.ASSISTANT, content="generated"
        )
        await s.commit()
    assert given is not None and generated is not None
    assert given.id == mid
    assert generated.id is not None and generated.id != mid
    assert [(m.id, m.content) for m in await world.read(chat)] == [
        (mid, "given"),
        (generated.id, "generated"),
    ]


@dataclass
class _Api:
    http: httpx.AsyncClient
    settings: Settings


@pytest.fixture
async def api(
    database_url: str, monkeypatch: pytest.MonkeyPatch, world: _World
) -> AsyncIterator[_Api]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    settings = get_settings()
    app = create_app()
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Api(client, settings)
    finally:
        await app.state.db_engine.dispose()


async def test_ac_3_1_02_get_chat_returns_repository_written_messages(
    world: _World, api: _Api
) -> None:
    chat = await world.add_chat()
    originals = _citations()
    async with world.sessions() as s:
        repo = MessageRepository(s)
        await repo.insert(world.scope_a, chat, role=MessageRole.USER, content="question")
        await repo.insert(
            world.scope_a,
            chat,
            role=MessageRole.ASSISTANT,
            content="answer",
            citations=originals,
            rewritten_query="standalone",
            top_score=0.9,
            request_id="req-1",
        )
        await s.commit()
    user = world.users[0]
    token = create_access_token(
        api.settings,
        user_id=user.id,
        organization_id=user.organization_id,
        role=UserRole(user.role),
    )
    resp = await api.http.get(f"/api/v1/chats/{chat}", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    messages: list[dict[str, Any]] = resp.json()["messages"]
    assert [m["content"] for m in messages] == ["question", "answer"]
    assert all(set(m) == MESSAGE_KEYS for m in messages)
    got = messages[1]["citations"]
    assert len(got) == 2
    for sent, back in zip(originals, got, strict=True):
        assert back == {**sent.model_dump(mode="json")}
