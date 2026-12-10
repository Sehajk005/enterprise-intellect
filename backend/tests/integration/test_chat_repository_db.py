"""ChatRepository and MessageRepository against a real database (spec 3.1.1, plan tests 12-16)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.errors import NotFoundError
from app.core.scope import Scope
from app.core.security import hash_password
from app.models import Base, Chat, Message, Organization, User
from app.models.enums import ChatMode, UserRole
from app.repositories.chats import ChatRepository
from app.repositories.messages import MessageRepository

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


@dataclass
class _World:
    sessions: async_sessionmaker[AsyncSession]
    scope_a: Scope
    scope_b: Scope
    scope_c: Scope

    async def add_chat(
        self, mode: str = "kb", title: str = "Mine", minutes: int = 0, owner: Scope | None = None
    ) -> uuid.UUID:
        owner = owner or self.scope_a
        chat = Chat(
            organization_id=owner.organization_id,
            user_id=owner.user_id,
            mode=mode,
            title=title,
            updated_at=T0 + timedelta(minutes=minutes),
        )
        async with self.sessions() as s:
            s.add(chat)
            await s.commit()
        return chat.id

    async def add_msg(self, chat_id: uuid.UUID, minutes: int = 0, content: str = "m") -> uuid.UUID:
        msg = Message(
            chat_id=chat_id,
            organization_id=self.scope_a.organization_id,
            role="user",
            content=content,
            created_at=T0 + timedelta(minutes=minutes),
        )
        async with self.sessions() as s:
            s.add(msg)
            await s.commit()
        return msg.id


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
            password_hash=hash_password("correct-horse-battery"),  # pragma: allowlist secret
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
    return _World(sessions, a, b, c)


async def test_iso_03_chat_repository_is_owner_scoped(world: _World) -> None:
    """FR-3.1-04, EV-03."""
    chat_id = await world.add_chat(title="Original", minutes=5)
    await world.add_msg(chat_id)
    async with world.sessions() as s:
        repo = ChatRepository(s)
        for scope in (world.scope_b, world.scope_c):
            assert await repo.get(scope, chat_id) is None
            with pytest.raises(NotFoundError):
                await repo.get_or_raise(scope, chat_id)
            assert await repo.list_all(scope) == []
            assert await repo.get_summary(scope, chat_id) is None
            assert await repo.list_summaries(scope, mode=ChatMode.KB, limit=100) == []
            assert await repo.rename(scope, chat_id, "Hacked") is None
            assert await repo.delete(scope, chat_id) is False
        await s.commit()
    async with world.sessions() as s:
        row = (await s.execute(select(Chat).where(Chat.id == chat_id))).scalar_one()
        assert (row.title, row.updated_at) == ("Original", T0 + timedelta(minutes=5))
        count = await s.scalar(select(func.count()).select_from(Message))
        assert count == 1


async def test_sidebar_list_uses_index(world: _World) -> None:
    """NFR-3.1-02."""
    for i in range(20):
        await world.add_chat("kb" if i % 2 else "upload", minutes=i)
    async with world.sessions() as s:
        repo = ChatRepository(s)
        stmt = repo.list_statement(world.scope_a, mode=ChatMode.KB, limit=100)
        sql = str(
            stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
        )
        await s.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(r[0] for r in (await s.execute(text("EXPLAIN " + sql))).all())
        assert "ix_chats_sidebar" in plan


async def test_rename_keeps_mode_and_updated_at(world: _World) -> None:
    chat_id = await world.add_chat(mode="upload", title="Old", minutes=7)
    async with world.sessions() as s:
        row = await ChatRepository(s).rename(world.scope_a, chat_id, "New")
        await s.commit()
    assert row is not None
    assert row.chat.title == "New"
    assert row.chat.mode == "upload"
    assert row.chat.updated_at == T0 + timedelta(minutes=7)
    async with world.sessions() as s:
        stored = (await s.execute(select(Chat).where(Chat.id == chat_id))).scalar_one()
        assert stored.updated_at == T0 + timedelta(minutes=7)


async def test_delete_cascades_messages(world: _World) -> None:
    """FR-3.1-03, D8."""
    x, y = await world.add_chat(), await world.add_chat()
    for i in range(3):
        await world.add_msg(x, i)
    await world.add_msg(y)
    async with world.sessions() as s:
        assert await ChatRepository(s).delete(world.scope_a, x) is True
        await s.commit()
    async with world.sessions() as s:
        assert (
            await s.scalar(select(func.count()).select_from(Message).where(Message.chat_id == x))
            == 0
        )
        assert (
            await s.scalar(select(func.count()).select_from(Message).where(Message.chat_id == y))
            == 1
        )
    async with world.sessions() as s:
        s.add(
            Message(
                chat_id=x, organization_id=world.scope_a.organization_id, role="user", content="z"
            )
        )
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_iso_03_list_for_chat_ordered_and_owner_scoped(world: _World) -> None:
    """EV-04, EV-18 (repository level)."""
    chat = await world.add_chat()
    other = await world.add_chat()
    ids = {m: await world.add_msg(chat, m, f"c{m}") for m in (2, 0, 1)}
    await world.add_msg(other, 0)
    async with world.sessions() as s:
        repo = MessageRepository(s)
        got = await repo.list_for_chat(world.scope_a, chat)
        assert [m.id for m in got] == [ids[0], ids[1], ids[2]]
        assert await repo.list_for_chat(world.scope_b, chat) == []
        assert await repo.list_for_chat(world.scope_c, chat) == []


async def test_iso_03_message_repository_inherited_helpers_owner_scoped(world: _World) -> None:
    """EV-05 (Q4 = override): inherited helpers filter by chat owner."""
    chat = await world.add_chat()
    m1, _m2 = await world.add_msg(chat, 0), await world.add_msg(chat, 1)
    async with world.sessions() as s:
        repo = MessageRepository(s)
        for scope in (world.scope_b, world.scope_c):
            assert await repo.get(scope, m1) is None
            assert await repo.list_all(scope) == []
            assert await repo.delete(scope, m1) is False
        assert (await repo.get(world.scope_a, m1)) is not None
        assert len(await repo.list_all(world.scope_a)) == 2
        await s.commit()
    async with world.sessions() as s:
        assert await s.scalar(select(func.count()).select_from(Message)) == 2
