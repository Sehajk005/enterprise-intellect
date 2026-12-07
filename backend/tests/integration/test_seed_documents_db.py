"""Spec 2.6.1 integration tests 16-22 and 25 (plus eval cases EV-07, EV-08, EV-09, EV-17).

The seed's documents step against the throwaway Postgres DB (``docker compose up -d db``) with
the fakes: ``InMemoryVectorIndex``, ``FakeEmbeddingProvider`` and a temp-dir file storage. Every
document goes through the real ``IngestionService`` and ingestion job.
"""

# Fixtures are imported from another test module and used by name (pytest fixture pattern).
# ruff: noqa: F811

import asyncio
import hashlib
import shutil
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import (
    EMPTY_DOCUMENT_MESSAGE,
    NO_TEXT_LAYER_MESSAGE,
    UNREADABLE_DOCUMENT_MESSAGE,
    UpstreamUnavailableError,
)
from app.core.jobs import ingest_document
from app.core.scope import Scope
from app.models import AuditLog, Document, Organization, UsageLog, User
from app.models.enums import DocScope, UserRole
from app.providers import get_job_runner
from app.providers.fake_embeddings import FakeEmbeddingProvider, fake_vector
from app.providers.fake_vectors import Call, InMemoryVectorIndex
from app.providers.jobs import JobResources
from app.providers.vectors import IndexRecord
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import VectorRepository
from app.services.ingestion import IngestionService, UploadRequest
from app.services.ingestion_job import JOB_FAILED_MESSAGE, JOB_UPSTREAM_FAILED_MESSAGE
from scripts import seed
from scripts.seed import SeedResult
from scripts.seed_documents import (
    SEED_DOCS_DIR,
    SEED_MANIFEST,
    DocumentsResult,
    SeedDoc,
    SeedProviders,
    run_documents,
)
from tests.fakes import TempDirFileStorage
from tests.integration.test_seed_demo_reset_db import (  # noqa: F401  (fixtures used by name)
    schema,
    seed_env,
    sessions,
)
from tests.unit.test_seed_documents_unit import _fact_prefixes

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
FIXED_MESSAGES = {
    NO_TEXT_LAYER_MESSAGE,
    UNREADABLE_DOCUMENT_MESSAGE,
    EMPTY_DOCUMENT_MESSAGE,
    JOB_FAILED_MESSAGE,
    JOB_UPSTREAM_FAILED_MESSAGE,
}
HR_NAME = "HR_Leave_Policy_v2.pdf"
TXT = "Remote_Work_Guidelines.txt"
FAST: dict[str, Any] = {"settle_timeout_s": 30.0, "poll_interval_s": 0.02}


class DownIndex(InMemoryVectorIndex):
    """An index whose upsert fails with an outage while ``down`` is set."""

    def __init__(self, dimension: int = 3072) -> None:
        super().__init__(dimension)
        self.down = False

    async def upsert(self, namespace: str, records: Sequence[IndexRecord]) -> None:
        if self.down:
            self.calls.append(Call("upsert", namespace, count=len(records)))
            raise UpstreamUnavailableError()
        await super().upsert(namespace, records)


@dataclass
class Env:
    settings: Settings
    sessions: Sessions
    accounts: SeedResult
    providers: SeedProviders
    index: InMemoryVectorIndex
    embeddings: FakeEmbeddingProvider
    storage_root: Path

    @property
    def scope(self) -> Scope:
        return Scope(self.accounts.organization_id, self.accounts.admin_id, UserRole.ADMIN)

    async def run(
        self, manifest: tuple[SeedDoc, ...] = SEED_MANIFEST, seed_dir: Path = SEED_DOCS_DIR
    ) -> DocumentsResult:
        return await run_documents(
            self.settings,
            self.accounts,
            seed_dir=seed_dir,
            manifest=manifest,
            providers=self.providers,
            **FAST,
        )

    async def docs(self) -> list[Document]:
        async with self.sessions() as s:
            rows = await s.scalars(
                select(Document)
                .where(Document.organization_id == self.accounts.organization_id)
                .order_by(Document.created_at, Document.id)
            )
            return list(rows)

    async def kb_namespace(self) -> str:
        async with self.sessions() as s:
            ns = await s.scalar(
                select(Organization.active_kb_namespace).where(
                    Organization.id == self.accounts.organization_id
                )
            )
            assert ns is not None
            return ns

    async def audit_actions(self) -> Counter[str]:
        async with self.sessions() as s:
            return Counter(await s.scalars(select(AuditLog.action)))

    async def count(self, model: Any) -> int:
        async with self.sessions() as s:
            return int(await s.scalar(select(func.count()).select_from(model)) or 0)

    def stored_files(self) -> list[str]:
        return sorted(
            str(p.relative_to(self.storage_root))
            for p in self.storage_root.rglob("*")
            if p.is_file()
        )


