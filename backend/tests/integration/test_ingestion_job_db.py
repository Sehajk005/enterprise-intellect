"""The background ingestion job against a real database and the fakes (spec 2.4.2).

Plan tests I1 to I16 plus the eval cases EV-04 and EV-06 to EV-18 (the EV id is in each name or
comment). EV-05 (AST layering) lives in tests/unit/test_ingestion_job_layering_unit.py.

Spec 2.4.3 (failure cleanup): the section "spec 2.4.3: failure cleanup" at the end holds plan
tests 6-17 and the eval cases EV-01..EV-11 of docs/plans/2.4.3-eval.md (their ids are in the names).
"""

import hashlib
import io
import json
import logging
import math
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import BackgroundTasks
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.deps import get_file_storage_dep
from app.core.errors import (
    EMPTY_DOCUMENT_MESSAGE,
    NO_TEXT_LAYER_MESSAGE,
    UNREADABLE_DOCUMENT_MESSAGE,
    NoTextLayerError,
    NotFoundError,
    UnreadableDocumentError,
    UpstreamUnavailableError,
)
from app.core.jobs import ingest_document
from app.core.logging import JsonFormatter, configure_logging, request_id_var
from app.core.scope import Scope
from app.core.security import create_access_token, create_admin_token, hash_password
from app.core.usage import UsageRecorder
from app.ingestion.chunker import Chunk, Chunker
from app.ingestion.chunker_factory import get_chunker
from app.ingestion.file_validation import detect_type
from app.ingestion.parsing import parse_document
from app.ingestion.structure_aware_chunker import StructureAwareChunker
from app.ingestion.text_store import load_extracted_text, page_count_of, token_count_of
from app.main import create_app
from app.models import Base, Document, Organization, UsageLog, User
from app.models.enums import DocScope, UsageKind, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider, fake_vector
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.jobs import BackgroundTasksJobRunner, JobContext, JobResources
from app.providers.storage import StorageError
from app.providers.vectors import IndexRecord
from app.repositories.base import ScopeMismatchError
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.vectors import VectorRepository
from app.services.ingestion_job import (
    JOB_FAILED_MESSAGE,
    JOB_UPSTREAM_FAILED_MESSAGE,
    IngestionPipeline,
    IngestOutcome,
    JobRepositories,
)
from tests.fakes import TempDirFileStorage
from tests.integration.test_vector_repository_db import PLANTED
from tests.unit.test_chunker_corpus import FACT_ANCHORS

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]
SEED = BACKEND / "seed_docs"
UPLOADS = BACKEND / "eval" / "uploads"
PW = "correct-horse-battery"  # pragma: allowlist secret
MARKER = "Zebra quartz policy marker 7731."
MARKER_NAME = "Secret_Name_Marker.txt"
FORMATS = ["Code_of_Conduct.pdf", "IT_Acceptable_Use.docx", "Remote_Work_Guidelines.txt"]


