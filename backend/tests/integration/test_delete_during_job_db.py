"""A delete racing the ingestion job, on a real database and the fakes (spec 2.4.6, P1-P4).

Eval cases EV-06 (P1) and EV-07 (P2, P3, P4) of docs/plans/2.4.6-eval.md. Closes the 2.4.2 plan A5
carry-over: a delete racing an in-flight batch must not leave vectors. Fixtures and helpers are
copied from test_ingestion_job_db.py / test_replace_swap_db.py, not imported.
"""

import asyncio
import hashlib
import logging
import math
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.scope import Scope
from app.core.security import hash_password
from app.ingestion.chunker import Chunker
from app.ingestion.file_validation import detect_type
from app.ingestion.parsing import parse_document
from app.ingestion.structure_aware_chunker import StructureAwareChunker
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
from app.services.document_delete import DeletionRepositories, DocumentDeletionService
from app.services.ingestion_job import IngestionPipeline, IngestOutcome, JobRepositories
from tests.fakes import TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret


# -- test doubles ----------------------------------------------------------------------------------
class HookedEmbeddings(FakeEmbeddingProvider):
    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.before: Callable[[int], Awaitable[None]] | None = None
        self.count = 0

    async def embed_documents(self, texts: Sequence[str], *, usage: Any) -> list[list[float]]:
        self.count += 1
        if self.before is not None:
            await self.before(self.count)
        return await super().embed_documents(texts, usage=usage)


class HookedIndex(InMemoryVectorIndex):
    def __init__(self, dimension: int = 3072) -> None:
        super().__init__(dimension)
        self.before_upsert: Callable[[], Awaitable[None]] | None = None
        self.upsert_log: list[tuple[int, list[str]]] = []  # (position in calls, record ids)
        self.captured: list[tuple[str, list[float]]] = []

    async def upsert(self, namespace: str, records: Sequence[IndexRecord]) -> None:
        if self.before_upsert is not None:
            await self.before_upsert()
        self.upsert_log.append((len(self.calls), [r.id for r in records]))
        await super().upsert(namespace, records)
        self.captured.extend((r.id, list(r.values)) for r in records)


class SpyStorage(TempDirFileStorage):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.on_save: Callable[[], Awaitable[None]] | None = None

    async def save(self, data: bytes) -> str:
        key = await super().save(data)
        if self.on_save is not None:
            await self.on_save()
        return key


@dataclass
class _Seed:
    org_a: Organization
    admin: User

    @property
    def scope_admin(self) -> Scope:
        return Scope(self.org_a.id, self.admin.id, UserRole.ADMIN)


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
    admin = User(
        id=uuid.uuid4(),
        organization_id=org_a.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash=hash_password(PW),
        role="admin",
    )
    async with sessions() as s:
        for obj in (org_a, admin):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, admin)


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
def thirty_paragraphs() -> bytes:
    paragraphs = [
        f"Paragraph {i} describes policy item number {i} with distinct words zeta{i} alpha{i} "
        f"beta{i} gamma{i} delta{i} covering the topic in plain detail for all staff members."
        for i in range(30)
    ]
    return "\n\n".join(paragraphs).encode("utf-8")


def small_chunker() -> StructureAwareChunker:
    return StructureAwareChunker(min_tokens=20, max_tokens=40, overlap_tokens=5)


async def pending_doc(env: _Env, filename: str, data: bytes) -> Document:
    detected = detect_type(data, max_upload_mb=10)
    key = await env.storage.save(data)
    async with env.sessions() as s:
        row = await DocumentRepository(s).create_pending(
            env.seed.scope_admin,
            doc_scope=DocScope.KB,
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
        units, env.storage, env.embeddings, chunker or small_chunker(), batch_size=batch_size
    )


def make_service(env: _Env) -> DocumentDeletionService:
    """Built on the pipeline's own sessions, index and storage; like ``provide_deletion_units``."""

    @asynccontextmanager
    async def units() -> AsyncIterator[DeletionRepositories]:
        async with env.sessions() as session:
            try:
                yield DeletionRepositories(
                    DocumentRepository(session),
                    VectorRepository(session, env.index, dimension=env.settings.embedding_dim),
                    AuditLogRepository(session),
                )
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    return DocumentDeletionService(units, env.storage)


async def read_row(env: _Env, doc_id: uuid.UUID) -> Document | None:
    async with env.sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one_or_none()


def kb_ns(env: _Env) -> str:
    return env.seed.org_a.active_kb_namespace


def records_with_prefix(env: _Env, doc_id: uuid.UUID) -> list[str]:
    prefix = f"{doc_id}#"
    return [i for i in env.index.namespaces.get(kb_ns(env), {}) if i.startswith(prefix)]


async def query_kb(env: _Env, values: Sequence[float]) -> list[VectorMatch]:
    async with env.sessions() as s:
        repo = VectorRepository(s, env.index, dimension=env.settings.embedding_dim)
        return await repo.query(env.seed.scope_admin, values, top_k=env.settings.top_k)


def delete_position(env: _Env, doc: Document) -> int:
    return next(
        i
        for i, c in enumerate(env.index.calls)
        if c.op == "delete" and c.prefix == f"{doc.id}#" and c.namespace == doc.namespace
    )