async def _make_env(
    settings: Settings,
    sessions: Sessions,
    tmp_path: Path,
    index: InMemoryVectorIndex | None = None,
    *,
    demo_users: bool = False,
) -> Env:
    accounts = await seed.run(settings, demo_users=demo_users)
    index = index if index is not None else InMemoryVectorIndex(settings.embedding_dim)
    embeddings = FakeEmbeddingProvider.from_settings(settings)
    root = tmp_path / "storage"
    providers = SeedProviders(
        storage=TempDirFileStorage(root), vector_index=index, embeddings=embeddings
    )
    return Env(settings, sessions, accounts, providers, index, embeddings, root)


@pytest.fixture
async def env(seed_env: Settings, sessions: Sessions, tmp_path: Path) -> Env:
    return await _make_env(seed_env, sessions, tmp_path)


@pytest.fixture
async def seeded(env: Env) -> tuple[Env, DocumentsResult]:
    return env, await env.run()


def _subset(tmp_path: Path, names: Sequence[str]) -> tuple[Path, tuple[SeedDoc, ...]]:
    folder = tmp_path / "seed_docs"
    folder.mkdir()
    entries = {e.path: e for e in SEED_MANIFEST}
    for name in names:
        shutil.copy(SEED_DOCS_DIR / name, folder / name)
    return folder, tuple(entries[n] for n in names)


def _by_filename(rows: Sequence[Document]) -> dict[str, list[Document]]:
    grouped: dict[str, list[Document]] = {}
    for row in rows:
        grouped.setdefault(row.filename, []).append(row)
    return grouped


def _manifest_hash(entry: SeedDoc) -> str:
    return hashlib.sha256((SEED_DOCS_DIR / entry.path).read_bytes()).hexdigest()


def _ids_of(index: InMemoryVectorIndex, namespace: str, doc_id: uuid.UUID) -> list[str]:
    return [i for i in index.ids(namespace) if i.startswith(f"{doc_id}#")]


# 16 (+ EV-01)
async def test_AC_2_6_01_fresh_seed_every_document_except_scanned_is_ready(
    seeded: tuple[Env, DocumentsResult],
) -> None:
    env, result = seeded
    index = env.index
    assert result.index_created is True
    ops = [c.op for c in index.calls]
    assert ops.index("ensure_index") < ops.index("upsert")

    rows = await env.docs()
    assert len(rows) == 7
    assert all(r.scope == "kb" and r.uploaded_by == env.accounts.admin_id for r in rows)
    categories = {_manifest_hash(e): e.category for e in SEED_MANIFEST}
    assert {r.content_hash: r.category for r in rows} == categories

    active = {r.filename: r for r in rows if r.status != "superseded"}
    assert set(active) == {
        HR_NAME,
        "IT_Acceptable_Use.docx",
        "Travel_and_Expense.pdf",
        "Code_of_Conduct.pdf",
        TXT,
        "Scanned_Notice.pdf",
    }
    for name, row in active.items():
        if name == "Scanned_Notice.pdf":
            assert row.status == "failed"
            assert row.error_message == NO_TEXT_LAYER_MESSAGE
        else:
            assert row.status == "ready", name
    assert active[HR_NAME].version == 2
    v1 = next(r for r in rows if r.filename == HR_NAME and r.version == 1)
    assert v1.status == "superseded"
    assert v1.superseded_by == active[HR_NAME].id

    kb_ns = await env.kb_namespace()
    assert set(index.namespaces) == {kb_ns}
    ready = [r for r in rows if r.status == "ready"]
    assert len(ready) == 5
    for r in ready:
        assert r.chunk_count and r.chunk_count > 0
        assert len(_ids_of(index, kb_ns, r.id)) == r.chunk_count
    assert len(index.ids(kb_ns)) == sum(r.chunk_count or 0 for r in ready)

    audit = await env.audit_actions()
    assert audit["doc.upload"] == 6
    assert audit["doc.replace"] == 1

    assert result.failed_files == []
    scanned = next(r for r in result.rows if r.file == "Scanned_Notice.pdf")
    assert scanned.outcome == "expected_failure"


