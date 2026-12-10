"""The background ingestion job's business logic (spec 2.4.2, TRD section 6).

``pending`` -> ``processing`` -> parse -> store text -> chunk -> embed and upsert in batches ->
``ready``. No SQLAlchemy session and no vector-index SDK here: the job receives a ``UnitOfWork``
(one short transaction per stage, built by the composition root in ``core/jobs.py``) and writes
vectors only through ``VectorRepository``, which derives and checks the namespace from the row.

Every state write is conditional on the row still being ``processing``, so a concurrent delete
cannot be overwritten. When any stage after the claim raises (spec 2.4.3), the document's vectors
are deleted by the ``<doc_id>#`` prefix and only then is the row set to ``failed``, in the same
transaction, with a fixed friendly message (never exception text); the original exception is
re-raised so ``_run_job`` logs its traceback with the request ID. Logs carry the document ID, stage,
counts and timings only: never the filename or any document text.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from app.core.errors import (
    EMPTY_DOCUMENT_MESSAGE,
    NO_TEXT_LAYER_MESSAGE,
    UNREADABLE_DOCUMENT_MESSAGE,
    AppError,
    NoTextLayerError,
    UnreadableDocumentError,
    UpstreamUnavailableError,
)
from app.core.scope import Scope
from app.core.usage import UsageEvent
from app.ingestion.chunker import Chunk, Chunker
from app.ingestion.parsing import parse_document
from app.ingestion.text_store import save_extracted_text
from app.models.enums import DocScope
from app.providers.embeddings import EmbeddingProvider
from app.providers.storage import FileStorage, StorageError
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.vectors import ChunkVector, VectorRepository

logger = logging.getLogger(__name__)

JOB_UPSTREAM_FAILED_MESSAGE: Final = (
    "This document failed to process. The AI service was temporarily unavailable. "
    "Retry to try again."
)
JOB_FAILED_MESSAGE: Final = (
    "This document failed to process. Something went wrong on our side. Retry to try again."
)


def failure_message(exc: BaseException) -> str:
    """The text stored in ``documents.error_message``: always one of five fixed constants."""
    if isinstance(exc, NoTextLayerError):
        return NO_TEXT_LAYER_MESSAGE
    if isinstance(exc, UnreadableDocumentError):
        if exc.message in (UNREADABLE_DOCUMENT_MESSAGE, EMPTY_DOCUMENT_MESSAGE):
            return exc.message
        return UNREADABLE_DOCUMENT_MESSAGE
    if isinstance(exc, UpstreamUnavailableError):
        return JOB_UPSTREAM_FAILED_MESSAGE
    return JOB_FAILED_MESSAGE


@dataclass(frozen=True, slots=True)
class JobRepositories:
    documents: DocumentRepository
    vectors: VectorRepository
    usage: UsageLogRepository
    chats: ChatRepository | None = None


UnitOfWork = Callable[[], AbstractAsyncContextManager[JobRepositories]]


class IngestOutcome(StrEnum):
    READY = "ready"  # finished
    SKIPPED = "skipped"  # row missing, or not pending at start (duplicate enqueue, deleting, ...)
    STOPPED = "stopped"  # status left 'processing' while the job ran (e.g. delete); no 'ready'


class BufferedUsage:
    """UsageRecorder that keeps events until the next short transaction can write them."""

    def __init__(self) -> None:
        self._events: list[UsageEvent] = []

    async def record(self, event: UsageEvent) -> None:
        self._events.append(event)

    def drain(self) -> list[UsageEvent]:
        events, self._events = self._events, []
        return events


def to_chunk_vectors(
    chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]
) -> list[ChunkVector]:
    """Pair each chunk with its own vector; a length mismatch is a bug, never silently cut."""
    return [
        ChunkVector(
            chunk_index=chunk.index,
            values=values,
            text=chunk.text,
            page=chunk.page,
            section=chunk.section,
        )
        for chunk, values in zip(chunks, vectors, strict=True)
    ]


@dataclass(slots=True)
class _JobState:
    stage: str = "read"  # read | parse | text | chunk | embed | upsert | ready
    buffer: BufferedUsage = field(default_factory=BufferedUsage)
    unsaved: list[UsageEvent] = field(default_factory=list)  # drained, not yet committed
    unrecorded_text: str | None = None  # extracted text saved but not yet on the row


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


class IngestionPipeline:
    def __init__(
        self,
        units: UnitOfWork,
        storage: FileStorage,
        embeddings: EmbeddingProvider,
        chunker: Chunker,
        *,
        batch_size: int,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._units = units
        self._storage = storage
        self._embeddings = embeddings
        self._chunker = chunker
        self._batch_size = batch_size

    async def run(self, doc_id: uuid.UUID) -> IngestOutcome:
        started = time.perf_counter()
        fields = {"doc_id": str(doc_id)}

        # 1. Claim the row: pending -> processing, committed so the status is visible at once.
        async with self._units() as r:
            owner = await r.documents.get_job_owner(doc_id)
            if owner is None:
                logger.info("ingestion skipped", extra={**fields, "reason": "not_found"})
                return IngestOutcome.SKIPPED
            scope = Scope(owner.organization_id, owner.user_id, owner.role)
            doc = await r.documents.mark_processing(scope, doc_id)
            if doc is None:
                logger.info("ingestion skipped", extra={**fields, "reason": "not_pending"})
                return IngestOutcome.SKIPPED
            raw_path, mime_type = doc.raw_path, doc.mime_type
            doc_scope = DocScope(doc.scope)

        state = _JobState()
        try:
            return await self._process(
                scope, doc_id, raw_path, mime_type, state, started, doc_scope=doc_scope
            )
        except Exception as exc:
            await self._fail(scope, doc_id, exc, state)
            raise

    async def _process(
        self,
        scope: Scope,
        doc_id: uuid.UUID,
        raw_path: str,
        mime_type: str,
        state: _JobState,
        started: float,
        *,
        doc_scope: DocScope,
    ) -> IngestOutcome:
        fields = {"doc_id": str(doc_id)}

        # 2. Parse, off the event loop.
        state.stage = "read"
        data = await self._storage.open(raw_path)
        state.stage = "parse"
        parsed = await asyncio.to_thread(parse_document, mime_type, data)

        # 3. Store the extracted text, then record it on the row.
        state.stage = "text"
        extracted = await save_extracted_text(self._storage, parsed)
        state.unrecorded_text = extracted.text_path
        async with self._units() as r:
            recorded = await r.documents.record_extracted_text(
                scope,
                doc_id,
                text_path=extracted.text_path,
                page_count=extracted.page_count,
                token_count=extracted.token_count,
            )
        state.unrecorded_text = None
        if not recorded:
            await self._discard_text(extracted.text_path)
            logger.info("ingestion stopped", extra={**fields, "stage": "text"})
            return IngestOutcome.STOPPED

        # 4. Chunk, off the event loop (zero chunks raises UnreadableDocumentError).
        state.stage = "chunk"
        chunker = self._chunker
        chunks = await asyncio.to_thread(chunker.split, parsed)

        # 5. Embed and upsert, one batch at a time.
        batches = 0
        for start in range(0, len(chunks), self._batch_size):
            batch = chunks[start : start + self._batch_size]
            state.stage = "embed"
            vectors = await self._embeddings.embed_documents(
                [c.text for c in batch], usage=state.buffer
            )
            batches += 1
            state.stage = "upsert"
            async with self._units() as r:
                events = state.buffer.drain()
                state.unsaved = events
                for event in events:
                    await r.usage.record(scope, event)
                if not await r.documents.is_processing(scope, doc_id, lock=True):
                    # The usage rows still commit: the embedding was paid for.
                    logger.info(
                        "ingestion stopped", extra={**fields, "stage": "upsert", "batches": batches}
                    )
                    return IngestOutcome.STOPPED
                await r.vectors.upsert(
                    scope,
                    doc_id,
                    to_chunk_vectors(batch, vectors),
                    chunker_version=chunker.version,
                    embedding_model=self._embeddings.model,
                )
            state.unsaved = []

        # 6. ready, only after the last upsert and only from 'processing'.
        state.stage = "ready"
        async with self._units() as r:
            ready = await r.documents.mark_ready(
                scope,
                doc_id,
                chunker_version=chunker.version,
                embedding_model=self._embeddings.model,
                embedding_dim=self._embeddings.dimension,
                chunk_count=len(chunks),
            )
            # Same transaction: v2 'ready' and the older versions 'superseded' commit together.
            superseded = await r.documents.supersede_older_versions(scope, doc_id) if ready else []
            # A personal Replace: the upload chat follows the new version in the same transaction.
            if superseded and doc_scope is DocScope.PERSONAL and r.chats is not None:
                await r.chats.repoint_upload_chats(
                    scope, from_document_ids=superseded, to_document_id=doc_id
                )
        if not ready:
            logger.info("ingestion stopped", extra={**fields, "stage": "ready"})
            return IngestOutcome.STOPPED
        await self._delete_superseded_vectors(scope, doc_id, superseded)
        logger.info(
            "ingestion ready",
            extra={
                **fields,
                "chunk_count": len(chunks),
                "batches": batches,
                "superseded": len(superseded),
                "latency_ms": _elapsed_ms(started),
            },
        )
        return IngestOutcome.READY

    async def _delete_superseded_vectors(
        self, scope: Scope, doc_id: uuid.UUID, old_ids: Sequence[uuid.UUID]
    ) -> None:
        """Delete each superseded version's vectors after the swap committed; never raises.

        A failure leaves vectors on a ``superseded`` row, which retrieval drops (FS-3.2).
        """
        for old_id in old_ids:
            fields = {"doc_id": str(doc_id), "superseded_doc_id": str(old_id)}
            try:
                async with self._units() as r:
                    removed = await r.vectors.delete_document(scope, old_id)
                logger.info(
                    "superseded vectors deleted", extra={**fields, "vectors_deleted": removed}
                )
            except Exception as exc:  # noqa: BLE001 - the new version is already ready
                logger.warning(
                    "superseded vectors cleanup failed",
                    extra={**fields, "error_type": type(exc).__name__},
                )

    async def _fail(
        self, scope: Scope, doc_id: uuid.UUID, exc: Exception, state: _JobState
    ) -> None:
        """Delete this document's vectors, then mark it ``failed``; never raises (spec 2.4.3).

        If the vector delete fails the row is left ``processing`` (invisible to retrieval, recovered
        at startup by spec 2.4.9): ``failed`` is never written while vectors may remain.
        """
        fields = {"doc_id": str(doc_id)}
        self._log_failure(fields, exc, state.stage)
        if state.unrecorded_text is not None:
            await self._discard_text(state.unrecorded_text)
        await self._record_unsaved_usage(scope, fields, state.unsaved + state.buffer.drain())
        try:
            async with self._units() as r:
                if not await r.documents.is_processing(scope, doc_id, lock=True):
                    logger.info(
                        "ingestion cleanup skipped", extra={**fields, "reason": "not_processing"}
                    )
                    return
                removed = await r.vectors.delete_document(scope, doc_id)
                await r.documents.mark_failed(scope, doc_id, error_message=failure_message(exc))
            logger.info("ingestion marked failed", extra={**fields, "vectors_deleted": removed})
        except Exception as cleanup_exc:
            logger.exception(
                "ingestion cleanup failed",
                extra={**fields, "error_type": type(cleanup_exc).__name__},
            )

    @staticmethod
    def _log_failure(fields: dict[str, str], exc: Exception, stage: str) -> None:
        """The technical cause: class, code and cause token only, never message text."""
        app_error = exc if isinstance(exc, AppError) else None
        cause = app_error.details.get("cause") if app_error else None
        logger.warning(
            "ingestion failed",
            extra={
                **fields,
                "stage": stage,
                "error_type": type(exc).__name__,
                "error_code": app_error.code if app_error else None,
                "cause": cause if isinstance(cause, str) else None,
            },
        )

    async def _record_unsaved_usage(
        self, scope: Scope, fields: dict[str, str], events: list[UsageEvent]
    ) -> None:
        """Write paid-for embedding usage a failed batch transaction lost (2.4.2 WR-02)."""
        if not events:
            return
        try:
            async with self._units() as r:
                for event in events:
                    await r.usage.record(scope, event)
        except Exception as usage_exc:  # noqa: BLE001 - usage must never block the cleanup
            logger.warning(
                "could not record usage after failure",
                extra={**fields, "events": len(events), "error_type": type(usage_exc).__name__},
            )

    async def _discard_text(self, text_path: str) -> None:
        try:
            await self._storage.delete(text_path)
        except (StorageError, OSError):
            logger.warning("could not remove extracted text", extra={"storage_key": text_path})
