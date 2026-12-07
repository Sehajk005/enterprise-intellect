"""DocumentRepository.create_pending against a real database (spec 2.4.1)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.errors import NotFoundError
from app.core.scope import Scope
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.base import ScopeMismatchError
from app.repositories.documents import DocumentRepository

pytestmark = pytest.mark.integration

HASH = "a" * 64


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User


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

    admin, user = _mk(org_a, "admin"), _mk(org_a, "user")
    async with sessions() as s:
        for obj in (org_a, org_b, admin, user):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, admin, user)


def _kw(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "doc_scope": DocScope.KB,
        "filename": "Leave.txt",
        "mime_type": "text/plain",
        "size_bytes": 12,
        "content_hash": HASH,
        "raw_path": uuid.uuid4().hex,
        "category": "HR",
        "effective_date": date(2026, 1, 15),
    }
    base.update(over)
    return base


async def _count(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as s:
        return int((await s.execute(select(func.count()).select_from(Document))).scalar_one())


async def test_create_pending_kb_uses_active_kb_namespace(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope = Scope(seeded.org_a.id, seeded.admin.id, UserRole.ADMIN)
    kw = _kw()
    async with sessions() as s:
        created = await DocumentRepository(s).create_pending(scope, **kw)
        doc_id = created.id
        await s.commit()
    async with sessions() as s:
        row = (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()
    assert row.organization_id == seeded.org_a.id
    assert row.scope == "kb"
    assert row.owner_user_id is None
    assert row.uploaded_by == seeded.admin.id
    assert row.status == "pending"
    assert row.version == 1
    assert row.version_group_id == row.id
    assert row.namespace == seeded.org_a.active_kb_namespace
    assert (row.mime_type, row.size_bytes, row.content_hash) == ("text/plain", 12, HASH)
    assert row.raw_path == kw["raw_path"]
    assert (row.category, row.effective_date, row.filename) == (
        "HR",
        date(2026, 1, 15),
        "Leave.txt",
    )
    assert row.created_at is not None


async def test_create_pending_personal_uses_caller_namespace(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope = Scope(seeded.org_a.id, seeded.user.id, UserRole.USER)
    async with sessions() as s:
        row = await DocumentRepository(s).create_pending(
            scope, **_kw(doc_scope=DocScope.PERSONAL, category=None, effective_date=None)
        )
        await s.commit()
    assert row.namespace == f"org_{seeded.org_a.id}_user_{seeded.user.id}"
    assert row.owner_user_id == seeded.user.id
    assert row.uploaded_by == seeded.user.id
    assert row.scope == "personal"


async def test_create_pending_kb_follows_pointer_and_refuses_foreign_namespace(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope = Scope(seeded.org_a.id, seeded.admin.id, UserRole.ADMIN)

    async def point(ns: str) -> None:
        async with sessions() as s:
            await s.execute(
                update(Organization)
                .where(Organization.id == seeded.org_a.id)
                .values(active_kb_namespace=ns)
            )
            await s.commit()

    await point(f"org_{seeded.org_a.id}_kb_v2")
    async with sessions() as s:
        row = await DocumentRepository(s).create_pending(scope, **_kw())
        await s.commit()
    assert row.namespace == f"org_{seeded.org_a.id}_kb_v2"

    await point(f"org_{seeded.org_b.id}_kb")
    async with sessions() as s:
        with pytest.raises(ScopeMismatchError):
            await DocumentRepository(s).create_pending(scope, **_kw())
        await s.rollback()
    assert await _count(sessions) == 1


async def test_create_pending_unknown_org_not_found(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope = Scope(uuid.uuid4(), seeded.admin.id, UserRole.ADMIN)
    async with sessions() as s:
        with pytest.raises(NotFoundError):
            await DocumentRepository(s).create_pending(scope, **_kw())
        await s.rollback()
    assert await _count(sessions) == 0


async def test_create_pending_requires_scope(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    async with sessions() as s:
        with pytest.raises(TypeError):
            bad: Any = {"organization_id": seeded.org_a.id}
            await DocumentRepository(s).create_pending(bad, **_kw())
    assert await _count(sessions) == 0
