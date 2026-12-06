"""Startup recovery end to end on a real database and the fakes (spec 2.4.9, plan E1-E12).

Eval cases of docs/plans/2.4.9-eval.md (EV id in each name or comment). Fixtures and helpers follow
test_admin_delete_db.py (copied, not imported). "Restart" is the app lifespan:
``async with env.app.router.lifespan_context(env.app)``. Every test ends with ``finish``: no
``failed`` row has vectors (NFR-2.4-04) and every index ``delete`` call names an interrupted
target's own namespace and ``<id>#`` prefix.
"""

import hashlib
import itertools
import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.deps import get_file_storage_dep
from app.core.errors import UpstreamUnavailableError
from app.core.scope import Scope
from app.core.security import create_access_token, create_admin_token, hash_password
from app.ingestion.chunker_factory import get_chunker
from app.ingestion.file_validation import detect_type
from app.main import create_app
from app.models import AuditLog, Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.jobs import JobContext
from app.providers.storage import StorageError
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.vectors import ChunkVector, VectorMatch, VectorRepository
from app.services.ingestion_job import IngestionPipeline, IngestOutcome, JobRepositories
from tests.fakes import TempDirFileStorage

pytestmark = [pytest.mark.integration, pytest.mark.startup_recovery]

BACKEND = Path(__file__).resolve().parents[2]
SEED = BACKEND / "seed_docs"
PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/admin/documents"
MESSAGE = "Processing was interrupted. Retry to try again."
MARKER = "Zebra quartz policy marker 7731."
MARKER_NAME = "Secret_Name_Marker.txt"
CODE = "Code_of_Conduct.pdf"
REMOTE = "Remote_Work_Guidelines.txt"
POLICY = "Policy.pdf"
CODE_BYTES = (SEED / CODE).read_bytes()
V1 = (SEED / "HR_Leave_Policy_v1.pdf").read_bytes()
V2 = (SEED / "HR_Leave_Policy_v2.pdf").read_bytes()
STARTUP_ID = re.compile(r"startup-[0-9a-f]{12}")


# -- test doubles ----------------------------------------------------------------------------------
class HookedIndex(InMemoryVectorIndex):
    def __init__(self, dimension: int = 3072) -> None:
        super().__init__(dimension)
        self.fail_prefixes: set[str] = set()

    async def delete_by_prefix(self, namespace: str, prefix: str) -> int:
        if prefix in self.fail_prefixes:
            raise UpstreamUnavailableError()
        return await super().delete_by_prefix(namespace, prefix)


class DelStorage(TempDirFileStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.fail_deletes = 0
        self.on_delete: Callable[[str], Awaitable[None]] | None = None

    async def delete(self, key: str) -> None:
        if self.on_delete is not None:
            await self.on_delete(key)
        if self.fail_deletes > 0:
            self.fail_deletes -= 1
            raise StorageError("simulated storage failure")
        await super().delete(key)


class _NoUsage:
    async def record(self, event: Any) -> None:
        return None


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
    def scope_b(self) -> Scope:
        return Scope(self.org_b.id, self.admin_b.id, UserRole.ADMIN)


@dataclass
class _Env:
    http: httpx.AsyncClient
    app: FastAPI
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed
    settings: Settings
    storage: DelStorage
    index: HookedIndex
    root: Path
    headers_a: dict[str, str]
    headers_b: dict[str, str]

    @property
    def kb_ns(self) -> str:
        return self.seed.org_a.active_kb_namespace

    @property
    def kb_ns_b(self) -> str:
        return self.seed.org_b.active_kb_namespace

    def stored_files(self) -> list[Path]:
        return [p for p in self.root.glob("*") if not p.name.endswith(".tmp")]


def _token_headers(settings: Settings, user: User, role: UserRole) -> dict[str, str]:
    access = create_access_token(
        settings, user_id=user.id, organization_id=user.organization_id, role=role
    )
    admin = create_admin_token(settings, user_id=user.id, organization_id=user.organization_id)
    return {"Authorization": f"Bearer {access}", "X-Admin-Token": admin}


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


@pytest.fixture
async def env(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[_Env]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    settings = get_settings()
    app = create_app()
    root = tmp_path / "store"
    storage = DelStorage(root)
    index = HookedIndex.from_settings(settings)
    app.state.vector_index = index
    app.state.file_storage = storage  # recovery reads app.state, not dependency overrides (A4)
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(
                http=client,
                app=app,
                sessions=sessions,
                seed=seeded,
                settings=settings,
                storage=storage,
                index=index,
                root=root,
                headers_a=_token_headers(settings, seeded.admin, UserRole.ADMIN),
                headers_b=_token_headers(settings, seeded.admin_b, UserRole.ADMIN),
            )
    finally:
        await app.state.db_engine.dispose()


# -- helpers ---------------------------------------------------------------------------------------
async def upload(
    env: _Env,
    name: str,
    data: bytes | None = None,
    *,
    headers: dict[str, str] | None = None,
    **form: str,
) -> uuid.UUID:
    payload = data if data is not None else (SEED / name).read_bytes()
    r = await env.http.post(
        URL,
        headers=headers or env.headers_a,
        files={"file": (name, payload, "application/octet-stream")},
        data={"category": "HR", **form},
    )
    assert r.status_code == 202, r.text
    return uuid.UUID(r.json()["id"])


async def read_row(env: _Env, doc_id: uuid.UUID) -> Document | None:
    async with env.sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one_or_none()


async def need_row(env: _Env, doc_id: uuid.UUID) -> Document:
    row = await read_row(env, doc_id)
    assert row is not None
    return row


async def set_status(env: _Env, doc_id: uuid.UUID, status: str) -> None:
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == doc_id).values(status=status))
        await s.commit()


