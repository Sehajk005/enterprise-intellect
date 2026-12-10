"""A personal delete racing a personal Replace job (spec 4.1.3, J1-J2, docker compose up -d db)."""

import asyncio
import hashlib
import logging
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
from app.ingestion.file_validation import detect_type
from app.ingestion.structure_aware_chunker import StructureAwareChunker
from app.models import Base, Chat, Document, Message, Organization, User
from app.models.enums import DocScope, MessageRole, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.jobs import JobContext
from app.providers.vectors import IndexRecord
from app.repositories.audit_log import AuditLogRepository
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.messages import MessageRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.vectors import VectorRepository
from app.services.document_delete import DeletionRepositories, DocumentDeletionService
from app.services.ingestion_job import IngestionPipeline, IngestOutcome, JobRepositories
from tests.fakes import TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
SMALL = b"Remote work is allowed up to three days a week.\nManagers approve the schedule.\n"


class HookedIndex(InMemoryVectorIndex):
    def __init__(self, dimension: int = 3072) -> None:
        super().__init__(dimension)
        self.before_upsert: Callable[[], Awaitable[None]] | None = None

    async def upsert(self, namespace: str, records: Sequence[IndexRecord]) -> None:
        if self.before_upsert is not None:
            await self.before_upsert()
        await super().upsert(namespace, records)


@dataclass
class _Env:
    sessions: async_sessionmaker[AsyncSession]
    org: Organization
    user: User
    settings: Settings
    storage: TempDirFileStorage
    index: HookedIndex
    root: Path

    @property
    def u(self) -> Scope:
        return Scope(self.org.id, self.user.id, UserRole.USER)

    @property
    def ns(self) -> str:
        return f"org_{self.org.id}_user_{self.user.id}"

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
async def env(db_engine: AsyncEngine, schema: None, tmp_path: Path) -> _Env:
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    org = Organization(id=uuid.uuid4(), name="Org A")
    user = User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash=hash_password(PW),
        role="user",
    )
    async with sessions() as s:
        for obj in (org, user):
            s.add(obj)
            await s.flush()
        await s.commit()
    settings = get_settings()
    root = tmp_path / "store"
    return _Env(
        sessions,
        org,
        user,
        settings,
        TempDirFileStorage(root),
        HookedIndex.from_settings(settings),
        root,
    )


def thirty_paragraphs() -> bytes:
    paragraphs = [
        f"Paragraph {i} describes policy item number {i} with distinct words zeta{i} alpha{i} "
        f"beta{i} gamma{i} delta{i} covering the topic in plain detail for all staff members."
        for i in range(30)
    ]
    return "\n\n".join(paragraphs).encode("utf-8")


def make_pipeline(env: _Env) -> IngestionPipeline:
    ctx = JobContext("test-request", env.sessions)

    @asynccontextmanager
    async def units() -> AsyncIterator[JobRepositories]:
        async with ctx.session() as session:
            yield JobRepositories(
                documents=DocumentRepository(session),
                vectors=VectorRepository(session, env.index, dimension=env.settings.embedding_dim),
                usage=UsageLogRepository(session),
                chats=ChatRepository(session),
            )

    return IngestionPipeline(
        units,
        env.storage,
        FakeEmbeddingProvider.from_settings(env.settings),
        StructureAwareChunker(min_tokens=20, max_tokens=40, overlap_tokens=5),
        batch_size=2,
    )


def make_service(env: _Env) -> DocumentDeletionService:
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


async def pending(
    env: _Env, data: bytes, *, group: uuid.UUID | None = None, version: int = 1
) -> Document:
    key = await env.storage.save(data)
    async with env.sessions() as s:
        row = await DocumentRepository(s).create_pending(
            env.u,
            doc_scope=DocScope.PERSONAL,
            filename="Notes.txt",
            mime_type=detect_type(data, max_upload_mb=10).mime_type,
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
            raw_path=key,
            category=None,
            effective_date=None,
            version_group_id=group,
            version=version,
        )
        await s.commit()
        return row