def assert_deletes_targeted(env: _Env, targets: Sequence[Document]) -> None:
    allowed = {(t.namespace, f"{t.id}#") for t in targets}
    for call in env.index.calls_of("delete"):
        assert (call.namespace, call.prefix) in allowed


async def assert_nothing_left(env: _Env, doc: Document, caplog: pytest.LogCaptureFixture) -> None:
    assert records_with_prefix(env, doc.id) == []
    assert await read_row(env, doc.id) is None
    assert env.stored_files() == []
    for _rid, values in env.index.captured:  # every vector the job wrote is unreachable
        assert all(m.doc_id != doc.id for m in await query_kb(env, values))
    messages = {r.getMessage() for r in caplog.records}
    assert "ingestion ready" not in messages
    assert "ingestion marked failed" not in messages
    assert_deletes_targeted(env, [doc])


# -- P1 / EV-06 ------------------------------------------------------------------------------------
async def test_edge_delete_racing_a_batch_waits_for_the_upsert_and_leaves_no_vectors(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-06, closes 2.4.2 A5 / WR-01
    caplog.set_level(logging.INFO)
    data = thirty_paragraphs()
    doc = await pending_doc(env, "Race.txt", data)
    mime = detect_type(data, max_upload_mb=10).mime_type
    chunks = small_chunker().split(parse_document(mime, data))
    assert math.ceil(len(chunks) / 2) >= 3  # not vacuous: at least three batches
    service = make_service(env)
    state: dict[str, Any] = {"upserts": 0, "task": None, "blocked": None}

    async def before_upsert() -> None:
        state["upserts"] += 1
        if state["upserts"] == 2:
            state["task"] = asyncio.create_task(
                service.delete(env.seed.scope_admin, DocScope.KB, doc.id)
            )
            await asyncio.sleep(0.2)
            state["blocked"] = not state["task"].done()

    env.index.before_upsert = before_upsert
    outcome = await make_pipeline(env).run(doc.id)

    assert state["blocked"] is True, "mark_deleting must wait for the batch lock"
    await state["task"]  # finishes without error
    assert outcome is IngestOutcome.STOPPED
    assert len(env.index.upsert_log) == 2
    position = delete_position(env, doc)
    assert all(pos < position for pos, _ids in env.index.upsert_log)
    assert state["upserts"] >= 2
    await assert_nothing_left(env, doc, caplog)


# -- P2 / EV-07 ------------------------------------------------------------------------------------
async def test_edge_delete_between_batches_job_stops_and_written_vectors_are_removed(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-07
    caplog.set_level(logging.INFO)
    doc = await pending_doc(env, "Race.txt", thirty_paragraphs())
    service = make_service(env)
    done: list[bool] = []

    async def before_embed(n: int) -> None:
        if n == 2:  # batch 1 is already upserted
            assert len(records_with_prefix(env, doc.id)) >= 2
            await service.delete(env.seed.scope_admin, DocScope.KB, doc.id)
            done.append(True)

    env.embeddings.before = before_embed
    outcome = await make_pipeline(env).run(doc.id)
    assert done == [True]
    assert outcome is IngestOutcome.STOPPED
    deleted = [r for r in caplog.records if r.getMessage() == "document deleted"]
    assert len(deleted) == 1 and deleted[0].__dict__["vectors_deleted"] >= 2
    assert len(env.index.upsert_log) == 1
    position = delete_position(env, doc)
    assert all(pos < position for pos, _ids in env.index.upsert_log)
    await assert_nothing_left(env, doc, caplog)


# -- P3 / EV-07 ------------------------------------------------------------------------------------
async def test_edge_delete_while_pending_job_then_skips(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-07
    caplog.set_level(logging.INFO)
    doc = await pending_doc(env, "Race.txt", thirty_paragraphs())
    assert len(env.stored_files()) == 1
    await make_service(env).delete(env.seed.scope_admin, DocScope.KB, doc.id)
    assert await make_pipeline(env).run(doc.id) is IngestOutcome.SKIPPED
    skipped = [r for r in caplog.records if r.getMessage() == "ingestion skipped"]
    assert [r.__dict__["reason"] for r in skipped] == ["not_found"]
    assert env.index.calls_of("upsert") == []
    await assert_nothing_left(env, doc, caplog)


# -- P4 / EV-07 ------------------------------------------------------------------------------------
async def test_edge_delete_during_text_stage_job_discards_its_text_file(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:  # EV-07
    caplog.set_level(logging.INFO)
    doc = await pending_doc(env, "Race.txt", thirty_paragraphs())
    service = make_service(env)
    fired: list[bool] = []

    async def on_save() -> None:
        env.storage.on_save = None
        await service.delete(env.seed.scope_admin, DocScope.KB, doc.id)
        fired.append(True)

    env.storage.on_save = on_save
    outcome = await make_pipeline(env).run(doc.id)
    assert fired == [True]
    assert outcome is IngestOutcome.STOPPED
    stopped = [r for r in caplog.records if r.getMessage() == "ingestion stopped"]
    assert [r.__dict__["stage"] for r in stopped] == ["text"]
    assert env.index.calls_of("upsert") == []
    await assert_nothing_left(env, doc, caplog)
