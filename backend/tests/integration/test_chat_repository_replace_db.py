"""ChatRepository Replace methods against a real database (spec 4.1.2, docker compose up -d db)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.models import Base, Chat, Document, Organization, User
from app.models.enums import DocScope, MessageRole, UserRole
from app.repositories.base import ScopeMismatchError
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.messages import MessageRepository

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


async def _doc(
    s: AsyncSession,
    scope: Scope,
    doc_scope: DocScope = DocScope.PERSONAL,
    *,
    group: uuid.UUID | None = None,
    version: int = 1,
) -> Document:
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
        version_group_id=group,
        version=version,
    )


async def _chat_doc_ids(sessions: async_sessionmaker[AsyncSession]) -> dict[uuid.UUID, Any]:
    async with sessions() as s:
        return {c.id: c.document_id for c in (await s.execute(select(Chat))).scalars()}


async def test_find_upload_chat_for_group_finds_chat_on_any_version(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    async with sessions() as s:
        v1 = await _doc(s, seed.u)
        v2 = await _doc(s, seed.u, group=v1.version_group_id, version=2)
        chat = await ChatRepository(s).create_upload(seed.u, document_id=v1.id)
        await s.commit()
    async with sessions() as s:
        found = await ChatRepository(s).find_upload_chat_for_group(
            seed.u, version_group_id=v1.version_group_id
        )
        assert found is not None and found.id == chat.id
    async with sessions() as s:
        row = await s.get(Chat, chat.id)
        assert row is not None
        row.document_id = v2.id
        await s.commit()
    async with sessions() as s:
        found = await ChatRepository(s).find_upload_chat_for_group(
            seed.u, version_group_id=v1.version_group_id
        )
        assert found is not None and found.id == chat.id


async def test_find_upload_chat_for_group_is_owner_scoped(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    async with sessions() as s:
        dv = await _doc(s, seed.v)
        await ChatRepository(s).create_upload(seed.v, document_id=dv.id)
        dw = await _doc(s, seed.w)
        await ChatRepository(s).create_upload(seed.w, document_id=dw.id)
        dk = await _doc(s, seed.admin, DocScope.KB)
        await s.commit()
    async with sessions() as s:
        repo = ChatRepository(s)
        for group in (dv.version_group_id, dw.version_group_id, dk.version_group_id):
            assert await repo.find_upload_chat_for_group(seed.u, version_group_id=group) is None


async def test_fr_4_1_04_repoint_moves_owned_chat_keeps_title_messages_and_updated_at(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    async with sessions() as s:
        v1 = await _doc(s, seed.u)
        v2 = await _doc(s, seed.u, group=v1.version_group_id, version=2)
        chat = await ChatRepository(s).create_upload(seed.u, document_id=v1.id)
        await ChatRepository(s).rename(seed.u, chat.id, "Brief chat")
        msgs = MessageRepository(s)
        await msgs.insert(seed.u, chat.id, role=MessageRole.USER, content="hi")
        await msgs.insert(seed.u, chat.id, role=MessageRole.ASSISTANT, content="hello")
        await s.commit()
    async with sessions() as s:
        before = await s.get(Chat, chat.id)
        assert before is not None
        stamp = before.updated_at
        before_ids = [m.id for m in await MessageRepository(s).list_for_chat(seed.u, chat.id)]
    async with sessions() as s:
        moved = await ChatRepository(s).repoint_upload_chats(
            seed.u, from_document_ids=[v1.id], to_document_id=v2.id
        )
        await s.commit()
    assert moved == 1
    async with sessions() as s:
        after = await s.get(Chat, chat.id)
        assert after is not None
        assert after.document_id == v2.id
        assert (after.title, after.updated_at) == ("Brief chat", stamp)
        after_ids = [m.id for m in await MessageRepository(s).list_for_chat(seed.u, chat.id)]
    assert len(before_ids) == 2 and after_ids == before_ids


async def test_repoint_never_touches_other_users_chats(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    async with sessions() as s:
        dv = await _doc(s, seed.v)
        vchat = await ChatRepository(s).create_upload(seed.v, document_id=dv.id)
        v1 = await _doc(s, seed.u)
        v2 = await _doc(s, seed.u, group=v1.version_group_id, version=2)
        await ChatRepository(s).create_upload(seed.u, document_id=v1.id)
        await s.commit()
    async with sessions() as s:
        moved = await ChatRepository(s).repoint_upload_chats(
            seed.u, from_document_ids=[v1.id, dv.id], to_document_id=v2.id
        )
        await s.commit()
    assert moved == 1
    assert (await _chat_doc_ids(sessions))[vchat.id] == dv.id


async def test_repoint_refuses_target_not_callers_personal_doc(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    async with sessions() as s:
        v1 = await _doc(s, seed.u)
        chat = await ChatRepository(s).create_upload(seed.u, document_id=v1.id)
        dv = await _doc(s, seed.v)
        dk = await _doc(s, seed.admin, DocScope.KB)
        other = await _doc(s, seed.u)
        await s.commit()
    for target in (dv.id, dk.id):
        async with sessions() as s:
            with pytest.raises(ScopeMismatchError):
                await ChatRepository(s).repoint_upload_chats(
                    seed.u, from_document_ids=[v1.id], to_document_id=target
                )
            await s.rollback()
        assert (await _chat_doc_ids(sessions))[chat.id] == v1.id
    async with sessions() as s:
        moved = await ChatRepository(s).repoint_upload_chats(
            seed.u, from_document_ids=[v1.id], to_document_id=other.id
        )
        await s.commit()
    assert moved == 0
    assert (await _chat_doc_ids(sessions))[chat.id] == v1.id


async def test_new_chat_methods_require_scope(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    async with sessions() as s:
        v1 = await _doc(s, seed.u)
        chat = await ChatRepository(s).create_upload(seed.u, document_id=v1.id)
        await s.commit()
    bad = cast(Any, object())
    async with sessions() as s:
        repo = ChatRepository(s)
        with pytest.raises(TypeError):
            await repo.find_upload_chat_for_group(bad, version_group_id=uuid.uuid4())
        with pytest.raises(TypeError):
            await repo.repoint_upload_chats(
                bad, from_document_ids=[v1.id], to_document_id=uuid.uuid4()
            )
    assert (await _chat_doc_ids(sessions))[chat.id] == v1.id
