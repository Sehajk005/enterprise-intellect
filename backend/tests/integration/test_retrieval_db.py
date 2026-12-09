"""Spec 3.2.3 plan tests 17-24 (eval E-17..E-24). Needs the db container (docker compose up -d db).

Real Postgres for organizations and documents, ``InMemoryVectorIndex`` for vectors and
``FakeEmbeddingProvider`` (lexical similarity) for embeddings. No network.
"""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.core.usage import UsageEvent
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UsageKind, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider, fake_vector
from app.providers.vectors import IndexRecord
from app.repositories.base import ScopeMismatchError
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import (
    ChunkVector,
    VectorMatch,
    VectorRepository,
    personal_namespace_for,
)
from app.services.retrieval import Retriever
from tests.fakes.vector_index import InMemoryVectorIndex

pytestmark = pytest.mark.integration

DIM = 3072
Sessions = async_sessionmaker[AsyncSession]

Q = "How many casual leave days do employees get?"
HR_V2_TEXT = "Employees get 14 days of casual leave per year."
HR_V1_TEXT = "Employees got 12 days of casual leave per year."
TRAVEL_TEXT = "Globex staff fly economy class on every trip."
CARRY_TEXT = "Casual leave carry-over is capped at 5 days."


class ListRecorder:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


@dataclass
class World:
    org1: Organization
    org2: Organization
    users: dict[str, User]
    docs: dict[str, Document]
    scopes: dict[str, Scope]
    index: InMemoryVectorIndex
    embeddings: FakeEmbeddingProvider
    sessions: Sessions

    def retriever(self, session: AsyncSession) -> Retriever:
        return Retriever(
            self.embeddings,
            VectorRepository(session, self.index, dimension=DIM),
            DocumentRepository(session),
            top_k=5,
        )

    def vectors(self, session: AsyncSession) -> VectorRepository:
        return VectorRepository(session, self.index, dimension=DIM)

    async def retrieve(
        self, scope: Scope, query: str, rec: ListRecorder | None = None
    ) -> list[VectorMatch]:
        async with self.sessions() as s:
            return await self.retriever(s).retrieve(scope, query, usage=rec or ListRecorder())

    async def raw_query(self, scope: Scope, query: str) -> list[VectorMatch]:
        async with self.sessions() as s:
            return await self.vectors(s).query(scope, fake_vector(query, DIM), 5)

    async def upsert(self, scope: Scope, doc: Document, text: str, page: int | None = 2) -> None:
        async with self.sessions() as s:
            await self.vectors(s).upsert(
                scope,
                doc.id,
                [ChunkVector(0, fake_vector(text, DIM), text, page=page)],
                chunker_version="sa-1",
                embedding_model="fake-embedding",
            )
        self.index.calls.clear()

    async def add_doc(self, doc: Document) -> None:
        async with self.sessions() as s:
            s.add(doc)
            await s.commit()

    def query_namespaces(self) -> list[str | None]:
        return [c.namespace for c in self.index.calls_of("query")]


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
def sessions(db_engine: AsyncEngine, schema: None) -> Sessions:
    return async_sessionmaker(db_engine, expire_on_commit=False)


def _user(org: Organization, role: UserRole = UserRole.USER) -> User:
    return User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash="not-a-real-hash",  # pragma: allowlist secret
        role=role.value,
    )


def _doc(org: Organization, uploader: User, filename: str, **kw: Any) -> Document:
    kw.setdefault("scope", "kb")
    kw.setdefault("status", "ready")
    kw.setdefault("namespace", org.active_kb_namespace)
    return Document(
        organization_id=org.id,
        uploaded_by=uploader.id,
        filename=filename,
        mime_type="application/pdf",
        size_bytes=10,
        content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        raw_path="raw/key",
        **kw,
    )


