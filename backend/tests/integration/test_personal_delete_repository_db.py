"""DocumentRepository.mark_deleting, personal branch (spec 4.1.3, R1-R6, docker compose up -d db)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.core.security import hash_password
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.documents import DocumentRepository

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    u: User
    v: User
    ad: User
    w: User

    def scope(self, user: User) -> Scope:
        return Scope(user.organization_id, user.id, UserRole(user.role))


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

    def mk(org: Organization, role: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role=role,
        )

    u, v, ad, w = mk(org_a, "user"), mk(org_a, "user"), mk(org_a, "admin"), mk(org_b, "user")
    async with sessions() as s:
        for obj in (org_a, org_b, u, v, ad, w):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, u, v, ad, w)


def _personal(
    org: Organization, owner: User, *, status: str, version: int, group: uuid.UUID, name: str = "N"
) -> Document:
    return Document(
        organization_id=org.id,
        scope="personal",
        owner_user_id=owner.id,
        uploaded_by=owner.id,
        filename=f"{name}.txt",
        mime_type="text/plain",
        size_bytes=1,
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        version=version,
        version_group_id=group,
        status=status,
        namespace=f"org_{org.id}_user_{owner.id}",
        raw_path=uuid.uuid4().hex,
        text_path=uuid.uuid4().hex,
    )


def _kb(org: Organization, admin: User, *, status: str, version: int, group: uuid.UUID) -> Document:
    return Document(
        organization_id=org.id,
        scope="kb",
        owner_user_id=None,
        uploaded_by=admin.id,
        filename="Policy.txt",
        mime_type="text/plain",
        size_bytes=1,
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        version=version,
        version_group_id=group,
        status=status,
        namespace=org.active_kb_namespace,
        raw_path=uuid.uuid4().hex,
        text_path=uuid.uuid4().hex,
        category="HR",
    )


async def _insert(sessions: async_sessionmaker[AsyncSession], *rows: Document) -> None:
    async with sessions() as s:
        for row in rows:
            s.add(row)
            await s.flush()
        await s.commit()


async def _statuses(sessions: async_sessionmaker[AsyncSession]) -> dict[uuid.UUID, str]:
    async with sessions() as s:
        return {r.id: r.status for r in (await s.execute(select(Document))).scalars()}


async def _mark(
    sessions: async_sessionmaker[AsyncSession],
    scope: Scope,
    doc_scope: DocScope,
    doc_id: uuid.UUID,
) -> list[uuid.UUID]:
    async with sessions() as s:
        targets = await DocumentRepository(s).mark_deleting(
            scope, doc_scope=doc_scope, doc_id=doc_id
        )
        await s.commit()
        return [t.id for t in targets]


@pytest.mark.parametrize("newer", ["pending", "processing", "failed", "deleting"])
async def test_personal_delete_marks_newer_unfinished_versions(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed, newer: str
) -> None:
    g = uuid.uuid4()
    v1 = _personal(seed.org_a, seed.u, status="ready", version=1, group=g)
    v2 = _personal(seed.org_a, seed.u, status=newer, version=2, group=g)
    await _insert(sessions, v1, v2)
    ids = await _mark(sessions, seed.scope(seed.u), DocScope.PERSONAL, v1.id)
    assert ids == [v2.id, v1.id]
    assert await _statuses(sessions) == {v1.id: "deleting", v2.id: "deleting"}


async def test_personal_delete_keeps_newer_ready_version(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    g = uuid.uuid4()
    v1 = _personal(seed.org_a, seed.u, status="superseded", version=1, group=g)
    v2 = _personal(seed.org_a, seed.u, status="ready", version=2, group=g)
    await _insert(sessions, v1, v2)
    ids = await _mark(sessions, seed.scope(seed.u), DocScope.PERSONAL, v1.id)
    assert ids == [v1.id]
    assert (await _statuses(sessions))[v2.id] == "ready"


async def test_personal_delete_takes_older_superseded_and_newer_unfinished_together(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    g = uuid.uuid4()
    v1 = _personal(seed.org_a, seed.u, status="superseded", version=1, group=g)
    v2 = _personal(seed.org_a, seed.u, status="ready", version=2, group=g)
    v3 = _personal(seed.org_a, seed.u, status="processing", version=3, group=g)
    await _insert(sessions, v1, v2, v3)
    ids = await _mark(sessions, seed.scope(seed.u), DocScope.PERSONAL, v2.id)
    assert ids == [v1.id, v3.id, v2.id]
    assert set((await _statuses(sessions)).values()) == {"deleting"}


async def test_kb_delete_never_marks_newer_versions(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    g = uuid.uuid4()
    v1 = _kb(seed.org_a, seed.ad, status="ready", version=1, group=g)
    v2 = _kb(seed.org_a, seed.ad, status="processing", version=2, group=g)
    await _insert(sessions, v1, v2)
    ids = await _mark(sessions, seed.scope(seed.ad), DocScope.KB, v1.id)
    assert ids == [v1.id]
    assert (await _statuses(sessions))[v2.id] == "processing"


async def test_out_of_range_personal_delete_writes_nothing(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    g = uuid.uuid4()
    v1 = _personal(seed.org_a, seed.u, status="ready", version=1, group=g)
    v2 = _personal(seed.org_a, seed.u, status="pending", version=2, group=g)
    kb = _kb(seed.org_a, seed.ad, status="ready", version=1, group=uuid.uuid4())
    await _insert(sessions, v1, v2, kb)
    before = await _statuses(sessions)
    assert await _mark(sessions, seed.scope(seed.v), DocScope.PERSONAL, v1.id) == []
    assert await _mark(sessions, seed.scope(seed.w), DocScope.PERSONAL, v1.id) == []
    assert await _mark(sessions, seed.scope(seed.ad), DocScope.KB, v1.id) == []
    assert await _mark(sessions, seed.scope(seed.u), DocScope.PERSONAL, kb.id) == []
    assert await _statuses(sessions) == before


async def test_personal_delete_never_touches_other_groups_or_owners(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:
    g1, g2, g3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    g1v1 = _personal(seed.org_a, seed.u, status="ready", version=1, group=g1)
    g1v2 = _personal(seed.org_a, seed.u, status="pending", version=2, group=g1)
    g2v1 = _personal(seed.org_a, seed.u, status="pending", version=1, group=g2, name="Other")
    g3v1 = _personal(seed.org_a, seed.v, status="ready", version=1, group=g3)
    g3v2 = _personal(seed.org_a, seed.v, status="pending", version=2, group=g3)
    await _insert(sessions, g1v1, g1v2, g2v1, g3v1, g3v2)
    await _mark(sessions, seed.scope(seed.u), DocScope.PERSONAL, g1v1.id)
    st = await _statuses(sessions)
    assert (st[g1v1.id], st[g1v2.id]) == ("deleting", "deleting")
    assert (st[g2v1.id], st[g3v1.id], st[g3v2.id]) == ("pending", "ready", "pending")
