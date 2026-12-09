"""History window over Postgres (spec 3.2.7, plan tests 17-21, eval E-17..E-21 and E-25)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.core.security import hash_password
from app.core.usage import UsageEvent
from app.models import Base, Chat, Message, Organization, User
from app.models.enums import MessageRole, MessageStatus, UserRole
from app.prompts.common import HistoryTurn
from app.repositories.messages import MessageRepository
from app.services.history import TRUNCATION_MARKER, HistoryWindow
from app.services.query_rewrite import QueryRewriter
from app.services.similarity_gate import KB_NOT_FOUND_REPLY
from tests.fakes import FakeLLMProvider

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret


class _Recorder:
    async def record(self, event: UsageEvent) -> None:
        return None


@dataclass
class _World:
    sessions: async_sessionmaker[AsyncSession]
    scope_a: Scope
    scope_b: Scope  # same org, another user
    scope_admin: Scope  # same org, admin role
    scope_c: Scope  # another org
    chat_id: uuid.UUID  # user A's chat 1
    other_chat_id: uuid.UUID  # user A's chat 2

    async def insert(
        self,
        role: MessageRole,
        content: str,
        *,
        status: MessageStatus = MessageStatus.COMPLETE,
        chat_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        async with self.sessions() as s:
            msg = await MessageRepository(s).insert(
                self.scope_a, chat_id or self.chat_id, role=role, content=content, status=status
            )
            assert msg is not None
            await s.commit()
            return msg.id

    async def load(
        self,
        scope: Scope,
        *,
        exclude_message_id: uuid.UUID | None = None,
    ) -> list[HistoryTurn]:
        async with self.sessions() as s:
            window = HistoryWindow(MessageRepository(s), max_messages=6, max_tokens=3000)
            return await window.load(scope, self.chat_id, exclude_message_id=exclude_message_id)

    async def read(self) -> list[Message]:
        async with self.sessions() as s:
            return await MessageRepository(s).list_for_chat(self.scope_a, self.chat_id)


@pytest.fixture
async def schema(db_engine: AsyncEngine) -> AsyncIterator[None]:
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield
    finally:
        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


def _user(org: Organization, role: UserRole) -> User:
    return User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash=hash_password(PW),
        role=role.value,
    )


@pytest.fixture
async def world(db_engine: AsyncEngine, schema: None) -> _World:
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    org1 = Organization(id=uuid.uuid4(), name="O1")
    org2 = Organization(id=uuid.uuid4(), name="O2")
    user_a = _user(org1, UserRole.USER)
    user_b = _user(org1, UserRole.USER)
    admin = _user(org1, UserRole.ADMIN)
    user_c = _user(org2, UserRole.USER)
    chat1 = Chat(organization_id=org1.id, user_id=user_a.id, mode="kb", title="One")
    chat2 = Chat(organization_id=org1.id, user_id=user_a.id, mode="kb", title="Two")
    async with sessions() as s:
        for obj in (org1, org2, user_a, user_b, admin, user_c, chat1, chat2):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _World(
        sessions,
        Scope(org1.id, user_a.id, UserRole.USER),
        Scope(org1.id, user_b.id, UserRole.USER),
        Scope(org1.id, admin.id, UserRole.ADMIN),
        Scope(org2.id, user_c.id, UserRole.USER),
        chat1.id,
        chat2.id,
    )


async def test_thirty_message_chat_loads_only_the_last_6_AC_3_2_07(world: _World) -> None:
    for i in range(30):
        role = MessageRole.USER if i % 2 == 0 else MessageRole.ASSISTANT
        await world.insert(role, f"m{i:02d}| text")

    result = await world.load(world.scope_a)

    assert [t.content for t in result] == [f"m{i:02d}| text" for i in range(24, 30)]
    assert [t.role.value for t in result] == [m.role for m in (await world.read())[24:]]


async def test_very_long_stored_message_is_truncated_not_dropped_AC_3_2_07(
    world: _World,
) -> None:
    first, last = "a" * 40, "b" * 40
    await world.insert(MessageRole.USER, first)
    await world.insert(MessageRole.ASSISTANT, "L" * 100_000)
    await world.insert(MessageRole.USER, last)

    result = await world.load(world.scope_a)

    assert result == [
        HistoryTurn(MessageRole.USER, first),
        HistoryTurn(MessageRole.ASSISTANT, "L" * 11_920 + TRUNCATION_MARKER),
        HistoryTurn(MessageRole.USER, last),
    ]
    assert (await world.read())[1].content == "L" * 100_000


async def test_history_is_scoped_to_the_callers_own_chat(world: _World) -> None:
    await world.insert(MessageRole.USER, "chat1-question")
    await world.insert(MessageRole.USER, "chat2-question", chat_id=world.other_chat_id)
    await world.insert(MessageRole.ASSISTANT, "chat1-answer")
    await world.insert(MessageRole.ASSISTANT, "chat2-answer", chat_id=world.other_chat_id)

    own = await world.load(world.scope_a)

    assert [t.content for t in own] == ["chat1-question", "chat1-answer"]
    assert await world.load(world.scope_b) == []
    assert await world.load(world.scope_admin) == []
    assert await world.load(world.scope_c) == []


async def test_current_message_excluded_and_not_found_turns_kept(world: _World) -> None:
    await world.insert(MessageRole.USER, "u1")
    await world.insert(MessageRole.ASSISTANT, KB_NOT_FOUND_REPLY, status=MessageStatus.NOT_FOUND)
    current = await world.insert(MessageRole.USER, "u2")

    result = await world.load(world.scope_a, exclude_message_id=current)

    assert result == [
        HistoryTurn(MessageRole.USER, "u1"),
        HistoryTurn(MessageRole.ASSISTANT, KB_NOT_FOUND_REPLY),
    ]


async def test_first_message_has_no_history_so_rewrite_is_skipped(world: _World) -> None:
    question = "How many casual leave days do employees get?"
    current = await world.insert(MessageRole.USER, question)
    fake = FakeLLMProvider()

    history = await world.load(world.scope_a, exclude_message_id=current)
    result = await QueryRewriter(fake, history_messages=6).rewrite(
        question, history, usage=_Recorder()
    )

    assert history == []
    assert result.outcome == "skipped"
    assert fake.calls == []


async def test_error_status_turns_are_kept_E_25(world: _World) -> None:
    await world.insert(MessageRole.USER, "u1")
    await world.insert(MessageRole.ASSISTANT, "partial text", status=MessageStatus.ERROR)
    current = await world.insert(MessageRole.USER, "u2")

    result = await world.load(world.scope_a, exclude_message_id=current)

    assert result == [
        HistoryTurn(MessageRole.USER, "u1"),
        HistoryTurn(MessageRole.ASSISTANT, "partial text"),
    ]
