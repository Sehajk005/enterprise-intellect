"""DocumentRepository.mark_deleting / delete_deleting on a real database (spec 2.4.6, R1-R5).

Rows are inserted directly with valid namespaces. Eval cases EV-08 (R2, R4, R5) and EV-11 (R1).

Deviation note (R1): ``documents`` has UNIQUE (version_group_id, version), so a crafted org B row
carrying group G's id cannot be version 1 next to org A's version 1. Group G therefore starts at
version 2 here (v2 superseded, v3 deleting, v4 ready = target, v5 pending) and the org B row is
version 1 of the same group id. The intent is unchanged: it is older than the target and shares the
group id, so only the organization filter keeps it out.
"""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.core.security import hash_password
from app.models import Base, Chat, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.repositories.documents import DeletionTarget, DocumentRepository

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret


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


def _doc(
    org: Organization,
    uploader: User,
    *,
    status: str,
    scope: str = "kb",
    owner: User | None = None,
    filename: str = "Policy.pdf",
    version: int = 1,
    group: uuid.UUID | None = None,
    namespace: str | None = None,
    text_path: str | None = None,
    superseded_by: uuid.UUID | None = None,
) -> Document:
    if namespace is None:
        namespace = (
            org.active_kb_namespace if scope == "kb" else f"org_{org.id}_user_{owner.id}"  # type: ignore[union-attr]
        )
    return Document(
        organization_id=org.id,
        scope=scope,
        owner_user_id=None if scope == "kb" else owner.id,  # type: ignore[union-attr]
        uploaded_by=uploader.id,
        filename=filename,
        mime_type="text/plain",
        size_bytes=1,
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        version=version,
        version_group_id=group,
        status=status,
        namespace=namespace,
        raw_path=uuid.uuid4().hex,
        text_path=text_path if text_path is not None else uuid.uuid4().hex,
        superseded_by=superseded_by,
    )


async def _insert(sessions: async_sessionmaker[AsyncSession], *rows: Document) -> None:
    async with sessions() as s:
        for row in rows:
            s.add(row)
            await s.flush()
        await s.commit()


async def _state(
    sessions: async_sessionmaker[AsyncSession],
) -> dict[uuid.UUID, tuple[str, Any]]:
    async with sessions() as s:
        rows = (await s.execute(select(Document))).scalars()
        return {r.id: (r.status, r.updated_at) for r in rows}


async def _mark(
    sessions: async_sessionmaker[AsyncSession],
    scope: Scope,
    doc_scope: DocScope,
    doc_id: uuid.UUID,
) -> list[DeletionTarget]:
    async with sessions() as s:
        out = await DocumentRepository(s).mark_deleting(scope, doc_scope=doc_scope, doc_id=doc_id)
        await s.commit()
        return out


# -- R1 / EV-11 -------------------------------------------------------------------------------------
async def test_mark_deleting_marks_target_and_older_superseded_versions_only(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:  # EV-11
    g = uuid.uuid4()
    v2 = _doc(seed.org_a, seed.admin, status="superseded", version=2, group=g)
    v3 = _doc(seed.org_a, seed.admin, status="deleting", version=3, group=g)
    v4 = _doc(seed.org_a, seed.admin, status="ready", version=4, group=g)
    v5 = _doc(seed.org_a, seed.admin, status="pending", version=5, group=g, text_path="x" * 32)
    other = _doc(seed.org_a, seed.admin, status="ready")  # group H, same filename
    foreign = _doc(
        seed.org_b, seed.admin_b, status="superseded", version=1, group=g, filename="Policy.pdf"
    )
    await _insert(sessions, v2, v3, v4, v5, other, foreign)
    before = await _state(sessions)

    targets = await _mark(sessions, seed.scope_admin, DocScope.KB, v4.id)

    assert [t.id for t in targets] == [v2.id, v3.id, v4.id]
    assert [t.version for t in targets] == [2, 3, 4]
    for t, row in zip(targets, (v2, v3, v4), strict=True):
        assert (t.raw_path, t.text_path) == (row.raw_path, row.text_path)
    after = await _state(sessions)
    for row in (v2, v3, v4):
        assert after[row.id][0] == "deleting"
    for row in (v5, other, foreign):
        assert after[row.id] == before[row.id]


# -- R2 / EV-08 -------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "case", ["unknown", "other_org", "kb_on_personal", "other_user", "personal_on_kb"]
)
async def test_mark_deleting_out_of_range_is_empty_and_writes_nothing(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed, case: str
) -> None:  # EV-08
    kb = _doc(seed.org_a, seed.admin, status="ready")
    mine = _doc(seed.org_a, seed.user, status="ready", scope="personal", owner=seed.user)
    await _insert(sessions, kb, mine)
    before = await _state(sessions)
    scope, doc_scope, doc_id = {
        "unknown": (seed.scope_admin, DocScope.KB, uuid.uuid4()),
        "other_org": (seed.scope_admin_b, DocScope.KB, kb.id),
        "kb_on_personal": (seed.scope_admin, DocScope.KB, mine.id),
        "other_user": (seed.scope_v, DocScope.PERSONAL, mine.id),
        "personal_on_kb": (seed.scope_user, DocScope.PERSONAL, kb.id),
    }[case]
    assert await _mark(sessions, scope, doc_scope, doc_id) == []
    assert await _state(sessions) == before


