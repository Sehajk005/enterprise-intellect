"""Background ingestion job pieces without a database (spec 2.4.2, tests U3 to U8)."""

import uuid
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import BackgroundTasks, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import providers
from app.core.config import get_settings
from app.core.deps import provide_job_runner
from app.core.jobs import ingest_document
from app.core.usage import UsageEvent
from app.ingestion.chunker import Chunk
from app.main import create_app
from app.models.enums import UsageKind
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.jobs import BackgroundTasksJobRunner, JobContext, JobResources
from app.repositories.vectors import ChunkVector
from app.services.ingestion_job import BufferedUsage, to_chunk_vectors
from tests.fakes import InMemoryVectorIndex, TempDirFileStorage


def _sm() -> async_sessionmaker[AsyncSession]:
    return cast("async_sessionmaker[AsyncSession]", object())


def _resources() -> JobResources:
    settings = get_settings()
    return JobResources(
        settings=settings,
        storage=TempDirFileStorage(),
        vector_index=InMemoryVectorIndex.from_settings(settings),
        embeddings=FakeEmbeddingProvider.from_settings(settings),
    )


def test_to_chunk_vectors_copies_index_text_page_section() -> None:
    chunks = [Chunk(0, "alpha", 3, "2. Leave"), Chunk(1, "beta", None, None)]
    vectors = [[0.1, 0.2], [0.3, 0.4]]
    out = to_chunk_vectors(chunks, vectors)
    assert out == [
        ChunkVector(0, [0.1, 0.2], "alpha", page=3, section="2. Leave"),
        ChunkVector(1, [0.3, 0.4], "beta", page=None, section=None),
    ]
    with pytest.raises(ValueError):
        to_chunk_vectors(chunks, vectors[:1])
    with pytest.raises(ValueError):
        to_chunk_vectors(chunks[:1], vectors)


async def test_buffered_usage_records_then_drains() -> None:
    buf = BufferedUsage()
    first = UsageEvent(UsageKind.EMBED_DOC, "m", 3, 0, 0)
    second = UsageEvent(UsageKind.EMBED_DOC, "m", 5, 0, 0)
    await buf.record(first)
    await buf.record(second)
    assert buf.drain() == [first, second]
    assert buf.drain() == []


async def test_job_context_resources_default_none_and_runner_passes_them() -> None:
    assert JobContext("r", _sm()).resources is None
    res = _resources()
    seen: list[JobContext] = []

    async def capture(ctx: JobContext, doc_id: uuid.UUID) -> None:
        seen.append(ctx)

    bt = BackgroundTasks()
    BackgroundTasksJobRunner(bt, _sm(), resources=res).enqueue(capture, uuid.uuid4())
    await bt()
    assert len(seen) == 1 and seen[0].resources is res

    bt2 = BackgroundTasks()
    runner = providers.get_job_runner(
        get_settings(), background_tasks=bt2, sessionmaker=_sm(), resources=res
    )
    runner.enqueue(capture, uuid.uuid4())
    await bt2()
    assert len(seen) == 2 and seen[1].resources is res


def test_create_app_sets_fake_embedding_provider_on_state() -> None:
    app = create_app()
    provider = app.state.embedding_provider
    assert isinstance(provider, FakeEmbeddingProvider)
    assert provider.dimension == get_settings().embedding_dim


async def test_ingest_document_without_resources_raises_before_touching_db() -> None:
    calls: list[str] = []

    def exploding() -> Any:
        calls.append("called")
        raise AssertionError("sessionmaker must not be called")

    ctx = JobContext("r", cast("async_sessionmaker[AsyncSession]", exploding))
    with pytest.raises(RuntimeError, match="job resources not configured"):
        await ingest_document(ctx, uuid.uuid4())
    assert calls == []


async def test_provide_job_runner_builds_resources_from_storage_dependency() -> None:
    app = create_app()
    settings = get_settings()
    storage = TempDirFileStorage()
    request = cast(Request, SimpleNamespace(app=app))
    bt = BackgroundTasks()
    runner = provide_job_runner(request, bt, settings, storage)
    seen: list[JobContext] = []

    async def capture(ctx: JobContext, doc_id: uuid.UUID) -> None:
        seen.append(ctx)

    runner.enqueue(capture, uuid.uuid4())
    await bt()
    res = seen[0].resources
    assert res is not None
    assert res.storage is storage
    assert res.vector_index is app.state.vector_index
    assert res.embeddings is app.state.embedding_provider
    assert res.settings is settings
