"""The Replace swap in the background job against a real database and the fakes (spec 2.4.5).

Plan tests J1-J12 and E1, with the eval cases of docs/plans/2.4.5-eval.md (EV id in each name or
comment). Fixtures and helpers follow test_ingestion_job_db.py (copied, not imported), with
test-only helpers ``ready_filtered`` (the FS-3.2 ready guard, emulated: plan A1),
``assert_version_invariants`` and ``HookedIndex.before_delete``.
"""

import hashlib
import logging
import math
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.deps import get_file_storage_dep, provide_job_runner
from app.core.errors import UpstreamUnavailableError
from app.core.scope import Scope
from app.core.security import create_access_token, create_admin_token, hash_password
from app.ingestion.chunker import Chunk, Chunker
from app.ingestion.file_validation import detect_type
from app.ingestion.parsing import parse_document
from app.ingestion.structure_aware_chunker import StructureAwareChunker
from app.main import create_app
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.jobs import JobContext
from app.providers.vectors import IndexRecord
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.vectors import VectorMatch, VectorRepository
from app.services.ingestion import IngestionService, UploadRequest
from app.services.ingestion_job import (
    JOB_FAILED_MESSAGE,
    JOB_UPSTREAM_FAILED_MESSAGE,
    IngestionPipeline,
    IngestOutcome,
    JobRepositories,
)
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]
SEED = BACKEND / "seed_docs"
PW = "correct-horse-battery"  # pragma: allowlist secret
V1 = (SEED / "HR_Leave_Policy_v1.pdf").read_bytes()
V2 = (SEED / "HR_Leave_Policy_v2.pdf").read_bytes()
NAME = "Policy.pdf"
MARKER = "Zebra quartz policy marker 7731."
MARKER_NAME = "Secret_Name_Marker.txt"


# -- test doubles ----------------------------------------------------------------------------------
class HookedEmbeddings(FakeEmbeddingProvider):
    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.before: Callable[[int], Awaitable[None]] | None = None
        self.fail_on_call: int | None = None
        self.count = 0

    async def embed_documents(self, texts: Sequence[str], *, usage: Any) -> list[list[float]]:
        self.count += 1
        if self.before is not None:
            await self.before(self.count)
        if self.fail_on_call == self.count:
            raise RuntimeError("upstream down")
        return await super().embed_documents(texts, usage=usage)


class HookedIndex(InMemoryVectorIndex):
    def __init__(self, dimension: int = 3072) -> None:
        super().__init__(dimension)
        self.before_upsert: Callable[[], Awaitable[None]] | None = None
        self.after_upsert: Callable[[], Awaitable[None]] | None = None
        self.before_delete: Callable[[str, str], Awaitable[None]] | None = None

    async def upsert(self, namespace: str, records: Sequence[IndexRecord]) -> None:
        if self.before_upsert is not None:
            await self.before_upsert()
        await super().upsert(namespace, records)
        if self.after_upsert is not None:
            await self.after_upsert()

    async def delete_by_prefix(self, namespace: str, prefix: str) -> int:
        if self.before_delete is not None:
            await self.before_delete(namespace, prefix)
        return await super().delete_by_prefix(namespace, prefix)


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User
    user_b: User
    admin_b: User

    @property
    def scope_admin(self) -> Scope:
        return Scope(self.org_a.id, self.admin.id, UserRole.ADMIN)

    @property
    def scope_user(self) -> Scope:
        return Scope(self.org_a.id, self.user.id, UserRole.USER)

    @property
    def scope_user_b(self) -> Scope:
        return Scope(self.org_a.id, self.user_b.id, UserRole.USER)

    @property
    def scope_admin_b(self) -> Scope:
        return Scope(self.org_b.id, self.admin_b.id, UserRole.ADMIN)


@dataclass
class _Env:
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed
    settings: Settings
    storage: TempDirFileStorage
    embeddings: HookedEmbeddings
    index: HookedIndex
    root: Path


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

    admin, user, user_b, admin_b = (
        _mk(org_a, "admin"),
        _mk(org_a, "user"),
        _mk(org_a, "user"),
        _mk(org_b, "admin"),
    )
    async with sessions() as s:
        for obj in (org_a, org_b, admin, user, user_b, admin_b):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, admin, user, user_b, admin_b)


