"""ChatRepository.create_upload against a real database (spec 4.1.1, docker compose up -d db)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, cast

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.models import Base, Chat, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.base import ScopeMismatchError
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository

pytestmark = pytest.mark.integration


@dataclass
class _Seed:
    org_a: uuid.UUID
    org_b: uuid.UUID
    u: Scope
    v: Scope
    admin: Scope
    w: Scope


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
def sessions(db_engine: AsyncEngine, schema: None) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest.fixture
async def seed(sessions: async_sessionmaker[AsyncSession]) -> _Seed:
    org_a, org_b = Organization(id=uuid.uuid4(), name="A"), Organization(id=uuid.uuid4(), name="B")

    def mk(org: Organization, role: UserRole) -> tuple[User, Scope]:
        user = User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash="x",  # pragma: allowlist secret
            role=role.value,
        )
        return user, Scope(org.id, user.id, role)

    (u, su), (v, sv), (ad, sad), (w, sw) = (
        mk(org_a, UserRole.USER),
        mk(org_a, UserRole.USER),
        mk(org_a, UserRole.ADMIN),
        mk(org_b, UserRole.USER),
    )
    async with sessions() as s:
        for obj in (org_a, org_b, u, v, ad, w):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a.id, org_b.id, su, sv, sad, sw)


async def _doc(s: AsyncSession, scope: Scope, doc_scope: DocScope) -> Document:
    return await DocumentRepository(s).create_pending(
        scope,
        doc_scope=doc_scope,
        filename=f"{uuid.uuid4().hex}.txt",
        mime_type="text/plain",
        size_bytes=3,
        content_hash=uuid.uuid4().hex,
        raw_path="raw",
        category="HR" if doc_scope is DocScope.KB else None,
        effective_date=None,
    )


async def _chat_count(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as s:
        return int(await s.scalar(select(func.count()).select_from(Chat)) or 0)


async def test_create_upload_inserts_owned_upload_chat(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    async with sessions() as s:
        doc = await _doc(s, seed.u, DocScope.PERSONAL)
        await ChatRepository(s).create_upload(seed.u, document_id=doc.id)
        await s.commit()
    async with sessions() as s:
        chats = list((await s.execute(select(Chat))).scalars())
    assert len(chats) == 1
    chat = chats[0]
    assert (chat.mode, chat.user_id, chat.organization_id) == ("upload", seed.u.user_id, seed.org_a)
    assert (chat.title, chat.document_id) == ("New chat", doc.id)


@pytest.mark.parametrize("case", ["other_user", "kb", "other_org"])
async def test_create_upload_refuses_foreign_documents(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed, case: str
) -> None:
    async with sessions() as s:
        if case == "other_user":
            doc = await _doc(s, seed.v, DocScope.PERSONAL)
            caller = seed.u
        elif case == "kb":
            doc = await _doc(s, seed.admin, DocScope.KB)
            caller = seed.admin
        else:
            doc = await _doc(s, seed.w, DocScope.PERSONAL)
            caller = seed.u
        await s.commit()
    async with sessions() as s:
        with pytest.raises(ScopeMismatchError):
            await ChatRepository(s).create_upload(caller, document_id=doc.id)
        await s.rollback()
    assert await _chat_count(sessions) == 0


async def test_create_upload_requires_scope(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    async with sessions() as s:
        with pytest.raises(TypeError):
            await ChatRepository(s).create_upload(cast(Any, object()), document_id=uuid.uuid4())
    assert await _chat_count(sessions) == 0
