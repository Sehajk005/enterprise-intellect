"""Job entry points: the composition root for background jobs (counterpart of core/deps.py).

``ingest_document`` wires one DB session per stage, the repositories and the chunker from the
job's resources, then hands over to ``IngestionPipeline`` (spec 2.4.2).
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from app.ingestion.chunker_factory import get_chunker
from app.providers.jobs import JobContext
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.vectors import VectorRepository
from app.services.ingestion_job import IngestionPipeline, JobRepositories


async def ingest_document(ctx: JobContext, doc_id: uuid.UUID) -> None:
    if ctx.resources is None:
        raise RuntimeError("job resources not configured")
    res = ctx.resources

    @asynccontextmanager
    async def units() -> AsyncIterator[JobRepositories]:
        async with ctx.session() as session:
            yield JobRepositories(
                documents=DocumentRepository(session),
                vectors=VectorRepository(
                    session, res.vector_index, dimension=res.settings.embedding_dim
                ),
                usage=UsageLogRepository(session),
                chats=ChatRepository(session),
            )

    pipeline = IngestionPipeline(
        units,
        res.storage,
        res.embeddings,
        get_chunker(res.settings),
        batch_size=res.settings.embedding_batch_size,
    )
    await pipeline.run(doc_id)