def records_of(index: InMemoryVectorIndex, namespace: str, doc_id: uuid.UUID) -> dict[str, Any]:
    prefix = f"{doc_id}#"
    return {
        rid: rec
        for rid, rec in index.namespaces.get(namespace, {}).items()
        if rid.startswith(prefix)
    }


Snapshot = dict[str, tuple[list[float], dict[str, Any]]]


def snapshot_of(index: InMemoryVectorIndex, namespace: str, doc_id: uuid.UUID) -> Snapshot:
    return {
        rid: (list(rec.values), dict(rec.metadata))
        for rid, rec in records_of(index, namespace, doc_id).items()
    }


def namespace_snapshot(index: InMemoryVectorIndex, namespace: str) -> Snapshot:
    return {
        rid: (list(rec.values), dict(rec.metadata))
        for rid, rec in index.namespaces.get(namespace, {}).items()
    }


def without(snap: Snapshot, doc_ids: Sequence[uuid.UUID]) -> Snapshot:
    prefixes = tuple(f"{d}#" for d in doc_ids)
    return {rid: v for rid, v in snap.items() if not rid.startswith(prefixes)}


async def query_kb(
    env: _Env, values: Sequence[float], scope: Scope | None = None
) -> list[VectorMatch]:
    async with env.sessions() as s:
        repo = VectorRepository(s, env.index, dimension=env.settings.embedding_dim)
        return await repo.query(scope or env.seed.scope_admin, values, top_k=env.settings.top_k)


async def ready_filtered(env: _Env, matches: list[VectorMatch]) -> list[VectorMatch]:
    """The FS-3.2 guard, emulated: keep only matches whose document is ``ready`` in Postgres."""
    ids = {m.doc_id for m in matches}
    if not ids:
        return []
    async with env.sessions() as s:
        ready = set(
            (
                await s.execute(
                    select(Document.id).where(Document.id.in_(ids), Document.status == "ready")
                )
            ).scalars()
        )
    return [m for m in matches if m.doc_id in ready]


async def assert_top1_per_chunk(
    env: _Env, snap: Snapshot, doc_id: uuid.UUID, scope: Scope | None = None
) -> None:
    assert snap
    for rid, (values, md) in snap.items():
        index = int(rid.removeprefix(f"{doc_id}#"))
        kept = await ready_filtered(env, await query_kb(env, values, scope))
        assert kept and kept[0].doc_id == doc_id
        assert kept[0].chunk_index == index or kept[0].text == md["text"]


async def assert_no_match_of(
    env: _Env, snap: Snapshot, doc_id: uuid.UUID, scope: Scope | None = None
) -> None:
    for values, _md in snap.values():
        assert all(m.doc_id != doc_id for m in await query_kb(env, values, scope))