async def v1_ready_with_chat(env: _Env) -> tuple[Document, uuid.UUID]:
    v1 = await pending(env, SMALL)
    async with env.sessions() as s:
        chat = await ChatRepository(s).create_upload(env.u, document_id=v1.id)
        repo = MessageRepository(s)
        await repo.insert(env.u, chat.id, role=MessageRole.USER, content="q1")
        await repo.insert(env.u, chat.id, role=MessageRole.ASSISTANT, content="a1")
        await s.commit()
        chat_id = chat.id
    assert await make_pipeline(env).run(v1.id) is IngestOutcome.READY
    return v1, chat_id


async def read_row(env: _Env, doc_id: uuid.UUID) -> Document | None:
    async with env.sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one_or_none()


async def read_chat(env: _Env, chat_id: uuid.UUID) -> tuple[Chat, int]:
    async with env.sessions() as s:
        chat = (await s.execute(select(Chat).where(Chat.id == chat_id))).scalar_one()
        count = len((await s.execute(select(Message).where(Message.chat_id == chat_id))).all())
        return chat, count


def records_with_prefix(env: _Env, doc_id: uuid.UUID) -> list[str]:
    return [i for i in env.index.namespaces.get(env.ns, {}) if i.startswith(f"{doc_id}#")]


async def test_edge_delete_during_personal_replace_removes_both_versions(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    v1, chat_id = await v1_ready_with_chat(env)
    v2 = await pending(env, thirty_paragraphs(), group=v1.version_group_id, version=2)
    service = make_service(env)
    state: dict[str, Any] = {"upserts": 0, "task": None, "blocked": None}

    async def before_upsert() -> None:
        state["upserts"] += 1
        if state["upserts"] == 2:
            state["task"] = asyncio.create_task(service.delete(env.u, DocScope.PERSONAL, v1.id))
            await asyncio.sleep(0.2)
            state["blocked"] = not state["task"].done()

    env.index.before_upsert = before_upsert
    caplog.clear()
    outcome = await make_pipeline(env).run(v2.id)
    assert state["blocked"] is True, "mark_deleting must wait for the batch lock"
    await state["task"]
    assert outcome is IngestOutcome.STOPPED
    assert await read_row(env, v1.id) is None
    assert await read_row(env, v2.id) is None
    assert records_with_prefix(env, v1.id) == []
    assert records_with_prefix(env, v2.id) == []
    assert env.stored_files() == []
    chat, count = await read_chat(env, chat_id)
    assert chat.document_id is None and count == 2
    assert "ingestion ready" not in {r.getMessage() for r in caplog.records}
    allowed = {(env.ns, f"{v1.id}#"), (env.ns, f"{v2.id}#")}
    for call in env.index.calls_of("delete"):
        assert (call.namespace, call.prefix) in allowed


async def test_delete_inside_ready_swap_does_not_deadlock_or_orphan(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    v1, chat_id = await v1_ready_with_chat(env)
    v2 = await pending(
        env, SMALL + b"More text about hybrid schedules.\n", group=v1.version_group_id, version=2
    )
    service = make_service(env)
    tasks: list[asyncio.Task[None]] = []
    original = DocumentRepository.supersede_older_versions

    async def wrapper(self: DocumentRepository, *args: Any, **kw: Any) -> Any:
        if not tasks:
            tasks.append(asyncio.create_task(service.delete(env.u, DocScope.PERSONAL, v1.id)))
            await asyncio.sleep(0.2)
        return await original(self, *args, **kw)

    monkeypatch.setattr(DocumentRepository, "supersede_older_versions", wrapper)
    outcome = await make_pipeline(env).run(v2.id)
    await tasks[0]
    assert outcome is IngestOutcome.READY
    row2 = await read_row(env, v2.id)
    assert row2 is not None and row2.status == "ready"
    assert await read_row(env, v1.id) is None
    chat, count = await read_chat(env, chat_id)
    assert chat.document_id == v2.id and count == 2
    ids = list(env.index.namespaces.get(env.ns, {}))
    assert ids and all(i.startswith(f"{v2.id}#") for i in ids)
    async with env.sessions() as s:
        rows = (await s.execute(select(Document))).scalars().all()
    assert [r.status for r in rows] == ["ready"]
