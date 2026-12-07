"""Startup recovery (spec 2.4.9, FR-2.4-11, decision D7).

BackgroundTasks has no persistence, so a killed process can leave documents behind:

- ``pending`` / ``processing``: the job never finished. In ONE unit (one transaction) the row is
  set ``failed`` with a friendly message and its vectors are deleted by the ``<doc_id>#`` prefix.
  The UPDATE runs first so the row is locked: nobody sees ``failed`` while vectors remain, and a
  vector failure rolls the status back (the row stays as it was; the next start retries). Same
  guarantee as ``_fail`` in ``ingestion_job.py`` (NFR-2.4-04).
- ``deleting``: the delete is resumed through ``DocumentDeletionService`` (spec 2.4.6).

Runs once, inside the lifespan, before the app serves (safe only with one backend process). Never
raises for one bad row. The Scope of each row is rebuilt from the row (its organization and
uploader), because there is no token at startup. No SQLAlchemy and no vector SDK here. Logs carry
ids, counts and error types only: never a filename or any text.
"""

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Final

from app.core.errors import NotFoundError
from app.core.scope import Scope
from app.models.enums import DocStatus
from app.repositories.documents import InterruptedDocument
from app.services.document_delete import DeletionUnitOfWork, DocumentDeletionService

logger = logging.getLogger(__name__)

INTERRUPTED_MESSAGE: Final = "Processing was interrupted. Retry to try again."


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    marked_failed: int = 0
    deletes_resumed: int = 0
    already_gone: int = 0  # a deleting row an earlier delete in the same run already removed
    skipped: int = 0  # an in-flight row that was no longer pending/processing when locked
    errors: int = 0
    listing_failed: bool = False


def _log_item_failed(row: InterruptedDocument, action: str, exc: Exception) -> None:
    """Ids and the error type only: never the message, which could carry a filename or text."""
    logger.warning(
        "startup recovery item failed",
        extra={"doc_id": str(row.id), "action": action, "error_type": type(exc).__name__},
    )


class _Counts:
    def __init__(self) -> None:
        self.marked_failed = 0
        self.deletes_resumed = 0
        self.already_gone = 0
        self.skipped = 0
        self.errors = 0


class StartupRecoveryService:
    def __init__(self, units: DeletionUnitOfWork, deletion: DocumentDeletionService) -> None:
        self._units = units
        self._deletion = deletion

    async def run(self) -> RecoveryReport:
        started = time.perf_counter()
        try:
            async with self._units() as r:
                rows = await r.documents.list_interrupted()
        except Exception as exc:  # noqa: BLE001 - recovery must never stop startup
            logger.warning("startup recovery skipped", extra={"error_type": type(exc).__name__})
            return RecoveryReport(listing_failed=True)
        deleting = sum(1 for row in rows if row.status is DocStatus.DELETING)
        logger.info(
            "startup recovery started",
            extra={"in_flight": len(rows) - deleting, "deleting": deleting},
        )
        counts = _Counts()
        carried: set[uuid.UUID] = set()  # groups whose newest deleting row was already resumed
        for row in rows:  # newest version first (list_interrupted order)
            scope = Scope(row.organization_id, row.user_id, row.role)
            if row.status is DocStatus.DELETING:
                if row.version_group_id is not None and row.version_group_id in carried:
                    # The newer row's delete removed this one, or failed and the next start
                    # retries both together: never resume it alone (it would misattribute audit).
                    logger.info(
                        "startup delete carried by newer version", extra={"doc_id": str(row.id)}
                    )
                    counts.already_gone += 1
                    continue
                if row.version_group_id is not None:
                    carried.add(row.version_group_id)
                await self._resume_delete(scope, row, counts)
            else:
                await self._mark_failed(scope, row, counts)
        report = RecoveryReport(
            marked_failed=counts.marked_failed,
            deletes_resumed=counts.deletes_resumed,
            already_gone=counts.already_gone,
            skipped=counts.skipped,
            errors=counts.errors,
        )
        logger.info(
            "startup recovery finished",
            extra={
                "marked_failed": report.marked_failed,
                "deletes_resumed": report.deletes_resumed,
                "already_gone": report.already_gone,
                "skipped": report.skipped,
                "errors": report.errors,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )
        return report

    async def _mark_failed(self, scope: Scope, row: InterruptedDocument, counts: _Counts) -> None:
        try:
            async with self._units() as r:  # one transaction
                applied = await r.documents.mark_interrupted(
                    scope, row.id, error_message=INTERRUPTED_MESSAGE
                )
                removed = await r.vectors.delete_document(scope, row.id) if applied else 0
        except Exception as exc:  # noqa: BLE001 - rolled back: the row keeps its old status
            _log_item_failed(row, "mark_failed", exc)
            counts.errors += 1
            return
        if not applied:
            logger.info(
                "interrupted document skipped",
                extra={"doc_id": str(row.id), "reason": "not_in_flight"},
            )
            counts.skipped += 1
            return
        logger.info(
            "interrupted document marked failed",
            extra={
                "doc_id": str(row.id),
                "previous_status": row.status.value,
                "vectors_deleted": removed,
            },
        )
        counts.marked_failed += 1

    async def _resume_delete(self, scope: Scope, row: InterruptedDocument, counts: _Counts) -> None:
        try:
            await self._deletion.delete(scope, row.doc_scope, row.id)
        except NotFoundError:
            logger.info("startup delete already done", extra={"doc_id": str(row.id)})
            counts.already_gone += 1
        except Exception as exc:  # noqa: BLE001 - the row stays 'deleting'; the next start resumes
            _log_item_failed(row, "resume_delete", exc)
            counts.errors += 1
        else:
            counts.deletes_resumed += 1