def assert_deletes_targeted(
    index: InMemoryVectorIndex, targets: Sequence[Document], since: int = 0
) -> None:
    """``since``: index of the first call to check (earlier calls are test setup)."""
    allowed = {(t.namespace, f"{t.id}#") for t in targets}
    for call in index.calls[since:]:
        if call.op != "delete":
            continue
        assert call.prefix and call.prefix.endswith("#")
        assert (call.namespace, call.prefix) in allowed, (call.namespace, call.prefix)


async def assert_failed_rows_have_no_vectors(env: _Env) -> None:
    async with env.sessions() as s:
        rows = list(
            (await s.execute(select(Document).where(Document.status == "failed"))).scalars()
        )
    for row in rows:
        assert records_of(env.index, row.namespace, row.id) == {}, row.id


async def finish(env: _Env, targets: Sequence[Document], since: int = 0) -> None:
    await assert_failed_rows_have_no_vectors(env)
    assert_deletes_targeted(env.index, targets, since)


def assert_files(env: _Env, row: Document, *, present: bool) -> None:
    keys = [row.raw_path] + ([row.text_path] if row.text_path else [])
    for key in keys:
        assert (env.root / key).exists() is present, key


async def restart(env: _Env) -> None:
    async with env.app.router.lifespan_context(env.app):
        pass


_positions = itertools.count(100)


def _vec(dim: int) -> list[float]:
    values = [0.0] * dim
    values[next(_positions)] = 1.0
    return values


async def make_inflight(
    env: _Env,
    scope: Scope,
    *,
    personal: bool = False,
    status: str = "processing",
    name: str | None = None,
    data: bytes = CODE_BYTES,
    vectors: int = 3,
    group_of: Document | None = None,
) -> Document:
    """A row a killed job left behind: raw file saved, status ``processing`` (or ``pending``)
    and ``vectors`` chunks upserted, as ``create_pending`` + ``mark_processing`` + upsert."""
    detected = detect_type(data, max_upload_mb=10)
    key = await env.storage.save(data)
    async with env.sessions() as s:
        docs = DocumentRepository(s)
        row = await docs.create_pending(
            scope,
            doc_scope=DocScope.PERSONAL if personal else DocScope.KB,
            filename=name or f"{uuid.uuid4().hex}.pdf",
            mime_type=detected.mime_type,
            size_bytes=len(data),
            content_hash=hashlib.sha256(data + uuid.uuid4().bytes).hexdigest(),
            raw_path=key,
            category=None,
            effective_date=None,
            version_group_id=group_of.version_group_id if group_of else None,
            version=group_of.version + 1 if group_of else 1,
        )
        if status == "processing":
            assert await docs.mark_processing(scope, row.id) is not None
        if status == "processing" and vectors:
            await VectorRepository(s, env.index, dimension=env.settings.embedding_dim).upsert(
                scope,
                row.id,
                [
                    ChunkVector(i, _vec(env.settings.embedding_dim), f"synthetic chunk {i}", 1)
                    for i in range(vectors)
                ],
                chunker_version="test",
                embedding_model="test-model",
            )
        await s.commit()
    got = await need_row(env, row.id)
    assert got.status == status
    return got


async def ready_doc(
    env: _Env, name: str, data: bytes | None = None, headers: dict[str, str] | None = None
) -> Document:
    doc_id = await upload(env, name, data, headers=headers)
    row = await need_row(env, doc_id)
    assert row.status == "ready" and row.text_path is not None
    assert len(records_of(env.index, row.namespace, row.id)) == row.chunk_count
    return row


def _pipeline(env: _Env) -> IngestionPipeline:
    ctx = JobContext("test-request", env.sessions)

    @asynccontextmanager
    async def units() -> AsyncIterator[JobRepositories]:
        async with ctx.session() as session:
            yield JobRepositories(
                documents=DocumentRepository(session),
                vectors=VectorRepository(session, env.index, dimension=env.settings.embedding_dim),
                usage=UsageLogRepository(session),
            )

    return IngestionPipeline(
        units,
        env.storage,
        FakeEmbeddingProvider.from_settings(env.settings),
        get_chunker(env.settings),
        batch_size=env.settings.embedding_batch_size,
    )


