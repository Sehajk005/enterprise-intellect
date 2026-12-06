"""DocumentRepository.get_for_update / reset_for_retry on a real database (spec 2.4.7, R1-R4)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.core.security import hash_password
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.documents import DocumentRepository

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
FAILED_FIELDS = {
    "error_message": "old error",
    "text_path": "old-text-key",
    "page_count": 3,
    "token_count": 99,
}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User
    user_v: User
    admin_b: User

    @property
    def scope_admin(self) -> Scope:
        return Scope(self.org_a.id, self.admin.id, UserRole.ADMIN)

    @property
    def scope_user(self) -> Scope:
        return Scope(self.org_a.id, self.user.id, UserRole.USER)

    @property
    def scope_v(self) -> Scope:
        return Scope(self.org_a.id, self.user_v.id, UserRole.USER)

    @property
    def scope_admin_b(self) -> Scope:
        return Scope(self.org_b.id, self.admin_b.id, UserRole.ADMIN)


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
    org_a = Organization(id=uuid.uuid4(), name="Org A")
    org_b = Organization(id=uuid.uuid4(), name="Org B")

    def _mk(org: Organization, role: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role=role,
        )

    admin, user, user_v, admin_b = (
        _mk(org_a, "admin"),
        _mk(org_a, "user"),
        _mk(org_a, "user"),
        _mk(org_b, "admin"),
    )
    async with sessions() as s:
        for obj in (org_a, org_b, admin, user, user_v, admin_b):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, admin, user, user_v, admin_b)


async def _insert(
    sessions: async_sessionmaker[AsyncSession],
    scope: Scope,
    doc_scope: DocScope,
    *,
    status: str,
    name: str = "Policy.pdf",
) -> uuid.UUID:
    async with sessions() as s:
        row = await DocumentRepository(s).create_pending(
            scope,
            doc_scope=doc_scope,
            filename=name,
            mime_type="text/plain",
            size_bytes=5,
            content_hash=uuid.uuid4().hex * 2,
            raw_path="raw-key",
            category="HR" if doc_scope is DocScope.KB else None,
            effective_date=None,
        )
        values: dict[str, object] = {"status": status}
        if status == "failed":
            values.update(FAILED_FIELDS)
        await s.execute(update(Document).where(Document.id == row.id).values(**values))
        await s.commit()
        return row.id


async def _read(sessions: async_sessionmaker[AsyncSession], doc_id: uuid.UUID) -> Document:
    async with sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()


def _columns(row: Document) -> dict[str, object]:
    return {c.name: getattr(row, c.name) for c in Document.__table__.columns}


async def test_get_for_update_respects_range(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    kb_id = await _insert(sessions, seed.scope_admin, DocScope.KB, status="failed")
    mine_id = await _insert(sessions, seed.scope_user, DocScope.PERSONAL, status="failed")
    async with sessions() as s:
        repo = DocumentRepository(s)
        found = await repo.get_for_update(seed.scope_admin, doc_scope=DocScope.KB, doc_id=kb_id)
        assert found is not None and found.id == kb_id
        assert (
            await repo.get_for_update(seed.scope_admin_b, doc_scope=DocScope.KB, doc_id=kb_id)
            is None
        )
        assert (
            await repo.get_for_update(seed.scope_admin, doc_scope=DocScope.PERSONAL, doc_id=kb_id)
            is None
        )
        mine = await repo.get_for_update(
            seed.scope_user, doc_scope=DocScope.PERSONAL, doc_id=mine_id
        )
        assert mine is not None and mine.id == mine_id
        assert (
            await repo.get_for_update(seed.scope_v, doc_scope=DocScope.PERSONAL, doc_id=mine_id)
            is None
        )
        assert (
            await repo.get_for_update(seed.scope_user, doc_scope=DocScope.KB, doc_id=mine_id)
            is None
        )


async def test_reset_for_retry_failed_to_pending_clears_old_fields(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    doc_id = await _insert(sessions, seed.scope_admin, DocScope.KB, status="failed")
    before = await _read(sessions, doc_id)
    assert before.error_message == "old error" and before.text_path == "old-text-key"
    async with sessions() as s:
        repo = DocumentRepository(s)
        loaded = await repo.get_for_update(seed.scope_admin, doc_scope=DocScope.KB, doc_id=doc_id)
        assert loaded is not None
        reset = await repo.reset_for_retry(seed.scope_admin, doc_scope=DocScope.KB, doc_id=doc_id)
        assert reset is not None
        assert reset.status == "pending"
        await s.commit()
    after = await _read(sessions, doc_id)
    assert after.status == "pending"
    for field in FAILED_FIELDS:
        assert getattr(after, field) is None, field
    for field in (
        "raw_path",
        "content_hash",
        "filename",
        "version",
        "version_group_id",
        "namespace",
        "category",
    ):
        assert getattr(after, field) == getattr(before, field), field


@pytest.mark.parametrize("status", ["pending", "processing", "ready", "superseded", "deleting"])
async def test_reset_for_retry_only_from_failed(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed, status: str
) -> None:
    doc_id = await _insert(sessions, seed.scope_admin, DocScope.KB, status=status)
    before = _columns(await _read(sessions, doc_id))
    async with sessions() as s:
        reset = await DocumentRepository(s).reset_for_retry(
            seed.scope_admin, doc_scope=DocScope.KB, doc_id=doc_id
        )
        assert reset is None
        await s.commit()
    assert _columns(await _read(sessions, doc_id)) == before


async def test_reset_for_retry_out_of_range_writes_nothing(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    kb_id = await _insert(sessions, seed.scope_admin, DocScope.KB, status="failed")
    mine_id = await _insert(sessions, seed.scope_user, DocScope.PERSONAL, status="failed")
    before = {i: _columns(await _read(sessions, i)) for i in (kb_id, mine_id)}
    async with sessions() as s:
        repo = DocumentRepository(s)
        assert (
            await repo.reset_for_retry(seed.scope_admin_b, doc_scope=DocScope.KB, doc_id=kb_id)
            is None
        )
        assert (
            await repo.reset_for_retry(seed.scope_user, doc_scope=DocScope.KB, doc_id=mine_id)
            is None
        )
        assert (
            await repo.reset_for_retry(seed.scope_v, doc_scope=DocScope.PERSONAL, doc_id=mine_id)
            is None
        )
        await s.commit()
    for doc_id, cols in before.items():
        row = await _read(sessions, doc_id)
        assert row.status == "failed" and row.error_message == "old error"
        assert _columns(row) == cols
