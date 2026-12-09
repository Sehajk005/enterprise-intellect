"""Spec 3.2.6 plan tests 18-19 (eval E-18, E-19): built citations stored in a real database."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.models import Base, Chat, Message, Organization, User
from app.models.enums import MessageRole, UserRole
from app.repositories.messages import MessageRepository
from app.repositories.vectors import VectorMatch
from app.schemas.common import Citation
from app.services.citations import CitedAnswer, cite_answer
from app.services.similarity_gate import KB_NOT_FOUND_REPLY

pytestmark = pytest.mark.integration

DOC_A = uuid.UUID("00000000-0000-0000-0000-00000000000a")
DOC_B = uuid.UUID("00000000-0000-0000-0000-00000000000b")
ANSWER = "Up to 8 annual leave days carry forward, to be used by 31 March."


def _match(doc: uuid.UUID, page: int, idx: int, score: float, section: str) -> VectorMatch:
    return VectorMatch(
        doc_id=doc,
        chunk_index=idx,
        score=score,
        doc_version=2,
        filename="HR_Leave_Policy_v2.pdf",
        page=page,
        section=section,
        chunker_version="sa-1",
        embedding_model="m",
        text="fixture chunk text",
    )


@dataclass
class _World:
    sessions: async_sessionmaker[AsyncSession]
    scope: Scope
    chat_id: uuid.UUID

    async def store(self, content: str, result: CitedAnswer) -> list[Message]:
        """Inserts one assistant message, commits, and reads the chat back."""
        async with self.sessions() as s:
            message = await MessageRepository(s).insert(
                self.scope,
                self.chat_id,
                role=MessageRole.ASSISTANT,
                content=content,
                status=result.status,
                citations=result.citations,
            )
            assert message is not None
            await s.commit()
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
        password_hash="not-a-real-hash",  # pragma: allowlist secret
        role="user",
    )
    chat = Chat(
        id=uuid.uuid4(), organization_id=org.id, user_id=user.id, mode="kb", title="Citations"
    )
    async with sessions() as s:
        for obj in (org, user, chat):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _World(sessions, Scope(org.id, user.id, UserRole.USER), chat.id)


# 18 / E-18
async def test_not_found_model_reply_stores_no_citations_AC_3_2_06(world: _World) -> None:
    chunks = [
        _match(DOC_A, 4, 12, 0.82, "4. Carry forward"),
        _match(DOC_A, 5, 14, 0.74, "5. Notice"),
        _match(DOC_B, 1, 0, 0.7, "1. Scope"),
    ]
    result = cite_answer(KB_NOT_FOUND_REPLY, chunks, not_found_text=KB_NOT_FOUND_REPLY)

    [row] = await world.store(KB_NOT_FOUND_REPLY, result)

    assert row.status == "not_found"
    assert row.citations == []


# 19 / E-19
async def test_two_chunks_one_page_store_one_citation_AC_3_2_06(world: _World) -> None:
    chunks = [
        _match(DOC_A, 4, 12, 0.82, "4. Carry forward"),
        _match(DOC_A, 4, 13, 0.74, "4.1 Deadline"),
    ]
    result = cite_answer(ANSWER, chunks, not_found_text=KB_NOT_FOUND_REPLY)

    [row] = await world.store(ANSWER, result)

    assert row.status == "complete"
    assert len(row.citations) == 1
    assert Citation.model_validate(row.citations[0]) == result.citations[0]
