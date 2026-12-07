"""DocumentRepository duplicate-check methods against a real database (spec 2.4.4)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.documents import DocumentRepository

pytestmark = pytest.mark.integration

H = "b" * 64


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin_a: User
    user_a: User
    user_a2: User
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

    users = (_mk(org_a, "admin"), _mk(org_a, "user"), _mk(org_a, "user"), _mk(org_b, "admin"))
    async with sessions() as s:
        for obj in (org_a, org_b, *users):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, *users)


def _scope(user: User, role: UserRole | None = None) -> Scope:
    return Scope(user.organization_id, user.id, role or UserRole(user.role))


async def _insert(
    sessions: async_sessionmaker[AsyncSession],
    user: User,
    *,
    filename: str = "N.txt",
    content_hash: str = H,
    status: str = "ready",
    scope: str = "kb",
    version: int = 1,
    **over: Any,
) -> Document:
    row = Document(
        organization_id=user.organization_id,
        scope=scope,
        owner_user_id=None if scope == "kb" else user.id,
        uploaded_by=user.id,
        filename=filename,
        mime_type="text/plain",
        size_bytes=3,
        content_hash=content_hash,
        version=version,
        status=status,
        namespace="ns",
        raw_path=uuid.uuid4().hex,
        **over,
    )
    async with sessions() as s:
        s.add(row)
        await s.commit()
    return row


async def _find(
    sessions: async_sessionmaker[AsyncSession],
    scope: Scope,
    doc_scope: DocScope = DocScope.KB,
    names: tuple[str, ...] = ("N.txt",),
) -> Any:
    async with sessions() as s:
        return await DocumentRepository(s).find_duplicates(
            scope, doc_scope=doc_scope, content_hash=H, filenames=list(names)
        )


@pytest.mark.parametrize("status", ["pending", "processing", "ready", "failed"])
async def test_fr_2_4_05_find_duplicates_active_statuses_found(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed, status: str
) -> None:
    row = await _insert(sessions, seeded.admin_a, status=status)
    m = await _find(sessions, _scope(seeded.admin_a))
    assert m.identical is not None and m.identical.id == row.id
    assert m.by_name["N.txt"].id == row.id


@pytest.mark.parametrize("status", ["superseded", "deleting"])
async def test_fr_2_4_05_find_duplicates_inactive_statuses_ignored(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed, status: str
) -> None:
    await _insert(sessions, seeded.admin_a, status=status)
    m = await _find(sessions, _scope(seeded.admin_a))
    assert m.identical is None
    assert m.by_name == {}


async def test_fr_2_4_05_find_duplicates_newest_version_wins(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    v1 = await _insert(sessions, seeded.admin_a, status="ready", version=1)
    v2 = await _insert(
        sessions,
        seeded.admin_a,
        status="pending",
        version=2,
        content_hash="c" * 64,
        version_group_id=v1.version_group_id,
    )
    m = await _find(sessions, _scope(seeded.admin_a))
    assert m.by_name["N.txt"].id == v2.id
    assert m.identical is not None and m.identical.id == v1.id


async def test_fr_2_4_05_duplicate_range_is_scope_derived(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    b_row = await _insert(sessions, seeded.admin_b)
    u_row = await _insert(sessions, seeded.user_a, scope="personal")
    v_row = await _insert(sessions, seeded.user_a2, scope="personal")

    kb_a = await _find(sessions, _scope(seeded.admin_a))
    assert kb_a.identical is None and kb_a.by_name == {}

    pu = await _find(sessions, _scope(seeded.user_a), DocScope.PERSONAL)
    assert pu.identical.id == u_row.id and pu.by_name["N.txt"].id == u_row.id
    pv = await _find(sessions, _scope(seeded.user_a2), DocScope.PERSONAL)
    assert pv.identical.id == v_row.id and pv.by_name["N.txt"].id == v_row.id

    kb_b = await _find(sessions, _scope(seeded.admin_b))
    assert kb_b.identical.id == b_row.id and kb_b.by_name["N.txt"].id == b_row.id


async def test_fr_2_4_05_taken_filenames_exact_match_in_range(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    await _insert(sessions, seeded.admin_a, filename="Policy.pdf", content_hash="1" * 64)
    await _insert(sessions, seeded.admin_a, filename="Policy (2).pdf", content_hash="2" * 64)
    await _insert(
        sessions,
        seeded.admin_a,
        filename="Policy (3).pdf",
        content_hash="3" * 64,
        status="superseded",
    )
    await _insert(sessions, seeded.admin_a, filename="policy (4).pdf", content_hash="4" * 64)
    async with sessions() as s:
        got = await DocumentRepository(s).taken_filenames(
            _scope(seeded.admin_a),
            doc_scope=DocScope.KB,
            names=["Policy (2).pdf", "Policy (3).pdf", "Policy (4).pdf"],
        )
    assert got == {"Policy (2).pdf"}


async def test_dup_methods_require_scope(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    async with sessions() as s:
        repo: Any = DocumentRepository(s)
        with pytest.raises(TypeError):
            await repo.lock_duplicate_range("x", doc_scope=DocScope.KB)
        with pytest.raises(TypeError):
            await repo.find_duplicates("x", doc_scope=DocScope.KB, content_hash=H, filenames=[])
        with pytest.raises(TypeError):
            await repo.taken_filenames("x", doc_scope=DocScope.KB, names=[])


async def test_lock_duplicate_range_serialises_same_range_only(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope_a = _scope(seeded.admin_a)
    scope_b = _scope(seeded.admin_b)
    s1, s2, s3 = sessions(), sessions(), sessions()
    try:
        await DocumentRepository(s1).lock_duplicate_range(scope_a, doc_scope=DocScope.KB)
        waiter = asyncio.create_task(
            DocumentRepository(s2).lock_duplicate_range(scope_a, doc_scope=DocScope.KB)
        )
        done, _ = await asyncio.wait({waiter}, timeout=0.3)
        assert not done
        await asyncio.wait_for(
            DocumentRepository(s3).lock_duplicate_range(scope_b, doc_scope=DocScope.KB), 1.0
        )
        await s1.commit()
        await asyncio.wait_for(waiter, 2.0)
    finally:
        for s in (s1, s2, s3):
            await s.rollback()
            await s.close()
