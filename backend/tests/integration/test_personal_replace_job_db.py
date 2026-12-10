"""The ready step re-points personal upload chats (spec 4.1.2), at pipeline level."""

import hashlib
import uuid
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.scope import Scope
from app.ingestion.file_validation import detect_type
from app.ingestion.structure_aware_chunker import StructureAwareChunker
from app.models import Base, Chat, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.jobs import JobContext
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.vectors import VectorRepository
from app.services.ingestion_job import IngestionPipeline, IngestOutcome, JobRepositories
from tests.fakes import TempDirFileStorage

pytestmark = pytest.mark.integration

SEED = Path(__file__).resolve().parents[2] / "seed_docs"
V1 = (SEED / "HR_Leave_Policy_v1.pdf").read_bytes()
V2 = (SEED / "HR_Leave_Policy_v2.pdf").read_bytes()


class _SpyChats(ChatRepository):
    calls: ClassVar[list[tuple[Collection[uuid.UUID], uuid.UUID]]] = []

    async def repoint_upload_chats(
        self, scope: Scope, *, from_document_ids: Collection[uuid.UUID], to_document_id: uuid.UUID
    ) -> int:
        type(self).calls.append((list(from_document_ids), to_document_id))
        return await super().repoint_upload_chats(
            scope, from_document_ids=from_document_ids, to_document_id=to_document_id
        )


@dataclass
class _Env:
    sessions: async_sessionmaker[AsyncSession]
    org: Organization
    user: User
    admin: User
    settings: Settings
    storage: TempDirFileStorage
    index: InMemoryVectorIndex

    @property
    def u(self) -> Scope:
        return Scope(self.org.id, self.user.id, UserRole.USER)

    @property
    def ad(self) -> Scope:
        return Scope(self.org.id, self.admin.id, UserRole.ADMIN)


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
async def env(db_engine: AsyncEngine, schema: None, tmp_path: Path) -> _Env:
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    org = Organization(id=uuid.uuid4(), name="Org A")

    def mk(role: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash="x",  # pragma: allowlist secret
            role=role,
        )

    user, admin = mk("user"), mk("admin")
    async with sessions() as s:
        for obj in (org, user, admin):
            s.add(obj)
            await s.flush()
        await s.commit()
    settings = get_settings()
    _SpyChats.calls = []
    return _Env(
        sessions,
        org,
        user,
        admin,
        settings,
        TempDirFileStorage(tmp_path / "store"),
        InMemoryVectorIndex.from_settings(settings),
    )


async def _pending(
    env: _Env,
    scope: Scope,
    doc_scope: DocScope,
    data: bytes,
    *,
    group: uuid.UUID | None = None,
    version: int = 1,
) -> Document:
    key = await env.storage.save(data)
    async with env.sessions() as s:
        row = await DocumentRepository(s).create_pending(
            scope,
            doc_scope=doc_scope,
            filename="Policy.pdf",
            mime_type=detect_type(data, max_upload_mb=10).mime_type,
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
            raw_path=key,
            category="HR" if doc_scope is DocScope.KB else None,
            effective_date=None,
            version_group_id=group,
            version=version,
        )
        await s.commit()
        return row


async def _set(env: _Env, doc_id: uuid.UUID, **values: object) -> None:
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == doc_id).values(**values))
        await s.commit()


async def _row(env: _Env, doc_id: uuid.UUID) -> Document:
    async with env.sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()


async def _chat(env: _Env, chat_id: uuid.UUID) -> Chat:
    async with env.sessions() as s:
        return (await s.execute(select(Chat).where(Chat.id == chat_id))).scalar_one()


async def _make_chat(env: _Env, doc_id: uuid.UUID) -> uuid.UUID:
    async with env.sessions() as s:
        chat = await ChatRepository(s).create_upload(env.u, document_id=doc_id)
        await s.commit()
        return chat.id


def _pipeline(env: _Env, *, with_chats: bool) -> IngestionPipeline:
    ctx = JobContext("test-request", env.sessions)
    embeddings = FakeEmbeddingProvider.from_settings(env.settings)

    @asynccontextmanager
    async def units() -> AsyncIterator[JobRepositories]:
        async with ctx.session() as session:
            vectors = VectorRepository(session, env.index, dimension=env.settings.embedding_dim)
            if with_chats:
                yield JobRepositories(
                    documents=DocumentRepository(session),
                    vectors=vectors,
                    usage=UsageLogRepository(session),
                    chats=_SpyChats(session),
                )
            else:
                yield JobRepositories(
                    documents=DocumentRepository(session),
                    vectors=vectors,
                    usage=UsageLogRepository(session),
                )

    return IngestionPipeline(
        units,
        env.storage,
        embeddings,
        StructureAwareChunker(min_tokens=20, max_tokens=40, overlap_tokens=5),
        batch_size=2,
    )


async def test_first_personal_ready_does_not_repoint(env: _Env) -> None:
    v1 = await _pending(env, env.u, DocScope.PERSONAL, V1)
    chat_id = await _make_chat(env, v1.id)
    assert await _pipeline(env, with_chats=True).run(v1.id) is IngestOutcome.READY
    assert _SpyChats.calls == []
    assert (await _chat(env, chat_id)).document_id == v1.id


async def test_kb_replace_swap_never_repoints(env: _Env) -> None:
    v1 = await _pending(env, env.ad, DocScope.KB, V1)
    assert await _pipeline(env, with_chats=True).run(v1.id) is IngestOutcome.READY
    v2 = await _pending(env, env.ad, DocScope.KB, V2, group=v1.version_group_id, version=2)
    assert await _pipeline(env, with_chats=True).run(v2.id) is IngestOutcome.READY
    assert (await _row(env, v1.id)).status == "superseded"
    assert _SpyChats.calls == []
    async with env.sessions() as s:
        assert (await s.execute(select(Chat))).first() is None


async def test_pipeline_without_chats_still_swaps_personal_versions(env: _Env) -> None:
    v1 = await _pending(env, env.u, DocScope.PERSONAL, V1)
    chat_id = await _make_chat(env, v1.id)
    await _set(env, v1.id, status="ready")
    v2 = await _pending(env, env.u, DocScope.PERSONAL, V2, group=v1.version_group_id, version=2)
    assert await _pipeline(env, with_chats=False).run(v2.id) is IngestOutcome.READY
    assert (await _row(env, v1.id)).status == "superseded"
    assert (await _chat(env, chat_id)).document_id == v1.id