# -- R3 ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "status", ["pending", "processing", "ready", "failed", "superseded", "deleting"]
)
async def test_mark_deleting_any_status_and_resume(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed, status: str
) -> None:
    row = _doc(seed.org_a, seed.admin, status=status)
    await _insert(sessions, row)
    targets = await _mark(sessions, seed.scope_admin, DocScope.KB, row.id)
    assert [t.id for t in targets] == [row.id]
    assert (await _state(sessions))[row.id][0] == "deleting"


# -- R4 / EV-08 -------------------------------------------------------------------------------------
async def test_delete_deleting_only_deletes_deleting_rows_in_range_and_nulls_chat(
    sessions: async_sessionmaker[AsyncSession], seed: _Seed
) -> None:  # EV-08
    doc = _doc(seed.org_a, seed.user, status="deleting", scope="personal", owner=seed.user)
    newer = _doc(
        seed.org_a, seed.admin, status="ready", version=2, group=doc.id, superseded_by=doc.id
    )
    # newer is KB while doc is personal: group id is shared only to exercise the FK.
    chat = Chat(organization_id=seed.org_a.id, user_id=seed.user.id, mode="upload")
    ready = _doc(seed.org_a, seed.admin, status="ready")
    foreign = _doc(seed.org_b, seed.admin_b, status="deleting")
    await _insert(sessions, doc, ready, foreign)
    chat.document_id = doc.id
    async with sessions() as s:
        s.add(chat)
        await s.commit()
    await _insert(sessions, newer)

    async def call(scope: Scope, doc_scope: DocScope, doc_id: uuid.UUID) -> bool:
        async with sessions() as s:
            out = await DocumentRepository(s).delete_deleting(
                scope, doc_scope=doc_scope, doc_id=doc_id
            )
            await s.commit()
            return out

    before = await _state(sessions)
    assert await call(seed.scope_admin, DocScope.KB, ready.id) is False  # ready: untouched
    assert await call(seed.scope_admin, DocScope.KB, foreign.id) is False  # other org
    assert await call(seed.scope_admin_b, DocScope.KB, foreign.id) is True  # its own org
    assert await call(seed.scope_user, DocScope.PERSONAL, doc.id) is True
    assert await call(seed.scope_user, DocScope.PERSONAL, doc.id) is False  # second call
    after = await _state(sessions)
    assert doc.id not in after and foreign.id not in after
    assert after[ready.id] == before[ready.id]
    async with sessions() as s:
        chats = list((await s.execute(select(Chat))).scalars())
        assert [(c.id, c.document_id) for c in chats] == [(chat.id, None)]
        assert (await s.get(Document, newer.id)).superseded_by is None  # type: ignore[union-attr]


# -- R5 / EV-08 -------------------------------------------------------------------------------------
async def test_delete_methods_require_scope(
    sessions: async_sessionmaker[AsyncSession],
) -> None:  # EV-08
    async with sessions() as s:
        repo = DocumentRepository(s)
        with pytest.raises(TypeError):
            await repo.mark_deleting(
                cast(Any, "not-a-scope"), doc_scope=DocScope.KB, doc_id=uuid.uuid4()
            )
        with pytest.raises(TypeError):
            await repo.delete_deleting(
                cast(Any, object()), doc_scope=DocScope.KB, doc_id=uuid.uuid4()
            )
