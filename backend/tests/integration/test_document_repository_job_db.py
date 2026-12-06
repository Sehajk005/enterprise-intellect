"""DocumentRepository job methods against a real database (spec 2.4.2, tests R1 to R5)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.documents import DocumentRepository

pytestmark = pytest.mark.integration

HASH = "a" * 64


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User
    admin_b: User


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
async def seeded(sessions: async_sessionmaker[AsyncSession]) -> _Seed:
    org_a = Organization(id=uuid.uuid4(), name="Org A")
    org_b = Organization(id=uuid.uuid4(), name="Org B")

    def _mk(org: Organization, role: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash="x",  # pragma: allowlist secret
            role=role,
        )

    admin, user, admin_b = _mk(org_a, "admin"), _mk(org_a, "user"), _mk(org_b, "admin")
    async with sessions() as s:
        for obj in (org_a, org_b, admin, user, admin_b):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, admin, user, admin_b)


def _scope_a(seed: _Seed) -> Scope:
    return Scope(seed.org_a.id, seed.admin.id, UserRole.ADMIN)


def _scope_b(seed: _Seed) -> Scope:
    return Scope(seed.org_b.id, seed.admin_b.id, UserRole.ADMIN)


async def _doc(
    sessions: async_sessionmaker[AsyncSession],
    scope: Scope,
    doc_scope: DocScope = DocScope.KB,
) -> uuid.UUID:
    async with sessions() as s:
        row = await DocumentRepository(s).create_pending(
            scope,
            doc_scope=doc_scope,
            filename="Leave.txt",
            mime_type="text/plain",
            size_bytes=12,
            content_hash=HASH,
            raw_path=uuid.uuid4().hex,
            category=None,
            effective_date=None,
        )
        await s.commit()
        return row.id


async def _set_status(
    sessions: async_sessionmaker[AsyncSession], doc_id: uuid.UUID, status: str
) -> None:
    async with sessions() as s:
        await s.execute(update(Document).where(Document.id == doc_id).values(status=status))
        await s.commit()


async def _row(sessions: async_sessionmaker[AsyncSession], doc_id: uuid.UUID) -> Document:
    async with sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()


async def test_get_job_owner_rebuilds_scope_from_row(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    kb = await _doc(sessions, _scope_a(seeded))
    personal = await _doc(
        sessions, Scope(seeded.org_a.id, seeded.user.id, UserRole.USER), DocScope.PERSONAL
    )
    async with sessions() as s:
        repo = DocumentRepository(s)
        owner_kb = await repo.get_job_owner(kb)
        owner_personal = await repo.get_job_owner(personal)
        unknown = await repo.get_job_owner(uuid.uuid4())
    assert owner_kb is not None and owner_personal is not None
    assert tuple(owner_kb) == (seeded.org_a.id, seeded.admin.id, UserRole.ADMIN)
    assert tuple(owner_personal) == (seeded.org_a.id, seeded.user.id, UserRole.USER)
    assert unknown is None


async def test_mark_processing_only_from_pending_and_only_in_scope(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    doc_id = await _doc(sessions, _scope_a(seeded))
    async with sessions() as s:
        assert await DocumentRepository(s).mark_processing(_scope_b(seeded), doc_id) is None
        await s.commit()
    assert (await _row(sessions, doc_id)).status == "pending"

    async with sessions() as s:
        got = await DocumentRepository(s).mark_processing(_scope_a(seeded), doc_id)
        assert got is not None
        assert got.status == "processing"
        assert got.raw_path and got.mime_type == "text/plain"
        await s.commit()
    assert (await _row(sessions, doc_id)).status == "processing"

    async with sessions() as s:
        assert await DocumentRepository(s).mark_processing(_scope_a(seeded), doc_id) is None
        await s.commit()

    deleting = await _doc(sessions, _scope_a(seeded))
    await _set_status(sessions, deleting, "deleting")
    async with sessions() as s:
        assert await DocumentRepository(s).mark_processing(_scope_a(seeded), deleting) is None
        await s.commit()
    assert (await _row(sessions, deleting)).status == "deleting"


async def test_record_extracted_text_only_while_processing(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope = _scope_a(seeded)
    doc_id = await _doc(sessions, scope)
    kw = {"text_path": "f" * 32, "page_count": 4, "token_count": 99}

    async def attempt(sc: Scope) -> bool:
        async with sessions() as s:
            ok = await DocumentRepository(s).record_extracted_text(sc, doc_id, **kw)  # type: ignore[arg-type]
            await s.commit()
            return ok

    assert await attempt(scope) is False  # pending
    await _set_status(sessions, doc_id, "deleting")
    assert await attempt(scope) is False
    await _set_status(sessions, doc_id, "processing")
    assert await attempt(_scope_b(seeded)) is False
    row = await _row(sessions, doc_id)
    assert (row.text_path, row.page_count, row.token_count) == (None, None, None)
    assert await attempt(scope) is True
    row = await _row(sessions, doc_id)
    assert (row.text_path, row.page_count, row.token_count) == ("f" * 32, 4, 99)


async def test_mark_ready_sets_four_values_only_from_processing(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope = _scope_a(seeded)
    doc_id = await _doc(sessions, scope)

    async def attempt(sc: Scope) -> bool:
        async with sessions() as s:
            ok = await DocumentRepository(s).mark_ready(
                sc,
                doc_id,
                chunker_version="sa-1",
                embedding_model="gemini-embedding-2",
                embedding_dim=3072,
                chunk_count=7,
            )
            await s.commit()
            return ok

    assert await attempt(scope) is False  # pending
    await _set_status(sessions, doc_id, "deleting")
    assert await attempt(scope) is False
    await _set_status(sessions, doc_id, "processing")
    assert await attempt(_scope_b(seeded)) is False
    assert (await _row(sessions, doc_id)).status == "processing"
    assert await attempt(scope) is True
    row = await _row(sessions, doc_id)
    assert row.status == "ready"
    assert row.chunker_version == "sa-1"
    assert row.embedding_model == "gemini-embedding-2"
    assert row.embedding_dim == 3072
    assert row.chunk_count == 7
    assert row.error_message is None
    assert row.superseded_by is None


async def test_is_processing_reflects_status_and_scope(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope = _scope_a(seeded)
    doc_id = await _doc(sessions, scope)

    async def check(sc: Scope, did: uuid.UUID) -> bool:
        async with sessions() as s:
            return await DocumentRepository(s).is_processing(sc, did)

    assert await check(scope, doc_id) is False  # pending
    await _set_status(sessions, doc_id, "processing")
    assert await check(scope, doc_id) is True
    assert await check(_scope_b(seeded), doc_id) is False
    assert await check(scope, uuid.uuid4()) is False
    await _set_status(sessions, doc_id, "deleting")
    assert await check(scope, doc_id) is False


async def test_job_state_methods_hide_personal_docs_from_other_users(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    owner = Scope(seeded.org_a.id, seeded.user.id, UserRole.USER)
    other = Scope(seeded.org_a.id, seeded.admin.id, UserRole.ADMIN)  # same org, not the owner
    doc_id = await _doc(sessions, owner, DocScope.PERSONAL)
    async with sessions() as s:
        assert await DocumentRepository(s).mark_processing(other, doc_id) is None
        await s.commit()
    await _set_status(sessions, doc_id, "processing")
    async with sessions() as s:
        repo = DocumentRepository(s)
        assert await repo.is_processing(other, doc_id) is False
        assert await repo.is_processing(other, doc_id, lock=True) is False
        assert (
            await repo.mark_ready(
                other,
                doc_id,
                chunker_version="v",
                embedding_model="m",
                embedding_dim=3072,
                chunk_count=1,
            )
            is False
        )
        await s.commit()
    row = await _row(sessions, doc_id)
    assert row.status == "processing" and row.chunk_count is None


async def test_is_processing_lock_blocks_a_concurrent_status_update(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope = _scope_a(seeded)
    doc_id = await _doc(sessions, scope)
    await _set_status(sessions, doc_id, "processing")
    async with sessions() as holder:
        assert await DocumentRepository(holder).is_processing(scope, doc_id, lock=True)
        async with sessions() as other:
            await other.execute(text("SET LOCAL lock_timeout = '200ms'"))
            with pytest.raises(DBAPIError):  # LockNotAvailable while the batch is open
                await other.execute(
                    update(Document).where(Document.id == doc_id).values(status="deleting")
                )
        await holder.commit()


# -- spec 2.4.3: mark_failed -------------------------------------------------------------------
async def test_mark_failed_only_from_processing_and_only_in_scope(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope = _scope_a(seeded)
    kb = await _doc(sessions, scope)

    async def attempt(sc: Scope, did: uuid.UUID) -> bool:
        async with sessions() as s:
            ok = await DocumentRepository(s).mark_failed(sc, did, error_message="m")
            await s.commit()
            return ok

    for status in ("pending", "ready", "deleting"):
        await _set_status(sessions, kb, status)
        assert await attempt(scope, kb) is False
        row = await _row(sessions, kb)
        assert row.status == status and row.error_message is None

    await _set_status(sessions, kb, "processing")
    assert await attempt(_scope_b(seeded), kb) is False
    assert (await _row(sessions, kb)).status == "processing"

    owner = Scope(seeded.org_a.id, seeded.user.id, UserRole.USER)
    personal = await _doc(sessions, owner, DocScope.PERSONAL)
    await _set_status(sessions, personal, "processing")
    assert await attempt(scope, personal) is False  # org admin, not the owner
    assert (await _row(sessions, personal)).status == "processing"
    assert await attempt(owner, personal) is True
    assert (await _row(sessions, personal)).status == "failed"

    async with sessions() as s:
        await s.execute(
            update(Document)
            .where(Document.id == kb)
            .values(text_path="t" * 32, chunker_version="sa-1", chunk_count=None)
        )
        await s.commit()
    assert await attempt(scope, kb) is True
    row = await _row(sessions, kb)
    assert row.status == "failed" and row.error_message == "m"
    assert row.text_path == "t" * 32 and row.chunker_version == "sa-1"
    assert row.chunk_count is None
