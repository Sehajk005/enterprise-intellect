"""Startup composition root for recovery (spec 2.4.9): counterpart of ``core/jobs.py`` and
``core/deps.py`` for code that runs with no request. Builds the units of work and the services from
``app.state`` and runs the recovery once, before the app serves. It never blocks startup."""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import request_id_var
from app.providers.vectors import VectorIndex
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import VectorRepository
from app.services.document_delete import (
    DeletionRepositories,
    DeletionUnitOfWork,
    DocumentDeletionService,
)
from app.services.startup_recovery import RecoveryReport, StartupRecoveryService

logger = logging.getLogger(__name__)


def startup_units(
    sessionmaker: async_sessionmaker[AsyncSession], index: VectorIndex, *, dimension: int
) -> DeletionUnitOfWork:
    """Same body as ``deps.provide_deletion_units``, without a Request."""

    @asynccontextmanager
    async def units() -> AsyncIterator[DeletionRepositories]:
        async with sessionmaker() as session:
            try:
                yield DeletionRepositories(
                    DocumentRepository(session),
                    VectorRepository(session, index, dimension=dimension),
                    AuditLogRepository(session),
                )
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    return units


async def run_startup_recovery(app: FastAPI) -> RecoveryReport | None:
    token = request_id_var.set(f"startup-{uuid.uuid4().hex[:12]}")
    try:
        state = app.state
        units = startup_units(
            state.db_sessionmaker, state.vector_index, dimension=state.settings.embedding_dim
        )
        deletion = DocumentDeletionService(units, state.file_storage)
        return await StartupRecoveryService(units, deletion).run()
    except Exception:
        logger.exception("startup recovery failed")  # never blocks startup
        return None
    finally:
        request_id_var.reset(token)