# 17 (+ EV-02)
async def test_AC_2_6_01_second_run_adds_nothing_NFR_2_6_01(
    seeded: tuple[Env, DocumentsResult],
) -> None:
    env, _ = seeded
    before_rows = [(r.id, r.status, r.version) for r in await env.docs()]
    before = (
        await env.count(AuditLog),
        await env.count(UsageLog),
        env.index.snapshot(),
        len(env.embeddings.calls),
        env.stored_files(),
        len(env.index.calls_of("upsert")),
    )
    again = await env.run()
    assert [r.action for r in again.rows] == ["skipped"] * len(SEED_MANIFEST)
    assert again.index_created is False
    assert [(r.id, r.status, r.version) for r in await env.docs()] == before_rows
    after = (
        await env.count(AuditLog),
        await env.count(UsageLog),
        env.index.snapshot(),
        len(env.embeddings.calls),
        env.stored_files(),
        len(env.index.calls_of("upsert")),
    )
    assert after == before
    assert again.failed_files == []


# 18 (+ EV-03)
async def test_edge_v1_then_v2_is_a_replace_with_real_versions(env: Env, tmp_path: Path) -> None:
    folder, manifest = _subset(tmp_path, ["HR_Leave_Policy_v1.pdf", "HR_Leave_Policy_v2.pdf"])
    result = await env.run(manifest, folder)
    rows = await env.docs()
    v1 = next(r for r in rows if r.version == 1)
    v2 = next(r for r in rows if r.version == 2)
    assert (v1.status, v2.status) == ("superseded", "ready")
    assert v1.version_group_id == v2.version_group_id
    assert v1.filename == v2.filename == HR_NAME
    assert [r.action for r in result.rows] == ["uploaded", "replaced"]

    async with env.sessions() as s:
        audits = list(await s.scalars(select(AuditLog).order_by(AuditLog.created_at)))
    assert [a.action for a in audits] == ["doc.upload", "doc.replace"]
    detail = audits[1].detail
    assert detail["old_version"] == 1
    assert detail["new_version"] == 2
    assert detail["old_document_id"] == str(v1.id)

    kb_ns = await env.kb_namespace()
    assert _ids_of(env.index, kb_ns, v1.id) == []
    records = env.index.namespaces[kb_ns].values()
    hr_records = [r for r in records if r.metadata["filename"] == HR_NAME]
    assert hr_records
    assert all(r.metadata["doc_version"] == 2 for r in hr_records)
    assert all(r.metadata["doc_id"] == str(v2.id) for r in hr_records)


# 19 (+ EV-05)
async def test_FR_2_6_02_scanned_notice_is_reported_as_expected(env: Env, tmp_path: Path) -> None:
    folder, manifest = _subset(tmp_path, [TXT, "Scanned_Notice.pdf"])
    result = await env.run(manifest, folder)
    scanned_row = next(r for r in result.rows if r.file == "Scanned_Notice.pdf")
    assert scanned_row.status == "failed"
    assert scanned_row.outcome == "expected_failure"
    doc = next(r for r in await env.docs() if r.filename == "Scanned_Notice.pdf")
    assert doc.error_message == NO_TEXT_LAYER_MESSAGE
    assert _ids_of(env.index, await env.kb_namespace(), doc.id) == []
    assert result.failed_files == []


# 20 (+ EV-13)
async def test_error_row_non_scanned_failure_is_named(env: Env, tmp_path: Path) -> None:
    folder = tmp_path / "seed_docs"
    folder.mkdir()
    (folder / "Broken.pdf").write_bytes(b"%PDF-1.4\n" + b"\x00garbage\xff" * 50)
    shutil.copy(SEED_DOCS_DIR / TXT, folder / TXT)
    manifest = (SeedDoc("Broken.pdf", "General"), SeedDoc(TXT, "HR"))
    result = await env.run(manifest, folder)
    broken = next(r for r in result.rows if r.file == "Broken.pdf")
    assert broken.status == "failed"
    assert broken.outcome == "failed"
    assert broken.note in FIXED_MESSAGES
    assert result.failed_files == ["Broken.pdf"]
    rows = _by_filename(await env.docs())
    assert rows[TXT][0].status == "ready"
    assert _ids_of(env.index, await env.kb_namespace(), rows["Broken.pdf"][0].id) == []