async def personal_ready(env: _Env, scope: Scope, filename: str, data: bytes) -> Document:
    detected = detect_type(data, max_upload_mb=10)
    key = await env.storage.save(data)
    async with env.sessions() as s:
        row = await DocumentRepository(s).create_pending(
            scope,
            doc_scope=DocScope.PERSONAL,
            filename=filename,
            mime_type=detected.mime_type,
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
            raw_path=key,
            category=None,
            effective_date=None,
        )
        await s.commit()
    assert await _pipeline(env).run(row.id) is IngestOutcome.READY
    return await need_row(env, row.id)


def _msgs(caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == message]


async def delete_audit_rows(env: _Env) -> list[AuditLog]:
    async with env.sessions() as s:
        stmt = select(AuditLog).where(AuditLog.action == "doc.delete")
        return list((await s.execute(stmt)).scalars())


# -- E1 / EV-01 ------------------------------------------------------------------------------------
async def test_AC_2_4_10_processing_with_vectors_becomes_failed_and_deleting_is_fully_deleted(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-01
    seed = env.seed
    d = await ready_doc(env, "Conduct_Copy.pdf", CODE_BYTES)
    snap_d = snapshot_of(env.index, d.namespace, d.id)
    probe = await FakeEmbeddingProvider.from_settings(env.settings).embed_query(
        "What is the gift limit per gift?", usage=_NoUsage()
    )
    before = await ready_filtered(env, await query_kb(env, probe))
    assert any(m.doc_id == d.id and m.page in (5, 6) for m in before), (
        "precondition: a page 5/6 chunk of the Code of Conduct ranks in the top-k"
    )
    await set_status(env, d.id, "deleting")
    p = await make_inflight(env, seed.scope_admin, name=CODE)
    snap_p = snapshot_of(env.index, p.namespace, p.id)
    assert len(snap_p) == 3 and snap_d
    first_p = next(iter(snap_p.values()))[0]
    assert (await query_kb(env, first_p))[0].doc_id == p.id  # retrievable before recovery
    caplog.set_level(logging.INFO)

    async with env.app.router.lifespan_context(env.app):
        # recovery has finished before the app serves
        after_p = await need_row(env, p.id)
        assert after_p.status == "failed" and after_p.error_message == MESSAGE
        assert records_of(env.index, p.namespace, p.id) == {}
        assert (env.root / p.raw_path).exists()
        assert await read_row(env, d.id) is None
        assert records_of(env.index, d.namespace, d.id) == {}
        assert_files(env, d, present=False)
        await assert_no_match_of(env, snap_p, p.id)
        await assert_no_match_of(env, snap_d, d.id)
        assert all(m.doc_id != d.id for m in await query_kb(env, probe))
    await finish(env, [p, d])


# -- E2 / EV-02 ------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["pending", "processing"])
async def test_pending_rows_and_interrupted_replace_leave_v1_ready(env: _Env, kind: str) -> None:
    v1 = await ready_doc(env, POLICY, V1)  # EV-02
    snap_v1 = snapshot_of(env.index, v1.namespace, v1.id)
    files_v1 = {k for k in (v1.raw_path, v1.text_path) if k}
    v2 = await make_inflight(
        env, env.seed.scope_admin, status=kind, name=POLICY, data=V2, vectors=2, group_of=v1
    )
    targets = [v2]
    snap_v2 = snapshot_of(env.index, v2.namespace, v2.id)
    if kind == "pending":
        other = await make_inflight(env, env.seed.scope_admin, status="pending", data=V2)
        targets.append(other)
        assert snap_v2 == {}
    else:
        first = next(iter(snap_v2.values()))[0]
        assert len(snap_v2) == 2 and (await query_kb(env, first))[0].doc_id == v2.id

    await restart(env)

    for row in targets:
        after = await need_row(env, row.id)
        assert after.status == "failed" and after.error_message == MESSAGE
        assert records_of(env.index, row.namespace, row.id) == {}
        assert sum(1 for c in env.index.calls_of("delete") if c.prefix == f"{row.id}#") == 1
    await assert_no_match_of(env, snap_v2, v2.id)
    after_v1 = await need_row(env, v1.id)
    assert after_v1.status == "ready"
    assert snapshot_of(env.index, v1.namespace, v1.id) == snap_v1
    assert all((env.root / k).exists() for k in files_v1)
    await assert_top1_per_chunk(env, snap_v1, v1.id)
    await finish(env, targets)


# -- E3 / EV-03 ------------------------------------------------------------------------------------
async def test_ready_failed_and_superseded_rows_are_untouched(env: _Env) -> None:  # EV-03
    a = await ready_doc(env, CODE)
    b = await ready_doc(env, REMOTE)
    scanned_id = await upload(env, "Scanned_Notice.pdf")
    failed = await need_row(env, scanned_id)
    assert failed.status == "failed"
    v1_id = await upload(env, POLICY, V1)
    v2_id = await upload(env, POLICY, V2, on_conflict="replace")
    v1, v2 = await need_row(env, v1_id), await need_row(env, v2_id)
    assert (v1.status, v2.status) == ("superseded", "ready")
    other_org = await ready_doc(env, CODE, headers=env.headers_b)
    rows = [a, b, failed, v1, v2, other_org]
    before_rows = {r.id: (r.status, r.error_message, r.updated_at) for r in rows}
    ns_a, ns_b = (
        namespace_snapshot(env.index, env.kb_ns),
        namespace_snapshot(env.index, env.kb_ns_b),
    )
    assert ns_a and ns_b
    files = {p.name for p in env.stored_files()}
    marks = len(env.index.calls)

    await restart(env)

    for r in rows:
        after = await need_row(env, r.id)
        assert (after.status, after.error_message, after.updated_at) == before_rows[r.id]
    assert namespace_snapshot(env.index, env.kb_ns) == ns_a
    assert namespace_snapshot(env.index, env.kb_ns_b) == ns_b
    assert {p.name for p in env.stored_files()} == files
    assert [c for c in env.index.calls[marks:] if c.op == "delete"] == []
    for r in (a, b, v2):
        await assert_top1_per_chunk(env, snapshot_of(env.index, r.namespace, r.id), r.id)
    await assert_top1_per_chunk(
        env, snapshot_of(env.index, other_org.namespace, other_org.id), other_org.id,
        env.seed.scope_b,
    )  # fmt: skip
    await finish(env, [], marks)


# -- E4 / EV-06 ------------------------------------------------------------------------------------
async def test_one_pipeline_recovers_kb_and_personal_rows_in_their_own_namespaces(
    env: _Env,
) -> None:  # EV-06
    seed = env.seed
    remote = (SEED / REMOTE).read_bytes()
    keep_kb = await ready_doc(env, REMOTE)
    keep_kb_b = await ready_doc(env, CODE, headers=env.headers_b)
    keep_u = await personal_ready(env, seed.scope_user, "Keep_U.txt", remote)
    keep_v = await personal_ready(env, seed.scope_v, "Keep_V.txt", remote)
    x1 = await make_inflight(env, seed.scope_admin)
    x2 = await make_inflight(env, seed.scope_user, personal=True)
    y1 = await ready_doc(env, REMOTE, headers=env.headers_b)
    y2 = await personal_ready(env, seed.scope_b, "Gone_B.txt", remote)
    await set_status(env, y1.id, "deleting")
    await set_status(env, y2.id, "deleting")
    targets = [x1, x2, y1, y2]
    assert x2.namespace == f"org_{seed.org_a.id}_user_{seed.user.id}"
    assert y2.namespace == f"org_{seed.org_b.id}_user_{seed.admin_b.id}"
    ids = [t.id for t in targets]
    namespaces = [env.kb_ns, env.kb_ns_b, x2.namespace, keep_v.namespace]
    expected = {ns: without(namespace_snapshot(env.index, ns), ids) for ns in namespaces}
    assert all(expected.values())  # non-target records exist in all four namespaces
    kept = [keep_kb, keep_kb_b, keep_u, keep_v]
    before_kept = {r.id: (r.status, r.updated_at) for r in kept}

    await restart(env)

    for ns in namespaces:
        assert namespace_snapshot(env.index, ns) == expected[ns]
    for x in (x1, x2):
        assert (await need_row(env, x.id)).status == "failed"
        assert records_of(env.index, x.namespace, x.id) == {}
    for y in (y1, y2):
        assert await read_row(env, y.id) is None
        assert records_of(env.index, y.namespace, y.id) == {}
        assert_files(env, y, present=False)
    for r in kept:
        after = await need_row(env, r.id)
        assert (after.status, after.updated_at) == before_kept[r.id]
        assert_files(env, r, present=True)
    for call in env.index.calls_of("delete"):
        owner = next(t for t in targets if call.prefix == f"{t.id}#")
        assert call.namespace == owner.namespace
    await finish(env, targets)


# -- E5 --------------------------------------------------------------------------------------------
async def test_resumed_kb_delete_writes_one_doc_delete_audit_row(env: _Env) -> None:
    seed = env.seed
    d = await ready_doc(env, CODE)
    mine = await personal_ready(env, seed.scope_user, "Mine.txt", (SEED / REMOTE).read_bytes())
    p = await make_inflight(env, seed.scope_admin)
    await set_status(env, d.id, "deleting")
    await set_status(env, mine.id, "deleting")
    assert await delete_audit_rows(env) == []

    await restart(env)

    rows = await delete_audit_rows(env)
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "doc.delete"
    assert row.actor_user_id == d.uploaded_by
    assert row.target_document_id == d.id
    assert row.detail == {"filename": d.filename, "version": d.version}
    assert row.request_id is not None and STARTUP_ID.fullmatch(row.request_id)
    assert await read_row(env, mine.id) is None
    assert (await need_row(env, p.id)).status == "failed"
    await finish(env, [d, mine, p])


# -- E6 / EV-04 ------------------------------------------------------------------------------------
async def test_vector_failure_leaves_row_processing_then_next_startup_recovers(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-04
    p = await make_inflight(env, env.seed.scope_admin)
    q = await make_inflight(env, env.seed.scope_admin)
    snap_p = snapshot_of(env.index, p.namespace, p.id)
    env.index.fail_prefixes = {f"{p.id}#"}
    caplog.set_level(logging.INFO)

    entered = False
    async with env.app.router.lifespan_context(env.app):
        entered = True
    assert entered

    after = await need_row(env, p.id)
    assert after.status == "processing" and after.error_message is None
    assert snapshot_of(env.index, p.namespace, p.id) == snap_p
    first = next(iter(snap_p.values()))[0]
    raw = await query_kb(env, first)
    assert any(m.doc_id == p.id for m in raw)
    assert all(m.doc_id != p.id for m in await ready_filtered(env, raw))
    after_q = await need_row(env, q.id)
    assert after_q.status == "failed" and records_of(env.index, q.namespace, q.id) == {}
    warnings = _msgs(caplog, "startup recovery item failed")
    assert len(warnings) == 1 and warnings[0].__dict__["action"] == "mark_failed"
    await assert_failed_rows_have_no_vectors(env)

    env.index.fail_prefixes = set()
    await restart(env)

    again = await need_row(env, p.id)
    assert again.status == "failed" and again.error_message == MESSAGE
    assert records_of(env.index, p.namespace, p.id) == {}
    await assert_no_match_of(env, snap_p, p.id)
    await finish(env, [p, q])


# -- E7 / EV-05 ------------------------------------------------------------------------------------
async def test_failed_resumed_delete_stays_deleting_and_next_startup_completes(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-05 (file step)
    d = await ready_doc(env, CODE)
    await set_status(env, d.id, "deleting")
    env.storage.fail_deletes = 1
    caplog.set_level(logging.INFO)

    await restart(env)

    after = await need_row(env, d.id)
    assert after.status == "deleting"
    assert records_of(env.index, d.namespace, d.id) == {}
    assert_files(env, d, present=True)
    warnings = _msgs(caplog, "startup recovery item failed")
    assert len(warnings) == 1
    assert warnings[0].__dict__["action"] == "resume_delete"
    assert warnings[0].__dict__["error_type"] == "StorageError"
    await assert_failed_rows_have_no_vectors(env)

    await restart(env)

    assert await read_row(env, d.id) is None
    assert_files(env, d, present=False)
    assert len(await delete_audit_rows(env)) == 1
    await finish(env, [d])


async def test_failed_vector_step_on_resumed_delete_stays_deleting_and_completes(
    env: _Env,
) -> None:  # EV-05 (vector step)
    d = await ready_doc(env, CODE)
    snap = snapshot_of(env.index, d.namespace, d.id)
    await set_status(env, d.id, "deleting")
    env.index.fail_prefixes = {f"{d.id}#"}

    await restart(env)

    assert (await need_row(env, d.id)).status == "deleting"
    assert snapshot_of(env.index, d.namespace, d.id) == snap
    for values, _md in snap.values():
        raw = await query_kb(env, values)
        assert any(m.doc_id == d.id for m in raw)
        assert all(m.doc_id != d.id for m in await ready_filtered(env, raw))
    await assert_failed_rows_have_no_vectors(env)

    env.index.fail_prefixes = set()
    await restart(env)

    assert await read_row(env, d.id) is None
    assert records_of(env.index, d.namespace, d.id) == {}
    assert_files(env, d, present=False)
    await assert_no_match_of(env, snap, d.id)
    await finish(env, [d])


# -- E8 / EV-09 ------------------------------------------------------------------------------------
async def test_recovered_document_can_be_retried_to_ready(env: _Env) -> None:  # EV-09
    p = await make_inflight(env, env.seed.scope_admin, name=CODE)
    await restart(env)
    row = await need_row(env, p.id)
    assert row.status == "failed" and row.raw_path == p.raw_path
    assert (env.root / row.raw_path).exists()

    r = await env.http.post(f"{URL}/{p.id}/retry", headers=env.headers_a)

    assert r.status_code == 202, r.text
    done = await need_row(env, p.id)
    assert done.status == "ready" and done.error_message is None
    assert (
        done.chunk_count and len(records_of(env.index, done.namespace, done.id)) == done.chunk_count
    )
    await assert_top1_per_chunk(env, snapshot_of(env.index, done.namespace, done.id), done.id)
    await finish(env, [p])


# -- E9 / EV-05 ------------------------------------------------------------------------------------
async def test_superseded_cascade_counts_as_already_done(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-05
    v1_id = await upload(env, POLICY, V1)
    v2_id = await upload(env, POLICY, V2, on_conflict="replace")
    v1, v2 = await need_row(env, v1_id), await need_row(env, v2_id)
    assert (v1.status, v2.status) == ("superseded", "ready")
    await set_status(env, v1.id, "deleting")
    await set_status(env, v2.id, "deleting")
    caplog.set_level(logging.INFO)
    caplog.clear()

    await restart(env)

    for row in (v1, v2):
        assert await read_row(env, row.id) is None
        assert records_of(env.index, row.namespace, row.id) == {}
        assert_files(env, row, present=False)
    assert env.stored_files() == []
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    finished = _msgs(caplog, "startup recovery finished")
    assert len(finished) == 1
    extra = finished[0].__dict__
    assert extra["errors"] == 0
    assert (extra["deletes_resumed"], extra["already_gone"]) == (1, 1)
    audits = await delete_audit_rows(env)
    assert [a.target_document_id for a in audits] == [v2.id]
    await finish(env, [v1, v2])


# -- E10 / EV-06 -----------------------------------------------------------------------------------
async def test_uploader_scope_is_used_and_other_org_untouched(env: _Env) -> None:  # EV-06
    a_ready = await ready_doc(env, CODE)
    b_ready = await ready_doc(env, CODE, headers=env.headers_b)
    b_proc = await make_inflight(env, env.seed.scope_b, name=CODE)
    ns_a = namespace_snapshot(env.index, env.kb_ns)
    a_before = (await need_row(env, a_ready.id)).updated_at
    b_before = (await need_row(env, b_ready.id)).updated_at
    marks = len(env.index.calls)

    await restart(env)

    after = await need_row(env, b_proc.id)
    assert after.status == "failed" and after.namespace == env.kb_ns_b
    assert records_of(env.index, env.kb_ns_b, b_proc.id) == {}
    a_row = await need_row(env, a_ready.id)
    assert (a_row.status, a_row.updated_at) == ("ready", a_before)
    assert (await need_row(env, b_ready.id)).updated_at == b_before
    assert namespace_snapshot(env.index, env.kb_ns) == ns_a
    assert all(c.namespace != env.kb_ns for c in env.index.calls[marks:])
    await finish(env, [b_proc])


# -- EV-07 -----------------------------------------------------------------------------------------
async def test_corrupted_namespace_row_stays_processing_and_other_rows_recover(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-07
    b_ready = await ready_doc(env, REMOTE, headers=env.headers_b)
    assert records_of(env.index, env.kb_ns_b, b_ready.id)
    x = await make_inflight(env, env.seed.scope_admin, vectors=2)
    y = await make_inflight(env, env.seed.scope_admin)
    snap_x = snapshot_of(env.index, x.namespace, x.id)
    assert len(snap_x) == 2
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == x.id).values(namespace=env.kb_ns_b))
        await s.commit()
    snap_b = namespace_snapshot(env.index, env.kb_ns_b)
    marks = len(env.index.calls)
    caplog.set_level(logging.INFO)

    entered = False
    async with env.app.router.lifespan_context(env.app):
        entered = True
    assert entered

    assert (await need_row(env, x.id)).status == "processing"
    assert snapshot_of(env.index, env.kb_ns, x.id) == snap_x
    assert namespace_snapshot(env.index, env.kb_ns_b) == snap_b
    assert not [
        c for c in env.index.calls[marks:] if c.namespace == env.kb_ns_b and c.prefix == f"{x.id}#"
    ]
    warnings = _msgs(caplog, "startup recovery item failed")
    assert len(warnings) == 1
    assert warnings[0].__dict__["action"] == "mark_failed"
    assert warnings[0].__dict__["error_type"] == "ScopeMismatchError"
    after_y = await need_row(env, y.id)
    assert after_y.status == "failed" and records_of(env.index, y.namespace, y.id) == {}
    await finish(env, [y])


# -- E11 / EV-10 -----------------------------------------------------------------------------------
async def test_recovery_logs_ids_and_counts_only_with_startup_request_id(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-10
    paragraphs = [
        f"Paragraph {i} describes policy item number {i} with distinct words zeta{i} alpha{i} "
        f"beta{i} gamma{i} delta{i} covering the topic in plain detail for all staff members."
        for i in range(30)
    ]
    text = "\n\n".join([*paragraphs, MARKER]).encode()
    d = await ready_doc(env, MARKER_NAME, text)
    await set_status(env, d.id, "deleting")
    p = await make_inflight(env, env.seed.scope_admin, name="Second_" + MARKER_NAME, data=text)
    keys = [d.raw_path, d.text_path, p.raw_path]
    caplog.set_level(logging.INFO)
    caplog.clear()

    await restart(env)

    started = _msgs(caplog, "startup recovery started")
    finished = _msgs(caplog, "startup recovery finished")
    assert len(started) == 1 and len(finished) == 1
    extra = finished[0].__dict__
    assert (extra["marked_failed"], extra["deletes_resumed"], extra["errors"]) == (1, 1, 0)
    assert caplog.records
    for rec in caplog.records:
        hay = logging.Formatter().format(rec) + repr(vars(rec))
        assert MARKER not in hay and "Zebra quartz" not in hay and "Secret_Name_Marker" not in hay
        assert not any(k and k in hay for k in keys)
        if rec.name.startswith("app"):
            assert str(rec.__dict__["_ei_request_id"]).startswith("startup-"), rec.getMessage()
    await finish(env, [d, p])


# -- E12 / EV-03 -----------------------------------------------------------------------------------
async def test_no_interrupted_rows_is_a_no_op(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-03
    rows = [await ready_doc(env, CODE), await ready_doc(env, REMOTE)]
    before = {r.id: (r.status, r.error_message, r.updated_at) for r in rows}
    marks = len(env.index.calls)
    caplog.set_level(logging.INFO)
    caplog.clear()

    await restart(env)

    assert [c for c in env.index.calls[marks:] if c.op == "delete"] == []
    for r in rows:
        after = await need_row(env, r.id)
        assert (after.status, after.error_message, after.updated_at) == before[r.id]
    finished = _msgs(caplog, "startup recovery finished")
    assert len(finished) == 1
    extra = finished[0].__dict__
    for key in ("marked_failed", "deletes_resumed", "already_gone", "skipped", "errors"):
        assert extra[key] == 0, key
    await finish(env, [])