@pytest.fixture
def env(sessions: async_sessionmaker[AsyncSession], seeded: _Seed, tmp_path: Path) -> _Env:
    settings = get_settings()
    root = tmp_path / "store"
    return _Env(
        sessions=sessions,
        seed=seeded,
        settings=settings,
        storage=TempDirFileStorage(root),
        embeddings=HookedEmbeddings.from_settings(settings),
        index=HookedIndex.from_settings(settings),
        root=root,
    )


# -- helpers ---------------------------------------------------------------------------------------
def small_chunker() -> StructureAwareChunker:
    return StructureAwareChunker(min_tokens=20, max_tokens=40, overlap_tokens=5)


def kb_ns(seed: _Seed) -> str:
    return seed.org_a.active_kb_namespace


def personal_ns(org: Organization, user: User) -> str:
    return f"org_{org.id}_user_{user.id}"


async def pending_doc(
    env: _Env,
    scope: Scope,
    doc_scope: DocScope,
    filename: str,
    data: bytes,
    *,
    version_group_id: uuid.UUID | None = None,
    version: int = 1,
) -> Document:
    detected = detect_type(data, max_upload_mb=10)
    key = await env.storage.save(data)
    async with env.sessions() as s:
        row = await DocumentRepository(s).create_pending(
            scope,
            doc_scope=doc_scope,
            filename=filename,
            mime_type=detected.mime_type,
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
            raw_path=key,
            category=None,
            effective_date=None,
            version_group_id=version_group_id,
            version=version,
        )
        await s.commit()
        return row


def make_pipeline(
    env: _Env, *, batch_size: int = 2, chunker: Chunker | None = None
) -> IngestionPipeline:
    ctx = JobContext("test-request", env.sessions)
    settings = env.settings

    @asynccontextmanager
    async def units() -> AsyncIterator[JobRepositories]:
        async with ctx.session() as session:
            yield JobRepositories(
                documents=DocumentRepository(session),
                vectors=VectorRepository(session, env.index, dimension=settings.embedding_dim),
                usage=UsageLogRepository(session),
            )

    return IngestionPipeline(
        units,
        env.storage,
        env.embeddings,
        chunker or small_chunker(),
        batch_size=batch_size,
    )


async def read_row(env: _Env, doc_id: uuid.UUID) -> Document:
    async with env.sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()


async def set_status(env: _Env, doc_id: uuid.UUID, status: str) -> None:
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == doc_id).values(status=status))
        await s.commit()


def records_of(
    index: InMemoryVectorIndex, namespace: str, doc_id: uuid.UUID
) -> dict[int, IndexRecord]:
    prefix = f"{doc_id}#"
    return {
        int(rid.removeprefix(prefix)): rec
        for rid, rec in index.namespaces.get(namespace, {}).items()
        if rid.startswith(prefix)
    }


Snapshot = dict[str, tuple[list[float], dict[str, Any]]]


def snapshot_of(index: InMemoryVectorIndex, namespace: str, doc_id: uuid.UUID) -> Snapshot:
    prefix = f"{doc_id}#"
    return {
        rid: (list(rec.values), dict(rec.metadata))
        for rid, rec in index.namespaces.get(namespace, {}).items()
        if rid.startswith(prefix)
    }


def namespace_snapshot(index: InMemoryVectorIndex, namespace: str) -> Snapshot:
    return {
        rid: (list(rec.values), dict(rec.metadata))
        for rid, rec in index.namespaces.get(namespace, {}).items()
    }


def chunks_of(env: _Env, data: bytes) -> list[Chunk]:
    mime = detect_type(data, max_upload_mb=10).mime_type
    return small_chunker().split(parse_document(mime, data))


async def query_kb(
    env: _Env, values: Sequence[float], top_k: int = 10, scope: Scope | None = None
) -> list[VectorMatch]:
    async with env.sessions() as s:
        repo = VectorRepository(s, env.index, dimension=env.settings.embedding_dim)
        return await repo.query(scope or env.seed.scope_admin, values, top_k=top_k)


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