# 21 (+ EV-14)
async def test_edge_pinecone_outage_names_file_and_rerun_resumes(
    seed_env: Settings, sessions: Sessions, tmp_path: Path
) -> None:
    index = DownIndex(seed_env.embedding_dim)
    env = await _make_env(seed_env, sessions, tmp_path, index)
    folder, manifest = _subset(tmp_path, [TXT, "Code_of_Conduct.pdf"])

    index.down = True
    first = await env.run(manifest, folder)
    assert sorted(first.failed_files) == sorted([TXT, "Code_of_Conduct.pdf"])
    assert all(r.status == "failed" and r.note == JOB_UPSTREAM_FAILED_MESSAGE for r in first.rows)
    first_ids = {r.filename: r.id for r in await env.docs()}
    assert len(first_ids) == 2
    assert index.ids(await env.kb_namespace()) == set()

    index.down = False
    second = await env.run(manifest, folder)
    assert [r.action for r in second.rows] == ["retried", "retried"]
    assert [r.status for r in second.rows] == ["ready", "ready"]
    assert second.failed_files == []
    rows = await env.docs()
    assert {r.filename: r.id for r in rows} == first_ids
    audit = await env.audit_actions()
    assert audit["doc.retry"] == 2
    kb_ns = await env.kb_namespace()
    for r in rows:
        assert r.chunk_count and len(_ids_of(index, kb_ns, r.id)) == r.chunk_count


# 22
async def test_name_conflict_with_a_different_file_fails_named_and_leaves_existing_untouched(
    env: Env, tmp_path: Path
) -> None:
    tasks = BackgroundTasks()
    jobs = get_job_runner(
        env.settings,
        background_tasks=tasks,
        sessionmaker=env.sessions,
        resources=JobResources(env.settings, env.providers.storage, env.index, env.embeddings),
    )
    async with env.sessions() as s, s.begin():
        service = IngestionService(
            DocumentRepository(s),
            env.providers.storage,
            jobs,
            env.settings,
            ingest_job=ingest_document,
            audit=AuditLogRepository(s),
        )
        other = (SEED_DOCS_DIR / TXT).read_bytes() + b"\nAn extra line that changes the hash.\n"
        await service.start_upload(env.scope, DocScope.KB, UploadRequest(other, TXT, "HR"))
    await tasks()
    before = [(r.id, r.content_hash, r.status, r.version) for r in await env.docs()]
    assert len(before) == 1 and before[0][2] == "ready"

    folder, manifest = _subset(tmp_path, [TXT])
    result = await env.run(manifest, folder)
    row = result.rows[0]
    assert row.outcome == "failed"
    assert row.note.startswith("duplicate_name:")
    assert result.failed_files == [TXT]
    assert [(r.id, r.content_hash, r.status, r.version) for r in await env.docs()] == before


# 25
@pytest.mark.parametrize("settles", [True, False], ids=["settled_by_other_process", "never"])
async def test_in_flight_row_is_polled_until_settled_or_reported(
    env: Env, tmp_path: Path, settles: bool
) -> None:
    folder, manifest = _subset(tmp_path, [TXT])
    data = (SEED_DOCS_DIR / TXT).read_bytes()
    async with env.sessions() as s, s.begin():
        row = await DocumentRepository(s).create_pending(
            env.scope,
            doc_scope=DocScope.KB,
            filename=TXT,
            mime_type="text/plain",
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
            raw_path="unused",
            category="HR",
            effective_date=None,
        )
        doc_id = row.id

    async def settle() -> None:
        await asyncio.sleep(0.1)
        async with env.sessions() as s, s.begin():
            await s.execute(update(Document).where(Document.id == doc_id).values(status="ready"))

    helper = asyncio.create_task(settle()) if settles else None
    result = await run_documents(
        env.settings,
        env.accounts,
        seed_dir=folder,
        manifest=manifest,
        providers=env.providers,
        settle_timeout_s=3.0 if settles else 0.15,
        poll_interval_s=0.02,
    )
    if helper is not None:
        await helper
    row_out = result.rows[0]
    if settles:
        assert (row_out.action, row_out.outcome) == ("waited", "ok")
        assert result.failed_files == []
    else:
        assert row_out.outcome == "failed"
        assert "still pending" in row_out.note
        assert result.failed_files == [TXT]