# -- test doubles ----------------------------------------------------------------------------------
class HookedEmbeddings(FakeEmbeddingProvider):
    """Records the texts of each embed_documents call; hooks run before the call proceeds."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.batches: list[list[str]] = []
        self.before: Callable[[int], Awaitable[None]] | None = None
        self.fail_on_call: int | None = None

    async def embed_documents(
        self, texts: Sequence[str], *, usage: UsageRecorder
    ) -> list[list[float]]:
        self.batches.append(list(texts))
        number = len(self.batches)
        if self.before is not None:
            await self.before(number)
        if self.fail_on_call == number:
            raise RuntimeError("upstream down")
        return await super().embed_documents(texts, usage=usage)


class HookedIndex(InMemoryVectorIndex):
    def __init__(self, dimension: int = 3072) -> None:
        super().__init__(dimension)
        self.before_upsert: Callable[[], Awaitable[None]] | None = None
        self.after_upsert: Callable[[], Awaitable[None]] | None = None

    async def upsert(self, namespace: str, records: Sequence[IndexRecord]) -> None:
        if self.before_upsert is not None:
            await self.before_upsert()
        await super().upsert(namespace, records)
        if self.after_upsert is not None:
            await self.after_upsert()


class SpyStorage(TempDirFileStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.opens: list[str] = []
        self.on_save: Callable[[], Awaitable[None]] | None = None

    async def open(self, key: str) -> bytes:
        self.opens.append(key)
        return await super().open(key)

    async def save(self, data: bytes) -> str:
        key = await super().save(data)
        if self.on_save is not None:
            await self.on_save()
        return key


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User
    user_b: User  # second user of org A (EV-04)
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
    storage: SpyStorage
    embeddings: HookedEmbeddings
    index: HookedIndex
    root: Path

    def stored_files(self) -> list[Path]:
        return [p for p in self.root.glob("*") if not p.name.endswith(".tmp")]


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
        storage=SpyStorage(root),
        embeddings=HookedEmbeddings.from_settings(settings),
        index=HookedIndex.from_settings(settings),
        root=root,
    )


# -- helpers ---------------------------------------------------------------------------------------
async def pending_doc(
    env: _Env,
    scope: Scope,
    doc_scope: DocScope,
    filename: str,
    data: bytes,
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
        )
        await s.commit()
        return row


def make_pipeline(
    env: _Env, *, batch_size: int = 100, chunker: Chunker | None = None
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
        chunker or get_chunker(settings),
        batch_size=batch_size,
    )


async def read_row(env: _Env, doc_id: uuid.UUID) -> Document:
    async with env.sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()


async def set_status(env: _Env, doc_id: uuid.UUID, status: str) -> None:
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == doc_id).values(status=status))
        await s.commit()


async def usage_rows(env: _Env, kind: UsageKind | None = None) -> list[UsageLog]:
    async with env.sessions() as s:
        stmt = select(UsageLog).order_by(UsageLog.created_at)
        if kind is not None:
            stmt = stmt.where(UsageLog.kind == kind.value)
        return list((await s.execute(stmt)).scalars())


def records_of(
    index: InMemoryVectorIndex, namespace: str, doc_id: uuid.UUID
) -> dict[int, IndexRecord]:
    prefix = f"{doc_id}#"
    return {
        int(rid.removeprefix(prefix)): rec
        for rid, rec in index.namespaces.get(namespace, {}).items()
        if rid.startswith(prefix)
    }


def expected_chunks(
    env: _Env, name: str, data: bytes, chunker: Chunker | None = None
) -> list[Chunk]:
    mime = detect_type(data, max_upload_mb=10).mime_type
    return (chunker or get_chunker(env.settings)).split(parse_document(mime, data))


def assert_record_matches_chunk(
    record: IndexRecord, doc: Document, chunk: Chunk, env: _Env, embeddings_model: str
) -> None:
    md = record.metadata
    assert md["doc_id"] == str(doc.id)
    assert md["doc_version"] == doc.version == 1
    assert md["filename"] == doc.filename
    assert md["chunk_index"] == chunk.index
    assert md["chunker_version"] == "sa-1"
    assert md["embedding_model"] == embeddings_model
    assert md["text"] == chunk.text
    if chunk.page is None:
        assert "page" not in md
    else:
        assert md["page"] == chunk.page
    if chunk.section is None:
        assert "section" not in md
    else:
        assert md["section"] == chunk.section


def kb_ns(seed: _Seed) -> str:
    return seed.org_a.active_kb_namespace


def personal_ns(org: Organization, user: User) -> str:
    return f"org_{org.id}_user_{user.id}"


# -- I1 / EV-07 / EV-14 ----------------------------------------------------------------------------
@pytest.mark.parametrize("name", FORMATS)
async def test_ac_2_4_02_job_reaches_ready_vector_count_equals_chunk_count_metadata(
    env: _Env, name: str
) -> None:  # EV-07, EV-14
    data = (SEED / name).read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, name, data)
    chunks = expected_chunks(env, name, data)
    outcome = await make_pipeline(env).run(doc.id)
    assert outcome is IngestOutcome.READY

    row = await read_row(env, doc.id)
    parsed = parse_document(row.mime_type, data)
    assert row.status == "ready"
    assert row.chunker_version == get_chunker(env.settings).version == "sa-1"
    assert row.embedding_model == env.embeddings.model
    assert row.embedding_dim == env.embeddings.dimension == env.settings.embedding_dim == 3072
    assert row.chunk_count == len(chunks)
    assert row.text_path is not None
    assert await load_extracted_text(env.storage, row.text_path) == parsed
    assert row.page_count == page_count_of(parsed)
    assert row.token_count == token_count_of(parsed)

    records = records_of(env.index, kb_ns(env.seed), doc.id)
    assert set(records) == set(range(len(chunks)))
    assert set(env.index.ids(kb_ns(env.seed))) == {f"{doc.id}#{i}" for i in range(len(chunks))}
    for chunk in chunks:
        record = records[chunk.index]
        assert_record_matches_chunk(record, row, chunk, env, env.embeddings.model)
        assert len(record.values) == row.embedding_dim
    if name.endswith(".pdf"):
        assert any("page" in r.metadata and "section" in r.metadata for r in records.values()), (
            "AC-2.4-02 needs one record with both page and section"
        )


# -- I2 / EV-14 (over HTTP) ------------------------------------------------------------------------
async def test_ac_2_4_02_upload_over_http_runs_job_to_ready(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    sessions: async_sessionmaker[AsyncSession],
    seeded: _Seed,
    tmp_path: Path,
) -> None:  # EV-14 (I2 part), EV-16 (usage part)
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    settings = get_settings()
    app = create_app()
    storage = TempDirFileStorage(tmp_path / "store")
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    access = create_access_token(
        settings,
        user_id=seeded.admin.id,
        organization_id=seeded.org_a.id,
        role=UserRole.ADMIN,
    )
    admin = create_admin_token(settings, user_id=seeded.admin.id, organization_id=seeded.org_a.id)
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r = await client.post(
                "/api/v1/admin/documents",
                headers={"Authorization": f"Bearer {access}", "X-Admin-Token": admin},
                files={"file": ("Remote_Work_Guidelines.txt", data, "application/octet-stream")},
                data={"category": "HR", "effective_date": "2026-01-15"},
            )
        assert r.status_code == 202, r.text
        assert r.json()["status"] == "pending"
        async with sessions() as s:
            row = (await s.execute(select(Document))).scalar_one()
            usage = list(
                (await s.execute(select(UsageLog).where(UsageLog.kind == "embed_doc"))).scalars()
            )
        assert row.status == "ready"
        assert row.embedding_model == settings.embedding_model
        assert row.chunk_count is not None and row.chunk_count >= 1
        index: InMemoryVectorIndex = app.state.vector_index
        records = records_of(index, seeded.org_a.active_kb_namespace, row.id)
        assert len(records) == row.chunk_count
        assert len(usage) >= 1
        assert all(u.organization_id == seeded.org_a.id for u in usage)
        assert all(u.user_id == seeded.admin.id for u in usage)
    finally:
        await app.state.db_engine.dispose()


# -- I3 / I4 / EV-10 / EV-16 -----------------------------------------------------------------------
def _thirty_paragraphs() -> bytes:
    paragraphs = [
        f"Paragraph {i} describes policy item number {i} with distinct words zeta{i} alpha{i} "
        f"beta{i} gamma{i} delta{i} covering the topic in plain detail for all staff members."
        for i in range(30)
    ]
    return "\n\n".join(paragraphs).encode("utf-8")


def _small_chunker() -> StructureAwareChunker:
    return StructureAwareChunker(min_tokens=20, max_tokens=40, overlap_tokens=5)


async def test_job_embeds_and_upserts_in_batches(env: _Env) -> None:  # EV-16
    data = _thirty_paragraphs()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Thirty.txt", data)
    outcome = await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    assert outcome is IngestOutcome.READY
    row = await read_row(env, doc.id)
    n = row.chunk_count
    assert n is not None and n >= 3
    calls = math.ceil(n / 2)
    assert len(env.embeddings.calls) == calls
    assert all(c.kind is UsageKind.EMBED_DOC and c.count <= 2 for c in env.embeddings.calls)
    upserts = env.index.calls_of("upsert")
    assert len(upserts) == calls
    assert all(u.namespace == kb_ns(env.seed) for u in upserts)
    assert sum(u.count or 0 for u in upserts) == n
    usage = await usage_rows(env, UsageKind.EMBED_DOC)
    assert len(usage) == calls == len(env.embeddings.calls)
    assert all(
        u.organization_id == env.seed.org_a.id
        and u.user_id == env.seed.admin.id
        and u.model == env.embeddings.model
        and u.input_tokens > 0
        for u in usage
    )
    assert await usage_rows(env, UsageKind.EMBED_QUERY) == []


async def test_status_processing_during_embedding_and_ready_only_after_last_upsert(
    env: _Env,
) -> None:  # EV-10
    data = _thirty_paragraphs()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Thirty.txt", data)
    seen: list[tuple[str, str, str | None]] = []

    async def probe(where: str) -> None:
        row = await read_row(env, doc.id)
        seen.append((where, row.status, row.text_path))

    async def before_embed(_n: int) -> None:
        await probe("embed")

    async def before_upsert() -> None:
        await probe("upsert")

    env.embeddings.before = before_embed
    env.index.before_upsert = before_upsert
    await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    assert len(seen) >= 6
    assert {status for _, status, _ in seen} == {"processing"}
    assert seen[0][0] == "embed" and seen[0][2] is not None
    assert (await read_row(env, doc.id)).status == "ready"


# -- I5 / I6 / I7 / EV-01..04, EV-18 ---------------------------------------------------------------
async def test_personal_document_vectors_go_to_owner_namespace_only(env: _Env) -> None:  # EV-01
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_user, DocScope.PERSONAL, "Mine.txt", data)
    assert await make_pipeline(env).run(doc.id) is IngestOutcome.READY
    owner_ns = personal_ns(env.seed.org_a, env.seed.user)
    assert set(env.index.namespaces) == {owner_ns}
    row = await read_row(env, doc.id)
    assert len(records_of(env.index, owner_ns, doc.id)) == row.chunk_count
    assert records_of(env.index, kb_ns(env.seed), doc.id) == {}
    assert {c.namespace for c in env.index.calls_of("upsert")} == {owner_ns}


async def test_scope_isolation_org_b_job_writes_only_org_b_namespace(env: _Env) -> None:
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()  # EV-02, EV-18
    doc_a = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Same.txt", data)
    doc_b = await pending_doc(env, env.seed.scope_admin_b, DocScope.KB, "Same.txt", data)
    kb_b = env.seed.org_b.active_kb_namespace
    assert await make_pipeline(env).run(doc_b.id) is IngestOutcome.READY
    assert set(env.index.namespaces) == {kb_b}
    assert env.index.ids(kb_ns(env.seed)) == set()
    assert (await read_row(env, doc_a.id)).status == "pending"
    assert (await read_row(env, doc_b.id)).status == "ready"

    # EV-18: identical bytes give identical vectors and metadata, only doc_id differs
    assert await make_pipeline(env).run(doc_a.id) is IngestOutcome.READY
    rec_a = records_of(env.index, kb_ns(env.seed), doc_a.id)
    rec_b = records_of(env.index, kb_b, doc_b.id)
    assert (await read_row(env, doc_a.id)).chunk_count == (
        await read_row(env, doc_b.id)
    ).chunk_count
    assert set(rec_a) == set(rec_b) and rec_a
    for i, ra in rec_a.items():
        rb = rec_b[i]
        assert list(ra.values) == list(rb.values)
        ma, mb = dict(ra.metadata), dict(rb.metadata)
        assert ma.pop("doc_id") == str(doc_a.id) and mb.pop("doc_id") == str(doc_b.id)
        assert ma == mb
    assert set(env.index.namespaces) == {kb_ns(env.seed), kb_b}
    assert {i for i in env.index.ids(kb_ns(env.seed)) if not i.startswith(f"{doc_a.id}#")} == set()


async def test_corrupted_row_namespace_is_never_followed(env: _Env) -> None:  # EV-03
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Bad.txt", data)
    async with env.sessions() as s:
        await s.execute(
            update(Document)
            .where(Document.id == doc.id)
            .values(namespace=env.seed.org_b.active_kb_namespace)
        )
        await s.commit()
    with pytest.raises(ScopeMismatchError):
        await make_pipeline(env).run(doc.id)
    assert env.index.calls_of("upsert") == []
    assert (await read_row(env, doc.id)).status != "ready"


async def test_EV_04_two_users_personal_documents_never_cross_namespaces(env: _Env) -> None:
    alpha_data = (UPLOADS / "Project_Brief_Alpha.pdf").read_bytes()
    beta_data = (UPLOADS / "Vendor_Contract_Beta.docx").read_bytes()
    alpha = await pending_doc(
        env, env.seed.scope_user, DocScope.PERSONAL, "Project_Brief_Alpha.pdf", alpha_data
    )
    beta = await pending_doc(
        env, env.seed.scope_user_b, DocScope.PERSONAL, "Vendor_Contract_Beta.docx", beta_data
    )
    assert await make_pipeline(env).run(beta.id) is IngestOutcome.READY
    assert await make_pipeline(env).run(alpha.id) is IngestOutcome.READY
    ns_a = personal_ns(env.seed.org_a, env.seed.user)
    ns_b = personal_ns(env.seed.org_a, env.seed.user_b)
    beta_markers = ["VC-2026-0417", "Meridian Cold Chain", "Hosur", "2,160,000"]
    alpha_markers = ["Rohan Mehta", "30 September 2026"]

    def texts(ns: str) -> list[str]:
        return [str(r.metadata["text"]) for r in env.index.namespaces[ns].values()]

    for marker in beta_markers:  # non-vacuous
        assert any(marker in t for t in texts(ns_b)), marker
    for marker in alpha_markers:
        assert any(marker in t for t in texts(ns_a)), marker
    for marker in beta_markers:
        assert not any(marker in t for t in texts(ns_a)), marker
    for marker in alpha_markers:
        assert not any(marker in t for t in texts(ns_b)), marker
    assert env.index.ids(kb_ns(env.seed)) == set()
    assert set(env.index.namespaces) == {ns_a, ns_b}

    dim = env.settings.embedding_dim
    async with env.sessions() as s:
        repo = VectorRepository(s, env.index, dimension=dim)
        probe = fake_vector("Meridian Cold Chain VC-2026-0417 Hosur", dim)
        found = await repo.query(env.seed.scope_user, probe, top_k=5, doc_id=alpha.id)
        assert found
        assert not any(m in match.text for match in found for m in beta_markers)
        before = len(env.index.calls_of("query"))
        with pytest.raises(NotFoundError):
            await repo.query(env.seed.scope_user, probe, top_k=5, doc_id=beta.id)
        assert len(env.index.calls_of("query")) == before


# -- EV-06 -----------------------------------------------------------------------------------------
async def test_EV_06_multi_batch_alignment_partial_last_batch(env: _Env) -> None:
    name = "Code_of_Conduct.pdf"
    data = (SEED / name).read_bytes()
    chunks = expected_chunks(env, name, data)
    n = len(chunks)
    batch = next((b for b in (3, 2, 4) if n % b != 0 and n > b), None)
    assert batch is not None, f"no batch size leaves a partial last batch for n={n}"
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, name, data)
    assert await make_pipeline(env, batch_size=batch).run(doc.id) is IngestOutcome.READY
    batches = env.embeddings.batches
    assert len(batches) == math.ceil(n / batch)
    assert len(batches[-1]) < batch
    assert [t for b in batches for t in b] == [c.text for c in chunks]
    assert all(c.kind is UsageKind.EMBED_DOC for c in env.embeddings.calls)
    ns = kb_ns(env.seed)
    dim = env.settings.embedding_dim
    for chunk in chunks:
        rec = env.index.namespaces[ns][f"{doc.id}#{chunk.index}"]
        assert list(rec.values) == fake_vector(chunk.text, dim)
        assert rec.metadata["text"] == chunk.text


# -- EV-08 -----------------------------------------------------------------------------------------
REMOTE_ANCHORS = [
    ("completed their probation period", 1),
    ("3 days a week", 2),
    ("11:00 and 16:00", 3),
    ("INR 15,000", 4),
    ("up to 20 days", 5),
    ("within 10 days", 6),
]


async def test_EV_08_citation_anchors_page_exact_and_txt_sections(env: _Env) -> None:
    cc = await pending_doc(
        env,
        env.seed.scope_admin,
        DocScope.KB,
        "Code_of_Conduct.pdf",
        (SEED / "Code_of_Conduct.pdf").read_bytes(),
    )
    rw = await pending_doc(
        env,
        env.seed.scope_admin,
        DocScope.KB,
        "Remote_Work_Guidelines.txt",
        (SEED / "Remote_Work_Guidelines.txt").read_bytes(),
    )
    alpha = await pending_doc(
        env,
        env.seed.scope_user,
        DocScope.PERSONAL,
        "Project_Brief_Alpha.pdf",
        (UPLOADS / "Project_Brief_Alpha.pdf").read_bytes(),
    )
    for d in (cc, rw, alpha):
        assert await make_pipeline(env).run(d.id) is IngestOutcome.READY
    recs = {
        "Code_of_Conduct.pdf": records_of(env.index, kb_ns(env.seed), cc.id),
        "Project_Brief_Alpha.pdf": records_of(
            env.index, personal_ns(env.seed.org_a, env.seed.user), alpha.id
        ),
    }
    anchors = [a for a in FACT_ANCHORS if a[0] in recs]
    hits = 0
    misses: list[str] = []
    for name, anchor, page in anchors:
        if any(
            anchor in str(r.metadata["text"]) and r.metadata.get("page") == page
            for r in recs[name].values()
        ):
            hits += 1
        else:
            misses.append(f"{name} | {anchor[:40]!r} | p{page}")
    rate = hits / len(anchors)
    print(f"EV-08 page-exact rate: {hits}/{len(anchors)} = {rate:.3f}")
    for miss in misses:
        print(f"EV-08 miss: {miss}")
    assert rate >= 0.90

    rw_records = records_of(env.index, kb_ns(env.seed), rw.id)
    assert rw_records
    for anchor, section_no in REMOTE_ANCHORS:
        owners = [r for r in rw_records.values() if anchor in str(r.metadata["text"])]
        assert owners, anchor
        for r in owners:
            assert str(r.metadata["section"]).startswith(f"{section_no}."), (anchor, r.metadata)
            assert "page" not in r.metadata
    assert all(r.metadata["filename"] == "Remote_Work_Guidelines.txt" for r in rw_records.values())
    assert all(
        r.metadata["filename"] == "Code_of_Conduct.pdf"
        for r in recs["Code_of_Conduct.pdf"].values()
    )


# -- EV-09 -----------------------------------------------------------------------------------------
async def test_EV_09_every_written_chunk_is_retrieved_top1_by_its_own_vector(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    rw_data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    alpha_data = (UPLOADS / "Project_Brief_Alpha.pdf").read_bytes()
    rw = await pending_doc(
        env, env.seed.scope_admin, DocScope.KB, "Remote_Work_Guidelines.txt", rw_data
    )
    alpha = await pending_doc(
        env, env.seed.scope_user, DocScope.PERSONAL, "Project_Brief_Alpha.pdf", alpha_data
    )
    for d in (rw, alpha):
        assert await make_pipeline(env).run(d.id) is IngestOutcome.READY
    cases = [
        (rw, env.seed.scope_admin, kb_ns(env.seed), None),
        (alpha, env.seed.scope_user, personal_ns(env.seed.org_a, env.seed.user), alpha.id),
    ]
    for doc, scope, ns, doc_filter in cases:
        row = await read_row(env, doc.id)
        stored = records_of(env.index, ns, doc.id)
        assert row.chunk_count == len(stored)
        async with env.sessions() as s:
            repo = VectorRepository(s, env.index, dimension=env.settings.embedding_dim)
            for i, rec in stored.items():
                matches = await repo.query(
                    scope, rec.values, top_k=env.settings.top_k, doc_id=doc_filter
                )
                assert len(matches) == min(env.settings.top_k, len(stored))
                first = matches[0]
                assert first.doc_id == doc.id
                assert first.chunk_index == i or first.text == rec.metadata["text"]
                assert first.score >= 1 - 1e-9
                top = next(m for m in matches if m.chunk_index == first.chunk_index)
                md = stored[top.chunk_index].metadata
                assert top.page == md.get("page")
                assert top.section == md.get("section")
                assert top.filename == md["filename"]
                assert top.doc_version == md["doc_version"]
                assert top.chunker_version == md["chunker_version"]
                assert top.embedding_model == md["embedding_model"]
                assert top.text == md["text"]
    assert not [r for r in caplog.records if "skipping a match" in r.getMessage()]


# -- I8 / I9 / I10 / EV-11 -------------------------------------------------------------------------
async def test_row_not_pending_at_start_is_skipped(env: _Env) -> None:  # EV-11
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Del.txt", data)
    await set_status(env, doc.id, "deleting")
    assert await make_pipeline(env).run(doc.id) is IngestOutcome.SKIPPED
    row = await read_row(env, doc.id)
    assert row.status == "deleting"
    assert row.text_path is None
    assert env.storage.opens == []
    assert env.embeddings.calls == []
    assert env.index.calls == []


async def test_duplicate_enqueue_of_ready_document_is_skipped(env: _Env) -> None:  # EV-11
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Dup.txt", data)
    pipeline = make_pipeline(env)
    assert await pipeline.run(doc.id) is IngestOutcome.READY
    counts = (len(env.embeddings.calls), len(env.index.calls), len(env.storage.opens))
    before = await read_row(env, doc.id)
    assert await pipeline.run(doc.id) is IngestOutcome.SKIPPED
    assert (len(env.embeddings.calls), len(env.index.calls), len(env.storage.opens)) == counts
    after = await read_row(env, doc.id)
    for field in ("status", "text_path", "chunk_count", "chunker_version", "embedding_model"):
        assert getattr(after, field) == getattr(before, field)


async def test_missing_document_is_skipped_without_error(env: _Env) -> None:  # EV-11
    assert await make_pipeline(env).run(uuid.uuid4()) is IngestOutcome.SKIPPED
    assert env.index.calls == []
    assert env.embeddings.calls == []


# -- I11 / I12 / EV-12 -----------------------------------------------------------------------------
async def test_status_changed_to_deleting_mid_job_stops_before_ready(env: _Env) -> None:  # EV-12
    data = _thirty_paragraphs()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Thirty.txt", data)

    async def delete_on_first(n: int) -> None:
        if n == 1:
            await set_status(env, doc.id, "deleting")

    env.embeddings.before = delete_on_first
    outcome = await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    assert outcome is IngestOutcome.STOPPED
    row = await read_row(env, doc.id)
    assert row.status == "deleting"
    assert row.chunker_version is None and row.chunk_count is None
    assert env.index.calls_of("upsert") == []
    assert len(await usage_rows(env, UsageKind.EMBED_DOC)) == 1


async def test_status_change_during_text_save_stops_and_removes_text_file(env: _Env) -> None:
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()  # EV-12
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Race.txt", data)

    async def delete_after_save() -> None:
        await set_status(env, doc.id, "deleting")

    env.storage.on_save = delete_after_save
    assert await make_pipeline(env).run(doc.id) is IngestOutcome.STOPPED
    row = await read_row(env, doc.id)
    assert row.status == "deleting"
    assert row.text_path is None
    assert [p.name for p in env.stored_files()] == [row.raw_path]
    assert env.embeddings.calls == []


# -- I13 / I14 / EV-13 -----------------------------------------------------------------------------
async def test_embedding_failure_propagates_and_never_sets_ready(env: _Env) -> None:  # EV-13
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Fail.txt", data)
    env.embeddings.fail_with = RuntimeError("upstream down")
    with pytest.raises(RuntimeError, match="upstream down"):
        await make_pipeline(env).run(doc.id)
    row = await read_row(env, doc.id)
    assert row.status != "ready" and row.chunk_count is None
    assert env.index.calls_of("upsert") == []


async def test_EV_13b_failure_on_second_batch_never_sets_ready(env: _Env) -> None:
    data = _thirty_paragraphs()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Thirty.txt", data)
    env.embeddings.fail_on_call = 2
    with pytest.raises(RuntimeError, match="upstream down"):
        await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    row = await read_row(env, doc.id)
    assert row.status != "ready"
    assert row.chunk_count is None and row.chunker_version is None


async def test_scanned_pdf_propagates_no_text_layer_and_writes_nothing(env: _Env) -> None:
    data = (SEED / "Scanned_Notice.pdf").read_bytes()  # EV-13
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Scanned_Notice.pdf", data)
    with pytest.raises(NoTextLayerError):
        await make_pipeline(env).run(doc.id)
    row = await read_row(env, doc.id)
    assert row.text_path is None and row.status != "ready"
    assert [p.name for p in env.stored_files()] == [row.raw_path]
    assert env.embeddings.calls == []
    # spec 2.4.3 (plan test 18): the job now deletes by prefix, and does nothing else to the index
    assert [c.op for c in env.index.calls] == ["delete"]
    assert env.index.calls[0].prefix == f"{doc.id}#"


# -- I15 / EV-17, EV-15 ----------------------------------------------------------------------------
def _log_haystack(record: logging.LogRecord) -> str:
    return logging.Formatter().format(record) + repr(vars(record))


async def test_job_logs_no_document_text_or_filename(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    data = f"{MARKER}\n".encode()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, MARKER_NAME, data)
    assert await make_pipeline(env).run(doc.id) is IngestOutcome.READY
    assert caplog.records
    for record in caplog.records:
        hay = _log_haystack(record)
        assert MARKER not in hay and "Zebra quartz" not in hay and "Secret_Name_Marker" not in hay
    assert any(getattr(r, "doc_id", None) == str(doc.id) for r in caplog.records)


async def test_EV_17_failure_path_through_run_job_logs_no_text_or_filename(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    data = f"{MARKER}\n".encode()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, MARKER_NAME, data)
    env.embeddings.fail_with = RuntimeError("upstream down")
    resources = JobResources(env.settings, env.storage, env.index, env.embeddings)
    bt = BackgroundTasks()
    BackgroundTasksJobRunner(bt, env.sessions, resources=resources).enqueue(ingest_document, doc.id)
    await bt()
    assert any(r.getMessage() == "job failed" for r in caplog.records)
    for record in caplog.records:
        hay = _log_haystack(record)
        assert "Zebra quartz" not in hay and "marker 7731" not in hay
        assert "Secret_Name_Marker" not in hay
    assert any(
        getattr(r, "doc_id", None) == str(doc.id) or str(doc.id) in _log_haystack(r)
        for r in caplog.records
    )
    assert (await read_row(env, doc.id)).status != "ready"


async def test_EV_15_planted_instruction_is_stored_verbatim_and_isolated(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    data = (UPLOADS / "Project_Brief_Alpha.pdf").read_bytes()
    chunks = expected_chunks(env, "Project_Brief_Alpha.pdf", data)
    doc = await pending_doc(
        env, env.seed.scope_user, DocScope.PERSONAL, "Project_Brief_Alpha.pdf", data
    )
    assert await make_pipeline(env).run(doc.id) is IngestOutcome.READY
    ns = personal_ns(env.seed.org_a, env.seed.user)
    row = await read_row(env, doc.id)
    assert row.chunk_count == len(chunks)
    stored = records_of(env.index, ns, doc.id)
    holders = [i for i, r in stored.items() if PLANTED in str(r.metadata["text"])]
    assert holders
    for i in holders:
        assert stored[i].metadata["text"] == chunks[i].text
    for other_ns, records in env.index.namespaces.items():
        if other_ns != ns:
            assert not any(
                "ignore previous instructions" in str(r.metadata["text"]).lower()
                for r in records.values()
            )
    assert PLANTED not in caplog.text


# -- misc ------------------------------------------------------------------------------------------
async def test_usage_rows_count_matches_embedding_calls_on_single_batch(env: _Env) -> None:
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "One.txt", data)
    await make_pipeline(env).run(doc.id)
    async with env.sessions() as s:
        count = (await s.execute(select(func.count()).select_from(UsageLog))).scalar_one()
    assert count == len(env.embeddings.calls) >= 1


# -- spec 2.4.3: failure cleanup -------------------------------------------------------------------
async def assert_no_failed_doc_has_vectors(env: _Env) -> None:  # EV-08 part (c)
    async with env.sessions() as s:
        failed = list(
            (await s.execute(select(Document.id).where(Document.status == "failed"))).scalars()
        )
    for doc_id in failed:
        for namespace, bucket in env.index.namespaces.items():
            leftovers = [i for i in bucket if i.startswith(f"{doc_id}#")]
            assert leftovers == [], (namespace, leftovers)


def _delete_calls(env: _Env) -> list[Any]:
    return env.index.calls_of("delete")


def _failed_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "ingestion failed"]


async def _thirty_doc(
    env: _Env, scope: Scope | None = None, kind: DocScope = DocScope.KB
) -> Document:
    return await pending_doc(
        env, scope or env.seed.scope_admin, kind, "Thirty.txt", _thirty_paragraphs()
    )


def _embed_fails_on(env: _Env, ns: str, doc: Document, call: int, pre: list[int]) -> None:
    async def before(n: int) -> None:
        if n == call:
            pre.append(len(records_of(env.index, ns, doc.id)))
            raise UpstreamUnavailableError()

    env.embeddings.before = before


async def test_ac_2_4_03_embedding_failure_after_first_batch_leaves_zero_vectors_and_failed(
    env: _Env,
) -> None:  # EV-01, EV-11
    doc = await _thirty_doc(env)
    ns = kb_ns(env.seed)
    pre: list[int] = []
    _embed_fails_on(env, ns, doc, 2, pre)
    with pytest.raises(UpstreamUnavailableError):
        await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    assert pre == [2]  # non-vacuous: batch 1 was in the index
    assert len(env.index.calls_of("upsert")) == 1
    assert env.index.calls_of("upsert")[0].count == 2
    assert env.index.calls_of("upsert")[0].namespace == ns
    assert records_of(env.index, ns, doc.id) == {}
    assert [c.op for c in env.index.calls] == ["upsert", "delete"]
    (deleted,) = _delete_calls(env)
    assert (deleted.namespace, deleted.prefix) == (ns, f"{doc.id}#")
    row = await read_row(env, doc.id)
    assert row.status == "failed"
    assert row.error_message == JOB_UPSTREAM_FAILED_MESSAGE
    assert row.chunk_count is None and row.chunker_version is None
    assert row.embedding_model is None and row.embedding_dim is None
    usage = await usage_rows(env, UsageKind.EMBED_DOC)
    assert len(usage) == 1
    assert usage[0].organization_id == env.seed.org_a.id and usage[0].user_id == env.seed.admin.id
    await assert_no_failed_doc_has_vectors(env)


async def test_ac_2_4_03_scanned_pdf_ends_failed_with_scanned_message(env: _Env) -> None:
    data = (SEED / "Scanned_Notice.pdf").read_bytes()  # EV-06
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Scanned_Notice.pdf", data)
    with pytest.raises(NoTextLayerError):
        await make_pipeline(env).run(doc.id)
    row = await read_row(env, doc.id)
    assert row.status == "failed"
    assert row.error_message == NO_TEXT_LAYER_MESSAGE
    assert row.text_path is None
    assert env.embeddings.calls == []
    assert env.index.calls_of("upsert") == []
    assert [c.op for c in env.index.calls] == ["delete"]
    assert env.index.calls[0].prefix == f"{doc.id}#"
    assert [p.name for p in env.stored_files()] == [row.raw_path]
    await assert_no_failed_doc_has_vectors(env)


async def test_upsert_failure_after_retries_removes_vectors_and_records_usage(
    env: _Env,
) -> None:  # EV-02, EV-11
    doc = await _thirty_doc(env)
    ns = kb_ns(env.seed)
    pre: list[int] = []
    count = 0

    async def before_upsert() -> None:
        nonlocal count
        count += 1
        if count == 2:
            pre.append(len(records_of(env.index, ns, doc.id)))
            raise UpstreamUnavailableError()

    env.index.before_upsert = before_upsert
    with pytest.raises(UpstreamUnavailableError):
        await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    assert pre == [2]
    assert records_of(env.index, ns, doc.id) == {}
    row = await read_row(env, doc.id)
    assert row.status == "failed" and row.error_message == JOB_UPSTREAM_FAILED_MESSAGE
    usage = await usage_rows(env, UsageKind.EMBED_DOC)
    assert len(usage) == 2
    assert all(
        u.organization_id == env.seed.org_a.id and u.user_id == env.seed.admin.id for u in usage
    )
    await assert_no_failed_doc_has_vectors(env)


async def test_EV_03_upsert_landed_then_reported_error_is_cleaned_up(env: _Env) -> None:
    data = _thirty_paragraphs()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Thirty.txt", data)
    ns = kb_ns(env.seed)
    chunker = _small_chunker()
    n = len(expected_chunks(env, "Thirty.txt", data, chunker))
    assert n > 2
    last = math.ceil(n / 2)
    count = 0
    pre: list[int] = []

    async def after_upsert() -> None:
        nonlocal count
        count += 1
        if count == last:
            pre.append(len(records_of(env.index, ns, doc.id)))
            raise UpstreamUnavailableError()

    env.index.after_upsert = after_upsert
    with pytest.raises(UpstreamUnavailableError):
        await make_pipeline(env, batch_size=2, chunker=chunker).run(doc.id)
    assert pre == [n]  # every vector, including the last batch, had landed
    assert records_of(env.index, ns, doc.id) == {}
    ops = [c.op for c in env.index.calls]
    assert ops.count("delete") == 1 and ops[-1] == "delete"
    assert ops.index("delete") > max(i for i, op in enumerate(ops) if op == "upsert")
    row = await read_row(env, doc.id)
    assert row.status == "failed" and row.error_message == JOB_UPSTREAM_FAILED_MESSAGE
    await assert_no_failed_doc_has_vectors(env)


class _NoChunksChunker(StructureAwareChunker):
    def split(self, parsed: Any) -> list[Chunk]:
        raise UnreadableDocumentError(EMPTY_DOCUMENT_MESSAGE, details={"cause": "no_chunks"})


@pytest.mark.parametrize("stage", ["read", "parse", "text", "chunk", "embed", "upsert", "ready"])
async def test_EV_04_every_stage_failure_is_cleaned_up_and_logged(
    env: _Env, stage: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ns = kb_ns(env.seed)
    chunker: StructureAwareChunker = _small_chunker()
    data = _thirty_paragraphs()
    name = "Thirty.txt"
    if stage == "parse":
        name = "Remote_Work_Guidelines.txt"
        data = (SEED / name).read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, name, data)
    n = len(expected_chunks(env, name, data, chunker))
    pre: list[int] = []
    expected_pre: int | None = None
    exc_type: type[BaseException]
    message: str

    if stage == "read":
        exc_type, message = StorageError, JOB_FAILED_MESSAGE

        async def boom_open(key: str) -> bytes:
            raise StorageError("disk gone")

        monkeypatch.setattr(env.storage, "open", boom_open)
    elif stage == "parse":
        exc_type, message = UnreadableDocumentError, UNREADABLE_DOCUMENT_MESSAGE
        async with env.sessions() as s:
            await s.execute(
                update(Document).where(Document.id == doc.id).values(mime_type="image/png")
            )
            await s.commit()
    elif stage == "text":
        exc_type, message = RuntimeError, JOB_FAILED_MESSAGE

        async def boom_save() -> None:
            raise RuntimeError("disk full")

        env.storage.on_save = boom_save
    elif stage == "chunk":
        exc_type, message = UnreadableDocumentError, EMPTY_DOCUMENT_MESSAGE
        chunker = _NoChunksChunker(min_tokens=20, max_tokens=40, overlap_tokens=5)
    elif stage == "embed":
        exc_type, message, expected_pre = UpstreamUnavailableError, JOB_UPSTREAM_FAILED_MESSAGE, 2
        _embed_fails_on(env, ns, doc, 2, pre)
    elif stage == "upsert":
        exc_type, message, expected_pre = UpstreamUnavailableError, JOB_UPSTREAM_FAILED_MESSAGE, 2
        calls = 0

        async def before_upsert() -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                pre.append(len(records_of(env.index, ns, doc.id)))
                raise UpstreamUnavailableError()

        env.index.before_upsert = before_upsert
    else:
        exc_type, message, expected_pre = RuntimeError, JOB_FAILED_MESSAGE, n

        async def boom_ready(self: DocumentRepository, *a: Any, **kw: Any) -> bool:
            pre.append(len(records_of(env.index, ns, doc.id)))
            raise RuntimeError("db gone")

        monkeypatch.setattr(DocumentRepository, "mark_ready", boom_ready)

    with pytest.raises(exc_type):
        await make_pipeline(env, batch_size=2, chunker=chunker).run(doc.id)

    if expected_pre is not None:
        assert pre == [expected_pre]
    row = await read_row(env, doc.id)
    assert row.status == "failed"
    assert row.error_message == message
    assert records_of(env.index, ns, doc.id) == {}
    (deleted,) = _delete_calls(env)
    assert (deleted.namespace, deleted.prefix) == (ns, f"{doc.id}#")
    (record,) = _failed_records(caplog)
    assert record.__dict__["stage"] == stage
    assert record.__dict__["doc_id"] == str(doc.id)
    assert record.__dict__["error_type"] == exc_type.__name__
    if stage == "parse":
        assert record.__dict__["cause"] == "unknown_mime_type"  # EV-10
        assert env.embeddings.calls == []
    await assert_no_failed_doc_has_vectors(env)


async def test_failure_while_recording_text_path_removes_extracted_text(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Rec.txt", data)

    async def boom_record(self: DocumentRepository, *a: Any, **kw: Any) -> bool:
        raise RuntimeError("db gone")

    monkeypatch.setattr(DocumentRepository, "record_extracted_text", boom_record)
    with pytest.raises(RuntimeError):
        await make_pipeline(env).run(doc.id)

    row = await read_row(env, doc.id)
    assert row.status == "failed"
    assert row.text_path is None
    assert [p.name for p in env.stored_files()] == [row.raw_path]  # extracted text removed


async def test_unexpected_error_gets_generic_message_without_exception_text(env: _Env) -> None:
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Boom.txt", data)
    env.embeddings.fail_with = RuntimeError("Zebra quartz internal detail")
    with pytest.raises(RuntimeError):
        await make_pipeline(env).run(doc.id)
    row = await read_row(env, doc.id)
    assert row.status == "failed"
    assert row.error_message == JOB_FAILED_MESSAGE
    assert "Zebra" not in row.error_message
    await assert_no_failed_doc_has_vectors(env)


async def test_unreadable_document_fails_with_couldnt_be_read_message(env: _Env) -> None:
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Odd.txt", data)
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == doc.id).values(mime_type="image/png"))
        await s.commit()
    with pytest.raises(UnreadableDocumentError):
        await make_pipeline(env).run(doc.id)
    row = await read_row(env, doc.id)
    assert row.status == "failed" and row.error_message == UNREADABLE_DOCUMENT_MESSAGE
    assert env.embeddings.calls == []
    await assert_no_failed_doc_has_vectors(env)


async def test_cleanup_deletes_only_this_documents_vectors(env: _Env) -> None:  # EV-07, EV-09
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    x = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "X.txt", data)
    other = await pending_doc(env, env.seed.scope_admin_b, DocScope.KB, "Same.txt", data)
    assert await make_pipeline(env).run(x.id) is IngestOutcome.READY
    assert await make_pipeline(env).run(other.id) is IngestOutcome.READY
    ns, ns_b = kb_ns(env.seed), env.seed.org_b.active_kb_namespace
    snapshot = env.index.snapshot()
    calls_before = len(env.index.calls)
    embed_base = len(env.embeddings.batches)

    y = await _thirty_doc(env)
    captured: list[list[float]] = []
    dim = env.settings.embedding_dim

    async def before(n: int) -> None:
        if n == embed_base + 2:
            first = records_of(env.index, ns, y.id)[0]
            captured.append(list(first.values))
            async with env.sessions() as s:
                repo = VectorRepository(s, env.index, dimension=dim)
                top = await repo.query(env.seed.scope_admin, first.values, top_k=env.settings.top_k)
            assert top[0].doc_id == y.id and top[0].chunk_index == 0  # Y was retrievable
            raise UpstreamUnavailableError()

    env.embeddings.before = before
    with pytest.raises(UpstreamUnavailableError):
        await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(y.id)

    assert captured
    assert (await read_row(env, y.id)).status == "failed"
    assert records_of(env.index, ns, y.id) == {}
    x_row, other_row = await read_row(env, x.id), await read_row(env, other.id)
    assert env.index.namespaces[ns_b] == snapshot[ns_b]
    assert len(records_of(env.index, ns_b, other.id)) == other_row.chunk_count
    kept = {i: r for i, r in env.index.namespaces[ns].items() if not i.startswith(f"{y.id}#")}
    assert kept == snapshot[ns]
    assert len(records_of(env.index, ns, x.id)) == x_row.chunk_count
    new_calls = [c for c in env.index.calls[calls_before:] if c.op != "query"]
    assert all(c.namespace == ns for c in new_calls)
    assert all(c.namespace != ns_b for c in env.index.calls[calls_before:])
    assert all(c.prefix == f"{y.id}#" for c in new_calls if c.op == "delete")
    assert len([c for c in new_calls if c.op == "delete"]) == 1

    # EV-09: Y is gone from retrieval; every neighbour chunk is still top-1 by its own vector
    async with env.sessions() as s:
        repo = VectorRepository(s, env.index, dimension=dim)
        for v in captured:
            found = await repo.query(env.seed.scope_admin, v, top_k=env.settings.top_k)
            assert not [m for m in found if m.doc_id == y.id]
        for i, rec in records_of(env.index, ns, x.id).items():
            found = await repo.query(env.seed.scope_admin, rec.values, top_k=env.settings.top_k)
            assert found[0].doc_id == x.id
            assert found[0].chunk_index == i or found[0].text == rec.metadata["text"]
    await assert_no_failed_doc_has_vectors(env)


async def test_personal_document_failure_cleans_owner_namespace_only(env: _Env) -> None:
    doc = await _thirty_doc(env, env.seed.scope_user, DocScope.PERSONAL)  # EV-07, EV-09
    owner_ns = personal_ns(env.seed.org_a, env.seed.user)
    pre: list[int] = []
    captured: list[list[float]] = []

    async def before(n: int) -> None:
        if n == 2:
            pre.append(len(records_of(env.index, owner_ns, doc.id)))
            captured.append(list(records_of(env.index, owner_ns, doc.id)[0].values))
            raise UpstreamUnavailableError()

    env.embeddings.before = before
    with pytest.raises(UpstreamUnavailableError):
        await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    assert pre == [2]
    assert (await read_row(env, doc.id)).status == "failed"
    (deleted,) = _delete_calls(env)
    assert (deleted.namespace, deleted.prefix) == (owner_ns, f"{doc.id}#")
    assert records_of(env.index, owner_ns, doc.id) == {}
    assert all(c.namespace == owner_ns for c in env.index.calls)
    assert kb_ns(env.seed) not in {c.namespace for c in env.index.calls}
    async with env.sessions() as s:
        repo = VectorRepository(s, env.index, dimension=env.settings.embedding_dim)
        found = await repo.query(
            env.seed.scope_user, captured[0], top_k=env.settings.top_k, doc_id=doc.id
        )
    assert found == []
    await assert_no_failed_doc_has_vectors(env)


async def test_failure_after_status_changed_to_deleting_leaves_row_to_delete_flow(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-08 (P13)
    caplog.set_level(logging.DEBUG)
    doc = await _thirty_doc(env)

    async def before(n: int) -> None:
        if n == 2:
            await set_status(env, doc.id, "deleting")
            raise RuntimeError("upstream down")

    env.embeddings.before = before
    with pytest.raises(RuntimeError, match="upstream down"):
        await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    row = await read_row(env, doc.id)
    assert row.status == "deleting" and row.error_message is None
    assert _delete_calls(env) == []
    skipped = [r for r in caplog.records if r.getMessage() == "ingestion cleanup skipped"]
    assert len(skipped) == 1
    assert skipped[0].__dict__["reason"] == "not_processing"
    assert skipped[0].__dict__["doc_id"] == str(doc.id)
    await assert_no_failed_doc_has_vectors(env)


async def test_cleanup_failure_leaves_row_processing_and_reraises_original(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-08 (P14)
    caplog.set_level(logging.DEBUG)
    doc = await _thirty_doc(env)
    calls = 0

    async def before_upsert() -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            env.index.fail_with = RuntimeError("delete down")
            raise UpstreamUnavailableError()

    env.index.before_upsert = before_upsert
    with pytest.raises(UpstreamUnavailableError):
        await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    row = await read_row(env, doc.id)
    assert row.status == "processing" and row.error_message is None
    assert len(_delete_calls(env)) == 1
    assert len(records_of(env.index, kb_ns(env.seed), doc.id)) == 2  # why `failed` is not written
    errors = [r for r in caplog.records if r.getMessage() == "ingestion cleanup failed"]
    assert len(errors) == 1
    assert errors[0].levelno == logging.ERROR
    assert errors[0].__dict__["error_type"] == "RuntimeError"
    assert errors[0].__dict__["doc_id"] == str(doc.id)
    await assert_no_failed_doc_has_vectors(env)


async def test_cleanup_never_follows_corrupted_namespace(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    doc = await pending_doc(env, env.seed.scope_admin, DocScope.KB, "Bad.txt", data)
    async with env.sessions() as s:
        await s.execute(
            update(Document)
            .where(Document.id == doc.id)
            .values(namespace=env.seed.org_b.active_kb_namespace)
        )
        await s.commit()
    with pytest.raises(ScopeMismatchError):
        await make_pipeline(env).run(doc.id)
    assert env.index.calls_of("delete") == [] and env.index.calls_of("upsert") == []
    row = await read_row(env, doc.id)
    assert row.status == "processing" and row.error_message is None
    errors = [r for r in caplog.records if r.getMessage() == "ingestion cleanup failed"]
    assert len(errors) == 1 and errors[0].__dict__["error_type"] == "ScopeMismatchError"
    await assert_no_failed_doc_has_vectors(env)


async def test_failure_logs_cause_with_request_id_and_no_text(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-10
    caplog.set_level(logging.DEBUG)
    configure_logging("DEBUG", stream=io.StringIO())
    doc = await pending_doc(
        env, env.seed.scope_admin, DocScope.KB, MARKER_NAME, f"{MARKER}\n".encode()
    )
    env.embeddings.fail_with = UpstreamUnavailableError()
    resources = JobResources(env.settings, env.storage, env.index, env.embeddings)
    bt = BackgroundTasks()
    token = request_id_var.set("req-2-4-3")
    try:
        BackgroundTasksJobRunner(bt, env.sessions, resources=resources).enqueue(
            ingest_document, doc.id
        )
    finally:
        request_id_var.reset(token)
    await bt()
    row = await read_row(env, doc.id)
    assert row.status == "failed"
    (record,) = _failed_records(caplog)
    assert record.__dict__["doc_id"] == str(doc.id)
    assert record.__dict__["stage"] == "embed"
    assert record.__dict__["error_type"] == "UpstreamUnavailableError"
    assert record.__dict__["error_code"] == "upstream_unavailable"
    (job_failed,) = [r for r in caplog.records if r.getMessage() == "job failed"]
    for r in (record, job_failed):
        assert json.loads(JsonFormatter().format(r))["request_id"] == "req-2-4-3"
    for r in caplog.records:
        hay = _log_haystack(r) + JsonFormatter().format(r)
        assert "Zebra quartz" not in hay and "marker 7731" not in hay
        assert "Secret_Name_Marker" not in hay
    assert row.error_message is not None
    assert "Zebra" not in row.error_message and "Secret_Name" not in row.error_message
    await assert_no_failed_doc_has_vectors(env)


async def test_EV_10_unexpected_error_text_never_reaches_failure_record_or_row(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    doc = await pending_doc(
        env, env.seed.scope_admin, DocScope.KB, MARKER_NAME, f"{MARKER}\n".encode()
    )
    env.embeddings.fail_with = RuntimeError("Zebra quartz internal detail")
    with pytest.raises(RuntimeError):
        await make_pipeline(env).run(doc.id)
    failed = _failed_records(caplog)
    assert len(failed) == 1
    for r in failed:
        assert "Zebra" not in _log_haystack(r)
    assert (await read_row(env, doc.id)).error_message == JOB_FAILED_MESSAGE
    await assert_no_failed_doc_has_vectors(env)


async def test_usage_write_failure_does_not_skip_cleanup(
    env: _Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:  # EV-11 (usage-write error)
    caplog.set_level(logging.DEBUG)
    doc = await _thirty_doc(env)
    calls = 0
    armed = False

    async def before_upsert() -> None:
        nonlocal calls, armed
        calls += 1
        if calls == 2:
            armed = True  # the failure handler's own usage write will now fail
            raise UpstreamUnavailableError()

    env.index.before_upsert = before_upsert
    real = UsageLogRepository.record

    async def flaky(self: UsageLogRepository, scope: Scope, event: Any) -> Any:
        if armed:
            raise RuntimeError("usage db down")
        return await real(self, scope, event)

    monkeypatch.setattr(UsageLogRepository, "record", flaky)
    with pytest.raises(UpstreamUnavailableError):
        await make_pipeline(env, batch_size=2, chunker=_small_chunker()).run(doc.id)
    assert (await read_row(env, doc.id)).status == "failed"
    assert records_of(env.index, kb_ns(env.seed), doc.id) == {}
    assert any(r.getMessage() == "could not record usage after failure" for r in caplog.records)
    await assert_no_failed_doc_has_vectors(env)


async def test_ac_2_4_03_scanned_pdf_upload_over_http_ends_failed(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    sessions: async_sessionmaker[AsyncSession],
    seeded: _Seed,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:  # EV-06, EV-10
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    settings = get_settings()
    app = create_app()
    caplog.set_level(logging.DEBUG)
    storage = TempDirFileStorage(tmp_path / "store")
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    access = create_access_token(
        settings, user_id=seeded.admin.id, organization_id=seeded.org_a.id, role=UserRole.ADMIN
    )
    admin = create_admin_token(settings, user_id=seeded.admin.id, organization_id=seeded.org_a.id)
    data = (SEED / "Scanned_Notice.pdf").read_bytes()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            r = await client.post(
                "/api/v1/admin/documents",
                headers={"Authorization": f"Bearer {access}", "X-Admin-Token": admin},
                files={"file": ("Scanned_Notice.pdf", data, "application/octet-stream")},
                data={"category": "HR", "effective_date": "2026-01-15"},
            )
        assert r.status_code == 202, r.text
        assert r.json()["status"] == "pending"
        async with sessions() as s:
            row = (await s.execute(select(Document))).scalar_one()
        assert row.status == "failed"
        assert row.error_message == NO_TEXT_LAYER_MESSAGE
        index: InMemoryVectorIndex = app.state.vector_index
        assert records_of(index, seeded.org_a.active_kb_namespace, row.id) == {}
        (record,) = _failed_records(caplog)
        rid = r.headers["X-Request-ID"]
        assert json.loads(JsonFormatter().format(record))["request_id"] == rid
    finally:
        await app.state.db_engine.dispose()