@pytest.fixture
async def world(sessions: Sessions) -> World:
    org1, org2 = Organization(name="Orbitra"), Organization(name="Globex")
    users = {
        "adm1": _user(org1, UserRole.ADMIN),
        "a": _user(org1),
        "a2": _user(org1),
        "adm2": _user(org2, UserRole.ADMIN),
        "c": _user(org2),
    }
    orgs = {"adm1": org1, "a": org1, "a2": org1, "adm2": org2, "c": org2}
    hr_v2 = _doc(org1, users["adm1"], "HR_Leave_Policy_v2.pdf", version=2)
    hr_v1 = _doc(
        org1,
        users["adm1"],
        "HR_Leave_Policy_v1.pdf",
        version=1,
        version_group_id=hr_v2.version_group_id,
        status="superseded",
        superseded_by=hr_v2.id,
    )
    travel2 = _doc(org2, users["adm2"], "Globex_Travel.pdf")
    docs = {"hr_v2": hr_v2, "hr_v1": hr_v1, "travel2": travel2}
    async with sessions() as s:
        for obj in (org1, org2, *users.values(), hr_v2, hr_v1, travel2):
            s.add(obj)
            await s.flush()
        await s.commit()
    scopes = {
        n: Scope(organization_id=orgs[n].id, user_id=u.id, role=UserRole(u.role))
        for n, u in users.items()
    }
    w = World(
        org1,
        org2,
        users,
        docs,
        scopes,
        InMemoryVectorIndex(dimension=DIM),
        FakeEmbeddingProvider(dimension=DIM),
        sessions,
    )
    await w.upsert(scopes["adm1"], hr_v2, HR_V2_TEXT)
    await w.upsert(scopes["adm1"], hr_v1, HR_V1_TEXT)
    await w.upsert(scopes["adm2"], travel2, TRAVEL_TEXT, page=1)
    return w


def _ids(matches: list[VectorMatch]) -> set[uuid.UUID]:
    return {m.doc_id for m in matches}


# 17
async def test_returns_only_callers_org_kb_chunks_AC_3_2_03(world: World) -> None:
    w = world
    got_a = await w.retrieve(w.scopes["a"], Q)
    assert got_a  # positive control
    assert w.docs["hr_v2"].id in _ids(got_a)
    assert w.docs["travel2"].id not in _ids(got_a)
    assert _ids(got_a) <= {w.docs["hr_v2"].id}
    assert w.query_namespaces() == [w.org1.active_kb_namespace]

    w.index.calls.clear()
    got_c = await w.retrieve(w.scopes["c"], "Do Globex staff fly economy class?")
    assert _ids(got_c) == {w.docs["travel2"].id}
    assert w.query_namespaces() == [w.org2.active_kb_namespace]


# 18
async def test_superseded_documents_leftover_vector_is_dropped_AC_3_2_03(world: World) -> None:
    w = world
    raw = await w.raw_query(w.scopes["a"], Q)
    assert w.docs["hr_v1"].id in _ids(raw)  # the leftover is really in the index

    got = await w.retrieve(w.scopes["a"], Q)
    assert w.docs["hr_v2"].id in _ids(got)
    assert w.docs["hr_v1"].id not in _ids(got)
    assert not any("12 days" in m.text for m in got)


# 19
async def test_org2_user_cannot_reach_org1_kb_ISO_04_AC_3_2_03(
    world: World, sessions: Sessions
) -> None:
    w = world
    got_c = await w.retrieve(w.scopes["c"], Q)
    assert not _ids(got_c) & {w.docs["hr_v2"].id, w.docs["hr_v1"].id}
    assert not any("casual leave" in m.text or "14 days" in m.text for m in got_c)
    assert set(w.query_namespaces()) == {w.org2.active_kb_namespace}
    # positive control
    got_a = await w.retrieve(w.scopes["a"], Q)
    assert w.docs["hr_v2"].id in _ids(got_a)

    # (b) a third org with an empty KB
    org3 = Organization(name="Empty Co")
    user3 = _user(org3)
    async with sessions() as s:
        s.add(org3)
        await s.flush()
        s.add(user3)
        await s.commit()
    scope3 = Scope(organization_id=org3.id, user_id=user3.id, role=UserRole.USER)
    w.index.calls.clear()
    assert await w.retrieve(scope3, Q) == []
    assert w.query_namespaces() == [org3.active_kb_namespace]


# 20
@pytest.mark.parametrize("status", ["pending", "processing", "failed", "deleting", "superseded"])
async def test_non_ready_statuses_are_dropped(world: World, status: str) -> None:
    w = world
    kw: dict[str, Any] = {"status": status}
    if status == "superseded":
        kw["superseded_by"] = w.docs["hr_v2"].id
    extra = _doc(w.org1, w.users["adm1"], "Carry.pdf", **kw)
    await w.add_doc(extra)
    await w.upsert(w.scopes["adm1"], extra, CARRY_TEXT)
    query = "casual leave carry-over cap"

    assert extra.id in _ids(await w.raw_query(w.scopes["a"], query))  # precondition
    assert extra.id not in _ids(await w.retrieve(w.scopes["a"], query))

    async with w.sessions() as s:
        await s.execute(
            update(Document)
            .where(Document.id == extra.id)
            .values(status="ready", superseded_by=None)
        )
        await s.commit()
    assert extra.id in _ids(await w.retrieve(w.scopes["a"], query))  # positive control