async def assert_version_invariants(
    env: _Env, *, leftover_ok: frozenset[uuid.UUID] = frozenset()
) -> None:
    await _invariants(env.sessions, env.index, leftover_ok=leftover_ok)


async def _invariants(
    sessions: async_sessionmaker[AsyncSession],
    index: InMemoryVectorIndex,
    *,
    leftover_ok: frozenset[uuid.UUID] = frozenset(),
) -> None:
    async with sessions() as s:
        rows = list((await s.execute(select(Document))).scalars())
    ready: dict[uuid.UUID, int] = defaultdict(int)
    for row in rows:
        count = len(records_of(index, row.namespace, row.id))
        if row.status == "ready":
            ready[row.version_group_id] += 1
            assert count == row.chunk_count, (row.id, count, row.chunk_count)
        elif (row.status == "superseded" and row.id not in leftover_ok) or row.status == "failed":
            assert count == 0, (row.id, count)
    assert all(n <= 1 for n in ready.values()), dict(ready)


@dataclass
class _Pair:
    v1: Document
    v2: Document
    chunks1: list[Chunk]
    chunks2: list[Chunk]


async def arrange(env: _Env) -> _Pair:
    """v1 run to ``ready`` through the pipeline; v2 created as version 2 of the same group."""
    admin = env.seed.scope_admin
    first = await pending_doc(env, admin, DocScope.KB, NAME, V1)
    assert await make_pipeline(env).run(first.id) is IngestOutcome.READY
    v1 = await read_row(env, first.id)
    v2 = await pending_doc(
        env, admin, DocScope.KB, NAME, V2, version_group_id=v1.version_group_id, version=2
    )
    chunks1, chunks2 = chunks_of(env, V1), chunks_of(env, V2)
    env.embeddings.count = 0  # hooks and fail_on_call count v2's embed calls only
    assert math.ceil(len(chunks2) / 2) >= 3  # not vacuous: at least three batches
    assert v1.chunk_count == len(chunks1)
    return _Pair(v1, v2, chunks1, chunks2)


def _haystack(record: logging.LogRecord) -> str:
    return logging.Formatter().format(record) + repr(vars(record))


# -- J1 / EV-01 ------------------------------------------------------------------------------------
async def test_AC_2_4_05_while_v2_processing_queries_still_hit_v1(env: _Env) -> None:  # EV-01
    pair = await arrange(env)
    v1, v2 = pair.v1, pair.v2
    ns = kb_ns(env.seed)
    snap = snapshot_of(env.index, ns, v1.id)
    assert len(snap) == v1.chunk_count
    vec0 = list(records_of(env.index, ns, v1.id)[0].values)
    v1_texts = {c.text for c in pair.chunks1}
    changed = next(c for c in pair.chunks2 if c.text not in v1_texts)
    n2 = len(pair.chunks2)
    last_upsert = math.ceil(n2 / 2)
    probes = 0
    upserts_done = 0

    async def probe() -> None:
        nonlocal probes
        probes += 1
        r1, r2 = await read_row(env, v1.id), await read_row(env, v2.id)
        assert (r1.status, r1.superseded_by) == ("ready", None)
        assert r2.status == "processing"
        assert snapshot_of(env.index, ns, v1.id) == snap
        kept = await ready_filtered(env, await query_kb(env, vec0))
        assert kept and kept[0].doc_id == v1.id
        assert {m.doc_id for m in kept} == {v1.id}

    async def before_embed(_n: int) -> None:
        await probe()

    async def before_upsert() -> None:
        await probe()

    async def after_upsert() -> None:
        nonlocal upserts_done
        upserts_done += 1
        await probe()
        if upserts_done == last_upsert:
            # non-vacuous: v2 is fully in the namespace, and only the ready guard hides it
            assert len(records_of(env.index, ns, v2.id)) == n2
            own = list(records_of(env.index, ns, v2.id)[changed.index].values)
            raw = await query_kb(env, own)
            assert any(m.doc_id == v2.id and m.text == changed.text for m in raw)
            assert {m.doc_id for m in await ready_filtered(env, raw)} <= {v1.id}

    env.embeddings.before = before_embed
    env.index.before_upsert = before_upsert
    env.index.after_upsert = after_upsert
    assert await make_pipeline(env).run(v2.id) is IngestOutcome.READY
    assert probes >= 6
    assert upserts_done == last_upsert
    await assert_version_invariants(env)


