"""DocumentRepository.list_interrupted / mark_interrupted on a real database (spec 2.4.9, R1-R3).

Eval cases: EV-06 (R1, R2, R3). Rows are inserted directly with valid namespaces.
"""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.core.security import hash_password
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, DocStatus, UserRole
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import personal_namespace_for

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
MESSAGE = "Processing was interrupted. Retry to try again."


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User
    user_v: User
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
    org: Organization,
    uploader: User,
    status: DocStatus,
    *,
    personal: bool = False,
    created_at: datetime | None = None,
) -> Document:
    namespace = personal_namespace_for(org.id, uploader.id) if personal else org.active_kb_namespace
    row = Document(
        organization_id=org.id,
        scope="personal" if personal else "kb",
        owner_user_id=uploader.id if personal else None,
        uploaded_by=uploader.id,
        filename=f"{uuid.uuid4().hex}.txt",
        mime_type="text/plain",
        size_bytes=10,
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        status=status.value,
        namespace=namespace,
        raw_path=f"raw-{uuid.uuid4().hex}",
        text_path=f"text-{uuid.uuid4().hex}",
        error_message="old message" if status is DocStatus.FAILED else None,
    )
    if created_at is not None:
        row.created_at = created_at
    async with sessions() as s:
        s.add(row)
        await s.commit()
    return row


async def _read(sessions: async_sessionmaker[AsyncSession], doc_id: uuid.UUID) -> Document:
    async with sessions() as s:
        row = (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()
        s.expunge(row)
        return row


def _scope(org: Organization, user: User, role: UserRole) -> Scope:
    return Scope(org.id, user.id, role)


# -- R1 / EV-06 ------------------------------------------------------------------------------------
async def test_list_interrupted_returns_in_flight_and_deleting_rows_of_every_org(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    expected: list[Document] = []
    n = 0
    for status in DocStatus:
        for org, uploader, personal in (
            (seeded.org_a, seeded.admin, False),
            (seeded.org_a, seeded.user, True),
            (seeded.org_b, seeded.admin_b, False),
        ):
            n += 1
            row = await _insert(
                sessions,
                org,
                uploader,
                status,
                personal=personal,
                created_at=base + timedelta(minutes=n),
            )
            if status in (DocStatus.PENDING, DocStatus.PROCESSING, DocStatus.DELETING):
                expected.append(row)
    async with sessions() as s:
        found = await DocumentRepository(s).list_interrupted()
    assert [f.id for f in found] == [r.id for r in expected]
    roles = {seeded.admin.id: UserRole.ADMIN, seeded.user.id: UserRole.USER}
    roles[seeded.admin_b.id] = UserRole.ADMIN
    for f, r in zip(found, expected, strict=True):
        assert f.status.value == r.status
        assert f.doc_scope.value == r.scope
        assert f.organization_id == r.organization_id
        assert f.user_id == r.uploaded_by
        assert f.role is roles[r.uploaded_by]
    assert {f.status for f in found} == {
        DocStatus.PENDING,
        DocStatus.PROCESSING,
        DocStatus.DELETING,
    }
    assert {f.doc_scope for f in found} == {DocScope.KB, DocScope.PERSONAL}


# -- R2 / EV-06 ------------------------------------------------------------------------------------
@pytest.mark.parametrize("status", ["processing", "pending"])
async def test_mark_interrupted_flips_in_flight_rows(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed, status: str
) -> None:
    row = await _insert(sessions, seeded.org_a, seeded.admin, DocStatus(status))
    async with sessions() as s:
        ok = await DocumentRepository(s).mark_interrupted(
            _scope(seeded.org_a, seeded.admin, UserRole.ADMIN), row.id, error_message=MESSAGE
        )
        await s.commit()
    after = await _read(sessions, row.id)
    assert ok is True
    assert after.status == "failed" and after.error_message == MESSAGE
    assert (after.raw_path, after.text_path) == (row.raw_path, row.text_path)


@pytest.mark.parametrize("status", ["ready", "failed", "superseded", "deleting"])
async def test_mark_interrupted_leaves_other_statuses_unchanged(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed, status: str
) -> None:
    row = await _insert(sessions, seeded.org_a, seeded.admin, DocStatus(status))
    before = await _read(sessions, row.id)
    async with sessions() as s:
        ok = await DocumentRepository(s).mark_interrupted(
            _scope(seeded.org_a, seeded.admin, UserRole.ADMIN), row.id, error_message=MESSAGE
        )
        await s.commit()
    after = await _read(sessions, row.id)
    assert ok is False
    assert (after.status, after.error_message, after.updated_at) == (
        before.status,
        before.error_message,
        before.updated_at,
    )


@pytest.mark.parametrize("case", ["other_org", "other_user_personal"])
async def test_mark_interrupted_out_of_range_is_unchanged(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed, case: str
) -> None:
    if case == "other_org":
        row = await _insert(sessions, seeded.org_a, seeded.admin, DocStatus.PROCESSING)
        scope = _scope(seeded.org_b, seeded.admin_b, UserRole.ADMIN)
    else:
        row = await _insert(
            sessions, seeded.org_a, seeded.user, DocStatus.PROCESSING, personal=True
        )
        scope = _scope(seeded.org_a, seeded.user_v, UserRole.USER)
    before = await _read(sessions, row.id)
    async with sessions() as s:
        ok = await DocumentRepository(s).mark_interrupted(scope, row.id, error_message=MESSAGE)
        await s.commit()
    after = await _read(sessions, row.id)
    assert ok is False
    assert (after.status, after.error_message, after.updated_at) == (
        "processing",
        before.error_message,
        before.updated_at,
    )


# -- R3 / EV-06 ------------------------------------------------------------------------------------
async def test_mark_interrupted_requires_scope(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    bad: Any = uuid.uuid4()
    async with sessions() as s:
        with pytest.raises(TypeError):
            await DocumentRepository(s).mark_interrupted(bad, uuid.uuid4(), error_message=MESSAGE)
