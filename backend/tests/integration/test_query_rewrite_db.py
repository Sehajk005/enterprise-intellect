"""Rewritten query stored on the assistant row (spec 3.2.2, plan tests 18-19)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.core.security import hash_password
from app.core.usage import UsageEvent
from app.models import Base, Chat, Message, Organization, User
from app.models.enums import MessageRole, UserRole
from app.prompts.common import HistoryTurn
from app.repositories.messages import MessageRepository
from app.services.query_rewrite import QueryRewriter
from tests.fakes import FakeLLMProvider

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
REWRITTEN = "How many casual leave days do contractors get?"


class _Recorder:
    async def record(self, event: UsageEvent) -> None:
        return None


@dataclass
class _World:
    sessions: async_sessionmaker[AsyncSession]
    scope: Scope
    chat_id: uuid.UUID

    async def insert(
        self, role: MessageRole, content: str, rewritten_query: str | None = None
    ) -> None:
        async with self.sessions() as s:
            msg = await MessageRepository(s).insert(
                self.scope,
                self.chat_id,
                role=role,
                content=content,
                rewritten_query=rewritten_query,
            )
            assert msg is not None
            await s.commit()

    async def read(self) -> list[Message]:
        async with self.sessions() as s:
            return await MessageRepository(s).list_for_chat(self.scope, self.chat_id)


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
    org = Organization(id=uuid.uuid4(), name="O1")
    user = User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash=hash_password(PW),
        role="user",
    )
    chat = Chat(organization_id=org.id, user_id=user.id, mode="kb", title="Mine")
    async with sessions() as s:
        for obj in (org, user, chat):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _World(sessions, Scope(org.id, user.id, UserRole.USER), chat.id)


def _earlier_turns(rows: list[Message]) -> list[HistoryTurn]:
    return [HistoryTurn(MessageRole(m.role), m.content) for m in rows[:-1]]


async def test_follow_up_rewritten_query_stored_on_assistant_message_AC_3_2_02(
    world: _World,
) -> None:
    await world.insert(MessageRole.USER, "How many casual leave days do employees get?")
    await world.insert(MessageRole.ASSISTANT, "Employees get 14 days of casual leave per year.")
    await world.insert(MessageRole.USER, "And for contractors?")
    fake = FakeLLMProvider()
    fake.script(REWRITTEN)
    turns = _earlier_turns(await world.read())
    result = await QueryRewriter(fake, history_messages=6).rewrite(
        "And for contractors?", turns, usage=_Recorder()
    )
    await world.insert(
        MessageRole.ASSISTANT, "Contractors get 6 days.", rewritten_query=result.rewritten_query
    )
    assert len(fake.calls) == 1
    user = fake.calls[0].user
    assert user.index("User: How many casual leave days do employees get?") < user.index(
        "Assistant: Employees get 14 days"
    )
    assert user.count("And for contractors?") == 1
    assert user.endswith("Last question: And for contractors?")
    rows = await world.read()
    assert [m.role for m in rows] == ["user", "assistant", "user", "assistant"]
    assert rows[-1].rewritten_query == REWRITTEN
    assert all(m.rewritten_query is None for m in rows[:-1])


async def test_first_message_stores_no_rewritten_query_AC_3_2_02(world: _World) -> None:
    q = "How many casual leave days do employees get?"
    await world.insert(MessageRole.USER, q)
    fake = FakeLLMProvider()
    result = await QueryRewriter(fake, history_messages=6).rewrite(
        q, _earlier_turns(await world.read()), usage=_Recorder()
    )
    await world.insert(
        MessageRole.ASSISTANT, "Employees get 14 days.", rewritten_query=result.rewritten_query
    )
    assert fake.calls == []
    assert (await world.read())[-1].rewritten_query is None