# 21
async def test_all_matches_superseded_returns_empty(world: World, sessions: Sessions) -> None:
    w = world
    org3 = Organization(name="Stale Co")
    admin3, user3 = _user(org3, UserRole.ADMIN), _user(org3)
    async with sessions() as s:
        s.add(org3)
        await s.flush()
        s.add_all([admin3, user3])
        await s.flush()
        await s.commit()
    old = _doc(org3, admin3, "Old.pdf", status="superseded")
    await w.add_doc(old)
    admin_scope = Scope(organization_id=org3.id, user_id=admin3.id, role=UserRole.ADMIN)
    user_scope = Scope(organization_id=org3.id, user_id=user3.id, role=UserRole.USER)
    await w.upsert(admin_scope, old, HR_V1_TEXT)
    assert old.id in _ids(await w.raw_query(user_scope, Q))  # precondition

    rec = ListRecorder()
    assert await w.retrieve(user_scope, Q, rec) == []
    assert [e.kind for e in rec.events] == [UsageKind.EMBED_QUERY]


def _plant(w: World, namespace: str, doc: Document, chunk: int, text: str) -> None:
    w.index.namespaces.setdefault(namespace, {})[f"{doc.id}#{chunk}"] = IndexRecord(
        id=f"{doc.id}#{chunk}",
        values=fake_vector(Q, DIM),
        metadata={
            "doc_id": str(doc.id),
            "doc_version": 1,
            "filename": doc.filename,
            "chunk_index": chunk,
            "chunker_version": "sa-1",
            "embedding_model": "fake-embedding",
            "text": text,
        },
    )


# 22
async def test_foreign_or_personal_doc_ids_in_kb_namespace_are_dropped(world: World) -> None:
    w = world
    ns_a = w.org1.active_kb_namespace
    pa = _doc(
        w.org1,
        w.users["a"],
        "Mine.pdf",
        scope="personal",
        owner_user_id=w.users["a"].id,
        namespace=personal_namespace_for(w.org1.id, w.users["a"].id),
    )
    await w.add_doc(pa)
    _plant(w, ns_a, w.docs["travel2"], 9, "LEAK-ORG2")
    _plant(w, ns_a, pa, 0, "LEAK-PERSONAL")

    raw = await w.raw_query(w.scopes["a"], Q)
    assert {w.docs["travel2"].id, pa.id} <= _ids(raw)  # precondition

    got = await w.retrieve(w.scopes["a"], Q)
    assert w.docs["hr_v2"].id in _ids(got)
    assert not _ids(got) & {w.docs["travel2"].id, pa.id}
    assert not any("LEAK-" in m.text for m in got)


# 23
async def test_tampered_active_kb_namespace_is_refused(world: World, sessions: Sessions) -> None:
    w = world
    async with sessions() as s:
        await s.execute(
            update(Organization)
            .where(Organization.id == w.org2.id)
            .values(active_kb_namespace=w.org1.active_kb_namespace)
        )
        await s.commit()
    w.index.calls.clear()
    with pytest.raises(ScopeMismatchError):
        await w.retrieve(w.scopes["c"], Q)
    assert w.index.calls_of("query") == []


# 24
async def test_ready_ids_repository_contract(world: World) -> None:
    w = world
    pa = _doc(
        w.org1,
        w.users["a"],
        "Mine.pdf",
        scope="personal",
        owner_user_id=w.users["a"].id,
        namespace=personal_namespace_for(w.org1.id, w.users["a"].id),
    )
    await w.add_doc(pa)
    hr_v2, hr_v1, travel2 = (w.docs[k].id for k in ("hr_v2", "hr_v1", "travel2"))
    async with w.sessions() as s:
        repo = DocumentRepository(s)
        kb, personal = DocScope.KB, DocScope.PERSONAL
        assert await repo.ready_ids(
            w.scopes["a"], {hr_v2, hr_v1, travel2, uuid.uuid4()}, doc_scope=kb
        ) == {hr_v2}
        assert await repo.ready_ids(w.scopes["c"], {hr_v2, travel2}, doc_scope=kb) == {travel2}
        assert await repo.ready_ids(w.scopes["a"], {pa.id}, doc_scope=personal) == {pa.id}
        assert await repo.ready_ids(w.scopes["a"], {pa.id}, doc_scope=kb) == set()
        assert await repo.ready_ids(w.scopes["a2"], {pa.id}, doc_scope=personal) == set()
        assert await repo.ready_ids(w.scopes["a"], set(), doc_scope=kb) == set()
        with pytest.raises(TypeError):
            await repo.ready_ids(object(), {hr_v2}, doc_scope=kb)  # type: ignore[arg-type]
