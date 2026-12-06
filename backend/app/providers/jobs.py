"""JobRunner interface and its FastAPI BackgroundTasks implementation.

A job is an async function ``job(ctx: JobContext, *ids: uuid.UUID)``. It is enqueued with IDs
only and opens its own DB session through ``ctx.session()``; it never shares the request's
session. A job that raises is logged with the enqueuing request's ID and not re-raised, so the
app keeps serving.

Routes that enqueue must return data (or a response without its own ``background=``): a
``Response`` built with its own ``background`` makes FastAPI drop the dependency's tasks.
"""

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import get_request_id, request_id_var
from app.providers.embeddings import EmbeddingProvider
from app.providers.storage import FileStorage
from app.providers.vectors import VectorIndex

logger = logging.getLogger(__name__)

JobFunc = Callable[..., Awaitable[None]]


@dataclass(frozen=True, slots=True)
class JobResources:
    """What a job needs besides its own DB session: built once per request by the composition root."""

    settings: Settings
    storage: FileStorage
    vector_index: VectorIndex
    embeddings: EmbeddingProvider


@dataclass(frozen=True, slots=True)
class JobContext:
    request_id: str
    sessionmaker: async_sessionmaker[AsyncSession]
    resources: JobResources | None = None

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """A new session per call: commit on clean exit, rollback and re-raise on error."""
        async with self.sessionmaker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise


class JobRunner(Protocol):
    def enqueue(self, job: JobFunc, *ids: uuid.UUID) -> None: ...


class BackgroundTasksJobRunner:
    def __init__(
        self,
        background_tasks: BackgroundTasks,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        resources: JobResources | None = None,
    ) -> None:
        self._background_tasks = background_tasks
        self._sessionmaker = sessionmaker
        self._resources = resources

    def enqueue(self, job: JobFunc, *ids: uuid.UUID) -> None:
        for value in ids:
            if not isinstance(value, uuid.UUID):
                raise TypeError(f"jobs take IDs only (uuid.UUID), got {type(value).__name__}")
        rid = get_request_id() or uuid.uuid4().hex
        self._background_tasks.add_task(
            _run_job, job, tuple(ids), JobContext(rid, self._sessionmaker, self._resources)
        )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


async def _run_job(job: JobFunc, ids: tuple[uuid.UUID, ...], ctx: JobContext) -> None:
    token = request_id_var.set(ctx.request_id)
    name = getattr(job, "__qualname__", None) or type(job).__name__
    fields = {"job": name, "job_ids": [str(i) for i in ids]}
    started = time.perf_counter()
    try:
        logger.info("job started", extra=fields)
        try:
            await job(ctx, *ids)
        except Exception:
            logger.exception("job failed", extra={**fields, "latency_ms": _elapsed_ms(started)})
        else:
            logger.info("job finished", extra={**fields, "latency_ms": _elapsed_ms(started)})
    finally:
        request_id_var.reset(token)