# -- J2 / EV-02 / EV-08 (D7) -----------------------------------------------------------------------
def _casual_page2(chunks: list[Chunk]) -> Chunk | None:
    return next((c for c in chunks if c.page == 2 and "casual" in c.text.lower()), None)


async def test_AC_2_4_05_after_ready_only_v2_vectors_exist_v1_superseded(env: _Env) -> None:
    pair = await arrange(env)  # EV-02
    v1, v2 = pair.v1, pair.v2
    ns = kb_ns(env.seed)
    top_k = env.settings.top_k
    v1_page2, v2_page2 = _casual_page2(pair.chunks1), _casual_page2(pair.chunks2)
    assert v1_page2 is not None, "precondition: v1 page 2 has a 'casual' chunk"
    assert v2_page2 is not None, "precondition: v2 page 2 has a 'casual' chunk"
    snap = snapshot_of(env.index, ns, v1.id)
    probe_vec = list(records_of(env.index, ns, v1.id)[v1_page2.index].values)
    before = await ready_filtered(env, await query_kb(env, probe_vec, top_k))
    assert before and before[0].doc_id == v1.id and before[0].text == v1_page2.text  # precheck
    assert env.index.calls_of("delete") == []

    assert await make_pipeline(env).run(v2.id) is IngestOutcome.READY

    row1, row2 = await read_row(env, v1.id), await read_row(env, v2.id)
    assert row2.status == "ready" and row2.chunk_count == len(pair.chunks2)
    assert (row1.status, row1.superseded_by) == ("superseded", v2.id)
    assert env.index.ids(ns) == {f"{v2.id}#{i}" for i in range(row2.chunk_count or 0)}
    deletes = env.index.calls_of("delete")
    assert [(c.namespace, c.prefix) for c in deletes] == [(ns, f"{v1.id}#")]
    assert (env.root / row1.raw_path).exists()
    assert row1.text_path is not None and (env.root / row1.text_path).exists()
    for values, _md in snap.values():
        assert all(m.doc_id != v1.id for m in await query_kb(env, values, top_k))
    after = await ready_filtered(env, await query_kb(env, probe_vec, top_k))
    assert any(m.doc_version == 2 and m.page == 2 and "casual" in m.text.lower() for m in after)
    assert after and all(m.doc_version == 2 for m in after)
    records = records_of(env.index, ns, v2.id)
    for rec in records.values():  # D7
        assert rec.metadata["doc_id"] == str(v2.id)
        assert rec.metadata["doc_version"] == 2
        assert rec.metadata["filename"] == v1.filename == NAME
    await assert_version_invariants(env)


# -- J3 / EV-03 ------------------------------------------------------------------------------------
async def test_NFR_2_4_03_no_gap_at_swap(env: _Env) -> None:  # EV-03
    pair = await arrange(env)
    v1, v2 = pair.v1, pair.v2
    ns = kb_ns(env.seed)
    seen: list[str] = []

    async def before_delete(namespace: str, prefix: str) -> None:
        assert (namespace, prefix) == (ns, f"{v1.id}#")
        seen.append(prefix)
        r1, r2 = await read_row(env, v1.id), await read_row(env, v2.id)
        assert (r1.status, r2.status) == ("superseded", "ready")
        assert len(records_of(env.index, ns, v2.id)) == r2.chunk_count == len(pair.chunks2)
        rec = records_of(env.index, ns, v2.id)[0]
        kept = await ready_filtered(env, await query_kb(env, list(rec.values)))
        assert kept and kept[0].doc_id == v2.id
        await assert_version_invariants(env, leftover_ok=frozenset({v1.id}))

    env.index.before_delete = before_delete
    assert await make_pipeline(env).run(v2.id) is IngestOutcome.READY
    assert seen == [f"{v1.id}#"]
    await assert_version_invariants(env)