# EV-07
async def test_EV_07_every_seeded_record_has_the_citation_metadata(
    seeded: tuple[Env, DocumentsResult],
) -> None:
    env, _ = seeded
    rows = {r.id: r for r in await env.docs()}
    kb_ns = await env.kb_namespace()
    allowed = {
        HR_NAME,
        "IT_Acceptable_Use.docx",
        "Travel_and_Expense.pdf",
        "Code_of_Conduct.pdf",
        TXT,
    }
    records = list(env.index.namespaces[kb_ns].values())
    assert records
    hr_pages: set[int] = set()
    for rec in records:
        md = rec.metadata
        row = rows[uuid.UUID(str(md["doc_id"]))]
        assert md["filename"] in allowed
        assert not str(md["filename"]).endswith("v1.pdf")
        assert md["doc_version"] == row.version
        assert md["chunker_version"] == row.chunker_version
        assert md["embedding_model"] == env.embeddings.model
        if row.mime_type == "application/pdf":
            page = md["page"]
            assert isinstance(page, int) and 1 <= page <= (row.page_count or 0)
            if md["filename"] == HR_NAME:
                hr_pages.add(page)
        elif row.filename == TXT:
            assert "page" not in md
    assert 2 in hr_pages
    for row in rows.values():
        if row.status == "ready":
            assert row.embedding_dim == env.settings.embedding_dim


# EV-08 (row hashes)
async def test_EV_08_seeded_row_hashes_match_corpus_facts(
    seeded: tuple[Env, DocumentsResult],
) -> None:
    env, _ = seeded
    prefixes = _fact_prefixes()
    by_hash = {r.content_hash: r for r in await env.docs()}
    for entry in SEED_MANIFEST:
        digest = _manifest_hash(entry)
        assert digest.startswith(prefixes[entry.path]), entry.path
        assert digest in by_hash, f"{entry.path} was not stored with its own hash"
        assert by_hash[digest].content_hash.startswith(prefixes[entry.path]), entry.path


# EV-09
async def test_EV_09_only_the_seed_orgs_kb_namespace_holds_records(
    seed_env: Settings, sessions: Sessions, tmp_path: Path
) -> None:
    env = await _make_env(seed_env, sessions, tmp_path, demo_users=True)
    await env.run()
    kb_ns = await env.kb_namespace()
    populated = {ns for ns, recs in env.index.namespaces.items() if recs}
    assert populated == {kb_ns}
    assert not any("_user_" in ns for ns in env.index.namespaces)
    async with sessions() as s:
        globex = await s.scalar(select(Organization).where(Organization.name == "Globex Corp"))
        assert globex is not None
        assert not env.index.namespaces.get(globex.active_kb_namespace)
        user_c = await s.scalar(select(User).where(User.email == "user_c@example.com"))
        assert user_c is not None
        scope_c = Scope(globex.id, user_c.id, UserRole(user_c.role))
        matches = await VectorRepository(s, env.index, dimension=3072).query(
            scope_c, fake_vector("casual leave", 3072), top_k=5
        )
    assert matches == []


# EV-17
async def test_EV_17_top_5_retrieval_returns_hr_v2_and_never_v1(
    seeded: tuple[Env, DocumentsResult],
) -> None:
    env, _ = seeded
    rows = await env.docs()
    v1 = next(r for r in rows if r.filename == HR_NAME and r.version == 1)
    ready_ids = {r.id for r in rows if r.status == "ready"}
    async with env.sessions() as s:
        matches = await VectorRepository(s, env.index, dimension=3072).query(
            env.scope,
            fake_vector("How many casual leave days do employees get?", 3072),
            top_k=5,
        )
    assert matches
    assert any(m.filename == HR_NAME and m.doc_version == 2 for m in matches)
    assert all(m.doc_id != v1.id for m in matches)
    assert all(m.doc_id in ready_ids for m in matches)
