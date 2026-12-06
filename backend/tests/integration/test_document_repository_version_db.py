"""DocumentRepository versioning methods against a real database (spec 2.4.5, R1-R5, EV-05)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.base import ScopeMismatchError
from app.repositories.documents import DocumentRepository

pytestmark = pytest.mark.integration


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


def _scope(user: User) -> Scope:
    return Scope(user.organization_id, user.id, UserRole(user.role))


async def _insert(
    sessions: async_sessionmaker[AsyncSession],
    user: User,
    *,
    filename: str = "Policy.pdf",
    status: str = "ready",
    scope: str = "kb",
    version: int = 1,
    group: uuid.UUID | None = None,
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
        content_hash=uuid.uuid4().hex * 2,
        version=version,
        version_group_id=group,
        status=status,
        namespace="ns",
        raw_path=uuid.uuid4().hex,
        **over,
    )
    async with sessions() as s:
        s.add(row)
        await s.commit()
    return row


async def _fetch(sessions: async_sessionmaker[AsyncSession], doc_id: uuid.UUID) -> Document:
    async with sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()


# -- R1 ----------------------------------------------------------------------------------------
async def test_version_group_state_max_and_in_flight_in_range(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:  # EV-05
    scope_a = _scope(seeded.admin_a)
    v1 = await _insert(sessions, seeded.admin_a, status="superseded")
    g = v1.version_group_id
    await _insert(sessions, seeded.admin_a, status="failed", version=2, group=g)
    await _insert(sessions, seeded.admin_a, status="deleting", version=3, group=g)

    async def state(scope: Scope, group: uuid.UUID, doc_scope: DocScope = DocScope.KB) -> Any:
        async with sessions() as s:
            return await DocumentRepository(s).version_group_state(
                scope, doc_scope=doc_scope, version_group_id=group
            )

    assert tuple(await state(scope_a, g)) == (3, None)
    v4 = await _insert(sessions, seeded.admin_a, status="processing", version=4, group=g)
    got = await state(scope_a, g)
    assert got.max_version == 4
    assert got.in_flight is not None and got.in_flight.id == v4.id
    assert tuple(await state(scope_a, uuid.uuid4())) == (0, None)
    assert tuple(await state(_scope(seeded.admin_b), g)) == (0, None)

    # a personal group of user U: invisible to user V and to the KB range
    mine = await _insert(sessions, seeded.user_a, scope="personal", filename="Mine.pdf")
    assert tuple(await state(_scope(seeded.user_a2), mine.version_group_id, DocScope.PERSONAL)) == (
        0,
        None,
    )
    assert tuple(await state(scope_a, mine.version_group_id, DocScope.KB)) == (0, None)
    own = await state(_scope(seeded.user_a), mine.version_group_id, DocScope.PERSONAL)
    assert own.max_version == 1

    # a crafted org B row in group G neither counts as in flight nor raises the max for org A
    await _insert(sessions, seeded.admin_b, status="processing", version=9, group=g)
    again = await state(scope_a, g)
    assert again.max_version == 4
    assert again.in_flight is not None and again.in_flight.id == v4.id


# -- R2 ----------------------------------------------------------------------------------------
async def _create(sessions: async_sessionmaker[AsyncSession], scope: Scope, **kw: Any) -> Document:
    async with sessions() as s:
        row = await DocumentRepository(s).create_pending(
            scope,
            doc_scope=kw.pop("doc_scope", DocScope.KB),
            filename="Policy.pdf",
            mime_type="text/plain",
            size_bytes=3,
            content_hash=uuid.uuid4().hex * 2,
            raw_path="raw",
            category="HR",
            effective_date=None,
            **kw,
        )
        await s.commit()
        return row


async def test_create_pending_with_group_and_version(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope_a = _scope(seeded.admin_a)
    v1 = await _insert(sessions, seeded.admin_a)
    g = v1.version_group_id
    v2 = await _create(sessions, scope_a, version_group_id=g, version=2)
    assert v2.version_group_id == g and v2.version == 2
    assert v2.status == "pending"
    assert v2.namespace == seeded.org_a.active_kb_namespace

    with pytest.raises(IntegrityError):
        await _create(sessions, scope_a, version_group_id=g, version=2)

    other = await _insert(sessions, seeded.admin_b, filename="B.pdf")
    with pytest.raises(ScopeMismatchError):
        await _create(sessions, scope_a, version_group_id=other.version_group_id, version=2)
    async with sessions() as s:
        rows = list((await s.execute(select(Document).where(Document.id != other.id))).scalars())
    assert {r.version for r in rows if r.version_group_id == other.version_group_id} == set()

    with pytest.raises(ValueError):
        await _create(sessions, scope_a, version=2)
    with pytest.raises(ValueError):
        await _create(sessions, scope_a, version_group_id=g, version=0)

    fresh = await _create(sessions, scope_a)
    assert fresh.version == 1 and fresh.version_group_id == fresh.id


# -- R3 ----------------------------------------------------------------------------------------
async def test_supersede_older_versions_matrix(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope_a = _scope(seeded.admin_a)
    v1 = await _insert(sessions, seeded.admin_a, status="ready")
    g = v1.version_group_id
    v2 = await _insert(sessions, seeded.admin_a, status="failed", version=2, group=g)
    v3 = await _insert(sessions, seeded.admin_a, status="deleting", version=3, group=g)
    v5 = await _insert(sessions, seeded.admin_a, status="ready", version=5, group=g)
    other_group = await _insert(sessions, seeded.admin_a, status="ready")  # same filename
    foreign = await _insert(sessions, seeded.admin_b, status="ready", version=4, group=g)

    async with sessions() as s:
        ids = await DocumentRepository(s).supersede_older_versions(scope_a, v5.id)
        await s.commit()
    assert ids == sorted([v1.id, v2.id])
    for old in (v1, v2):
        row = await _fetch(sessions, old.id)
        assert (row.status, row.superseded_by) == ("superseded", v5.id)
    assert (await _fetch(sessions, v3.id)).status == "deleting"
    assert (await _fetch(sessions, other_group.id)).status == "ready"
    f = await _fetch(sessions, foreign.id)
    assert (f.status, f.superseded_by) == ("ready", None)
    new = await _fetch(sessions, v5.id)
    assert (new.status, new.superseded_by, new.version) == ("ready", None, 5)


# -- R4 ----------------------------------------------------------------------------------------
async def test_supersede_older_versions_noop_cases(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    scope_a = _scope(seeded.admin_a)
    v1 = await _insert(sessions, seeded.admin_a, status="ready")
    g = v1.version_group_id
    v2 = await _insert(sessions, seeded.admin_a, status="processing", version=2, group=g)
    v5 = await _insert(sessions, seeded.admin_a, status="ready", version=5, group=g)
    b4 = await _insert(sessions, seeded.admin_b, status="ready", version=4, group=g)  # crafted
    mine = await _insert(sessions, seeded.user_a, scope="personal", filename="Mine.pdf")
    mine2 = await _insert(
        sessions, seeded.user_a, scope="personal", filename="Mine.pdf", version=2,
        group=mine.version_group_id,
    )  # fmt: skip

    async def run(scope: Scope, doc_id: uuid.UUID) -> list[uuid.UUID]:
        async with sessions() as s:
            out = await DocumentRepository(s).supersede_older_versions(scope, doc_id)
            await s.commit()
            return out

    assert await run(scope_a, v2.id) == []  # new row not ready
    assert await run(scope_a, uuid.uuid4()) == []
    assert await run(_scope(seeded.admin_b), v2.id) == []
    assert await run(_scope(seeded.admin_b), v5.id) == []  # foreign Scope, READY target
    assert await run(_scope(seeded.user_a2), mine2.id) == []  # not user V's row
    for row_id, status in (
        (v1.id, "ready"),
        (v2.id, "processing"),
        (v5.id, "ready"),
        (b4.id, "ready"),
        (mine.id, "ready"),
    ):
        row = await _fetch(sessions, row_id)
        assert (row.status, row.superseded_by) == (status, None)


# -- R5 ----------------------------------------------------------------------------------------
async def test_version_methods_require_scope(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as s:
        repo = DocumentRepository(s)
        bad: Any = "not-a-scope"
        with pytest.raises(TypeError):
            await repo.version_group_state(
                bad, doc_scope=DocScope.KB, version_group_id=uuid.uuid4()
            )
        with pytest.raises(TypeError):
            await repo.supersede_older_versions(bad, uuid.uuid4())