# -- J4 + J5 / EV-04 -------------------------------------------------------------------------------
@pytest.mark.parametrize("case", ["embed", "swap", "upsert"])
async def test_AC_2_4_05_failing_v2_leaves_v1_ready_and_untouched(
    env: _Env, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:  # EV-04 (J4 embed, J5 swap)
    pair = await arrange(env)
    v1, v2 = pair.v1, pair.v2
    ns = kb_ns(env.seed)
    snap = snapshot_of(env.index, ns, v1.id)
    exc_type: type[BaseException]
    if case == "embed":
        env.embeddings.fail_on_call = 2
        exc_type, message = RuntimeError, JOB_FAILED_MESSAGE
    elif case == "swap":

        async def boom(self: DocumentRepository, *a: Any, **kw: Any) -> list[uuid.UUID]:
            raise RuntimeError("db gone")

        monkeypatch.setattr(DocumentRepository, "supersede_older_versions", boom)
        exc_type, message = RuntimeError, JOB_FAILED_MESSAGE
    else:
        calls = 0

        async def before_upsert() -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise UpstreamUnavailableError()

        env.index.before_upsert = before_upsert
        exc_type, message = UpstreamUnavailableError, JOB_UPSTREAM_FAILED_MESSAGE

    with pytest.raises(exc_type):
        await make_pipeline(env).run(v2.id)

    row2, row1 = await read_row(env, v2.id), await read_row(env, v1.id)
    assert row2.status == "failed" and row2.error_message == message
    assert records_of(env.index, ns, v2.id) == {}
    assert (row1.status, row1.version, row1.superseded_by) == ("ready", 1, None)
    assert snapshot_of(env.index, ns, v1.id) == snap
    deletes = env.index.calls_of("delete")
    assert deletes and all(c.prefix == f"{v2.id}#" for c in deletes)
    top_k = env.settings.top_k
    texts = {c.index: c.text for c in pair.chunks1}
    for rid, (values, _md) in snap.items():
        i = int(rid.removeprefix(f"{v1.id}#"))
        kept = await ready_filtered(env, await query_kb(env, values, top_k))
        assert kept[0].doc_id == v1.id
        assert kept[0].chunk_index == i or kept[0].text == texts[i]
    await assert_version_invariants(env)


# -- J6 / EV-07 ------------------------------------------------------------------------------------
async def test_old_vector_cleanup_failure_after_swap_keeps_v2_ready_and_logs(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-07, EV-10
    pair = await arrange(env)
    v1, v2 = pair.v1, pair.v2
    ns = kb_ns(env.seed)
    snap = snapshot_of(env.index, ns, v1.id)

    async def before_delete(namespace: str, prefix: str) -> None:
        raise UpstreamUnavailableError()

    env.index.before_delete = before_delete
    caplog.set_level(logging.INFO)
    assert await make_pipeline(env).run(v2.id) is IngestOutcome.READY

    row1, row2 = await read_row(env, v1.id), await read_row(env, v2.id)
    assert row2.status == "ready"
    assert len(records_of(env.index, ns, v2.id)) == row2.chunk_count
    assert (row1.status, row1.superseded_by) == ("superseded", v2.id)
    values = next(iter(snap.values()))[0]
    raw = await query_kb(env, values)
    assert any(m.doc_id == v1.id for m in raw)  # leftovers exist
    kept = await ready_filtered(env, raw)
    assert all(m.doc_id != v1.id for m in kept)
    assert kept and kept[0].doc_id == v2.id
    warnings = [r for r in caplog.records if r.getMessage() == "superseded vectors cleanup failed"]
    assert len(warnings) == 1
    w = warnings[0]
    assert w.levelno == logging.WARNING
    assert w.__dict__["doc_id"] == str(v2.id)
    assert w.__dict__["superseded_doc_id"] == str(v1.id)
    assert w.__dict__["error_type"] == "UpstreamUnavailableError"
    assert not [r for r in caplog.records if r.getMessage() == "ingestion failed"]
    for r in caplog.records:
        hay = _haystack(r)
        assert NAME not in hay and pair.chunks2[0].text not in hay
    await assert_version_invariants(env, leftover_ok=frozenset({v1.id}))


# -- J7 --------------------------------------------------------------------------------------------
async def test_swap_supersedes_older_failed_versions_too(env: _Env) -> None:  # EV-06
    pair = await arrange(env)  # v1 ready, v2 pending (version 2)
    v1, v2 = pair.v1, pair.v2
    ns = kb_ns(env.seed)
    await set_status(env, v2.id, "failed")
    v3 = await pending_doc(
        env,
        env.seed.scope_admin,
        DocScope.KB,
        NAME,
        V2 + b"\n",
        version_group_id=v1.version_group_id,
        version=3,
    )
    assert await make_pipeline(env).run(v3.id) is IngestOutcome.READY
    for old in (v1, v2):
        row = await read_row(env, old.id)
        assert (row.status, row.superseded_by) == ("superseded", v3.id)
    assert {(c.namespace, c.prefix) for c in env.index.calls_of("delete")} == {
        (ns, f"{v1.id}#"),
        (ns, f"{v2.id}#"),
    }
    row3 = await read_row(env, v3.id)
    assert env.index.ids(ns) == {f"{v3.id}#{i}" for i in range(row3.chunk_count or 0)}
    await assert_version_invariants(env)


# -- J8 --------------------------------------------------------------------------------------------
async def test_old_version_in_deleting_is_left_to_the_delete_flow(env: _Env) -> None:  # EV-06
    pair = await arrange(env)
    v1, v2 = pair.v1, pair.v2

    async def delete_v1_on_first(n: int) -> None:
        if n == 1:
            await set_status(env, v1.id, "deleting")

    env.embeddings.before = delete_v1_on_first
    assert await make_pipeline(env).run(v2.id) is IngestOutcome.READY
    row1 = await read_row(env, v1.id)
    assert (row1.status, row1.superseded_by) == ("deleting", None)
    assert (await read_row(env, v2.id)).status == "ready"
    assert env.index.calls_of("delete") == []
    await assert_version_invariants(env)


# -- J9 --------------------------------------------------------------------------------------------
async def test_upload_without_older_versions_supersedes_nothing(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, NAME, V1)
    assert await make_pipeline(env).run(doc.id) is IngestOutcome.READY
    assert env.index.calls_of("delete") == []
    async with env.sessions() as s:
        rows = list((await s.execute(select(Document))).scalars())
    assert [r.status for r in rows] == ["ready"]
    ready = [r for r in caplog.records if r.getMessage() == "ingestion ready"]
    assert len(ready) == 1 and ready[0].__dict__["superseded"] == 0
    await assert_version_invariants(env)


# -- J10 / EV-05 / EV-08 ---------------------------------------------------------------------------
async def test_personal_scope_replace_swaps_in_owner_namespace_only(env: _Env) -> None:
    seed = env.seed  # one pipeline for both scopes
    mine = await pending_doc(env, seed.scope_user, DocScope.PERSONAL, "Mine.pdf", V1)
    assert await make_pipeline(env).run(mine.id) is IngestOutcome.READY
    other_data = (BACKEND / "eval" / "uploads" / "Project_Brief_Alpha.pdf").read_bytes()
    theirs = await pending_doc(env, seed.scope_user_b, DocScope.PERSONAL, "Mine.pdf", other_data)
    assert await make_pipeline(env).run(theirs.id) is IngestOutcome.READY
    ns_u, ns_v = personal_ns(seed.org_a, seed.user), personal_ns(seed.org_a, seed.user_b)
    snap_v = namespace_snapshot(env.index, ns_v)
    assert snap_v

    async def sentinel(ctx: Any, doc_id: uuid.UUID) -> None:
        return None

    async with env.sessions() as s:
        service = IngestionService(
            DocumentRepository(s),
            env.storage,
            RecordingJobRunner(),
            env.settings,
            ingest_job=sentinel,
            audit=AuditLogRepository(s),
        )
        out = await service.start_upload(
            seed.scope_user,
            DocScope.PERSONAL,
            UploadRequest(V2, "Mine.pdf", on_conflict="replace"),
        )
        await s.commit()
    assert out.version == 2
    new = await read_row(env, out.id)
    assert new.version_group_id == mine.version_group_id and new.namespace == ns_u

    mark = len(env.index.calls)
    assert await make_pipeline(env).run(new.id) is IngestOutcome.READY
    row_new, row_old = await read_row(env, new.id), await read_row(env, mine.id)
    assert (row_old.status, row_old.superseded_by) == ("superseded", new.id)
    assert env.index.ids(ns_u) == {f"{new.id}#{i}" for i in range(row_new.chunk_count or 0)}
    for rec in records_of(env.index, ns_u, new.id).values():  # EV-08
        assert rec.metadata["doc_version"] == 2 and rec.metadata["filename"] == "Mine.pdf"
    assert namespace_snapshot(env.index, ns_v) == snap_v
    assert env.index.ids(kb_ns(seed)) == set()
    assert (await read_row(env, theirs.id)).status == "ready"
    assert [(c.namespace, c.prefix) for c in env.index.calls[mark:] if c.op == "delete"] == [
        (ns_u, f"{mine.id}#")
    ]
    await assert_version_invariants(env)


async def test_EV_05_swap_never_touches_other_org_or_other_scope_namespaces(env: _Env) -> None:
    seed = env.seed
    data = (BACKEND / "seed_docs" / "Remote_Work_Guidelines.txt").read_bytes()
    org_b = await pending_doc(env, seed.scope_admin_b, DocScope.KB, NAME, data)
    mine = await pending_doc(env, seed.scope_user, DocScope.PERSONAL, NAME, data + b"\n")
    for d in (org_b, mine):
        assert await make_pipeline(env).run(d.id) is IngestOutcome.READY
    ns_b, ns_u = seed.org_b.active_kb_namespace, personal_ns(seed.org_a, seed.user)
    snap_b, snap_u = namespace_snapshot(env.index, ns_b), namespace_snapshot(env.index, ns_u)
    assert snap_b and snap_u

    pair = await arrange(env)
    mark = len(env.index.calls)  # arrange() already ran v1: only the v2 run is observed
    assert await make_pipeline(env).run(pair.v2.id) is IngestOutcome.READY
    assert namespace_snapshot(env.index, ns_b) == snap_b
    assert namespace_snapshot(env.index, ns_u) == snap_u
    for doc in (org_b, mine):
        row = await read_row(env, doc.id)
        assert (row.status, row.version, row.superseded_by) == ("ready", 1, None)
    after = env.index.calls[mark:]
    assert all(c.namespace not in (ns_b, ns_u) for c in after)
    assert [(c.namespace, c.prefix) for c in after if c.op == "delete"] == [
        (kb_ns(seed), f"{pair.v1.id}#")
    ]
    await assert_version_invariants(env)


# -- J11 / J12 / E1 over the app ------------------------------------------------------------------
@asynccontextmanager
async def _app_client(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seed: _Seed,
    root: Path,
    *,
    run_jobs: bool,
) -> AsyncIterator[tuple[httpx.AsyncClient, Any, dict[str, str]]]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    settings = get_settings()
    app = create_app()
    storage = TempDirFileStorage(root)
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    if not run_jobs:
        app.dependency_overrides[provide_job_runner] = lambda: RecordingJobRunner()
    access = create_access_token(
        settings, user_id=seed.admin.id, organization_id=seed.org_a.id, role=UserRole.ADMIN
    )
    admin = create_admin_token(settings, user_id=seed.admin.id, organization_id=seed.org_a.id)
    headers = {"Authorization": f"Bearer {access}", "X-Admin-Token": admin}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, app, headers
    finally:
        await app.state.db_engine.dispose()


async def test_after_swap_superseded_v1_ignored_by_duplicate_check(
    env: _Env, database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # EV-09
    pair = await arrange(env)
    assert await make_pipeline(env).run(pair.v2.id) is IngestOutcome.READY
    async with _app_client(
        database_url, monkeypatch, env.seed, tmp_path / "http", run_jobs=False
    ) as (client, _app, headers):
        r = await client.post(
            "/api/v1/admin/documents",
            headers=headers,
            files={"file": (NAME, V1, "application/octet-stream")},
            data={"category": "HR"},
        )
        assert r.status_code == 409, r.text
        err = r.json()["error"]
        assert err["code"] == "duplicate_name"
        assert err["details"]["existing"]["id"] == str(pair.v2.id)
        r = await client.post(
            "/api/v1/admin/documents",
            headers=headers,
            files={"file": ("Other.pdf", V1, "application/octet-stream")},
            data={"category": "HR"},
        )
        assert r.status_code == 202, r.text
    await assert_version_invariants(env)


async def test_swap_logs_ids_and_counts_only(env: _Env, caplog: pytest.LogCaptureFixture) -> None:
    paragraphs = [
        f"Paragraph {i} describes policy item number {i} with distinct words zeta{i} alpha{i} "
        f"beta{i} gamma{i} delta{i} covering the topic in plain detail for all staff members."
        for i in range(30)
    ]
    first = "\n\n".join(paragraphs).encode()
    second = "\n\n".join([*paragraphs, MARKER]).encode()
    admin = env.seed.scope_admin
    caplog.set_level(logging.INFO)
    d1 = await pending_doc(env, admin, DocScope.KB, MARKER_NAME, first)
    assert await make_pipeline(env).run(d1.id) is IngestOutcome.READY
    v1 = await read_row(env, d1.id)
    d2 = await pending_doc(
        env, admin, DocScope.KB, MARKER_NAME, second,
        version_group_id=v1.version_group_id, version=2,
    )  # fmt: skip
    assert await make_pipeline(env).run(d2.id) is IngestOutcome.READY
    deleted = [r for r in caplog.records if r.getMessage() == "superseded vectors deleted"]
    assert len(deleted) == 1
    d = deleted[0].__dict__
    assert d["doc_id"] == str(d2.id) and d["superseded_doc_id"] == str(d1.id)
    assert d["vectors_deleted"] == v1.chunk_count
    ready = [r for r in caplog.records if r.getMessage() == "ingestion ready"]
    assert ready[-1].__dict__["superseded"] == 1
    for r in caplog.records:
        hay = _haystack(r)
        assert MARKER not in hay and "Zebra quartz" not in hay and "Secret_Name_Marker" not in hay
    await assert_version_invariants(env)


async def test_AC_2_4_05_replace_end_to_end_over_http(
    env: _Env, database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # EV-11
    name = "HR_Leave_Policy.pdf"
    async with _app_client(
        database_url, monkeypatch, env.seed, tmp_path / "e2e", run_jobs=True
    ) as (client, app, headers):

        async def post(data: bytes, **form: str) -> httpx.Response:
            return await client.post(
                "/api/v1/admin/documents",
                headers=headers,
                files={"file": (name, data, "application/octet-stream")},
                data={"category": "HR", **form},
            )

        r1 = await post(V1)
        assert r1.status_code == 202, r1.text
        assert (await read_row(env, uuid.UUID(r1.json()["id"]))).status == "ready"
        r = await post(V2)
        assert r.status_code == 409, r.text
        assert r.json()["error"]["code"] == "duplicate_name"
        assert "replace" in r.json()["error"]["details"]["allowed_actions"]
        r2 = await post(V2, on_conflict="replace")
        assert r2.status_code == 202, r2.text
        assert r2.json()["version"] == 2
        id1, id2 = uuid.UUID(r1.json()["id"]), uuid.UUID(r2.json()["id"])
        row1, row2 = await read_row(env, id1), await read_row(env, id2)
        assert row2.status == "ready"
        assert (row1.status, row1.superseded_by) == ("superseded", id2)
        index: InMemoryVectorIndex = app.state.vector_index
        ns = env.seed.org_a.active_kb_namespace
        assert index.ids(ns) == {f"{id2}#{i}" for i in range(row2.chunk_count or 0)}
        await _invariants(env.sessions, index)
