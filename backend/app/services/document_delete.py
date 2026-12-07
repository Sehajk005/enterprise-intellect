"""Delete a document (spec 2.4.6, Backend Schema section 4 "Deleting a document").

The row is first committed as ``deleting`` (it is hidden from retrieval and the duplicate check at
once), then, per row: its vectors by the ``<doc_id>#`` prefix, its stored files, and the row itself.
Every step runs in its own short transaction (``DeletionUnitOfWork``, built by the composition root
in ``core/deps.py``), so a failed step leaves the row ``deleting`` and repeating the delete resumes
it: each step tolerates work an earlier attempt already did. No SQLAlchemy session and no vector
SDK here. Logs carry ids, the step, counts and the error type only: never a filename or any text.
"""

import logging
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

from app.core.errors import ForbiddenError, NotFoundError
from app.core.logging import get_request_id
from app.core.scope import Scope
from app.models.enums import AuditAction, DocScope, UserRole
from app.providers.storage import FileStorage
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DeletionTarget, DocumentRepository
from app.repositories.vectors import VectorRepository
from app.schemas.audit import DocDeleteDetail

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DeletionRepositories:
    documents: DocumentRepository
    vectors: VectorRepository
    audit: AuditLogRepository


# One short transaction per call: commit on a clean exit, rollback on an error.
DeletionUnitOfWork = Callable[[], AbstractAsyncContextManager[DeletionRepositories]]


class DocumentDeletionService:
    def __init__(self, units: DeletionUnitOfWork, storage: FileStorage) -> None:
        self._units = units
        self._storage = storage

    async def delete(self, scope: Scope, doc_scope: DocScope, doc_id: uuid.UUID) -> None:
        if doc_scope is DocScope.KB and scope.role is not UserRole.ADMIN:
            raise ForbiddenError()
        started = time.perf_counter()
        # 1. Hide at once: committed before any external call.
        async with self._units() as r:
            targets = await r.documents.mark_deleting(scope, doc_scope=doc_scope, doc_id=doc_id)
        if not targets:
            raise NotFoundError()
        logger.info("document delete started", extra={"doc_id": str(doc_id), "rows": len(targets)})
        vectors = 0
        for target in targets:  # older superseded versions first, the requested row last
            vectors += await self._remove(scope, doc_scope, doc_id, target)
        logger.info(
            "document deleted",
            extra={
                "doc_id": str(doc_id),
                "rows": len(targets),
                "vectors_deleted": vectors,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )

    async def _remove(
        self, scope: Scope, doc_scope: DocScope, doc_id: uuid.UUID, target: DeletionTarget
    ) -> int:
        step = "vectors"
        try:
            try:
                async with self._units() as r:  # 2. vectors, by prefix
                    removed = await r.vectors.delete_document(scope, target.id)
            except NotFoundError:
                # The row is gone: a concurrent delete already ran every step for it (the row is
                # removed last), so this target is done. Same rule as a False from delete_deleting.
                return 0
            step = "files"
            for key in (target.raw_path, target.text_path):  # 3. raw and extracted text
                if key is not None:
                    await self._storage.delete(key)
            step = "row"
            # 4. the row; a False result means a concurrent call already removed it: done
            async with self._units() as r:
                removed_row = await r.documents.delete_deleting(
                    scope, doc_scope=doc_scope, doc_id=target.id
                )
                # 5. one audit row per KB delete action, in the same transaction as the row DELETE
                if removed_row and doc_scope is DocScope.KB and target.id == doc_id:
                    step = "audit"
                    await r.audit.record(
                        scope,
                        AuditAction.DOC_DELETE,
                        target_document_id=doc_id,
                        detail=DocDeleteDetail(
                            filename=target.filename, version=target.version
                        ).model_dump(mode="json"),
                        request_id=get_request_id(),
                    )
        except Exception as exc:
            logger.warning(
                "document delete incomplete",
                extra={
                    "doc_id": str(doc_id),
                    "row_doc_id": str(target.id),
                    "step": step,
                    "error_type": type(exc).__name__,
                },
            )
            raise  # the row stays 'deleting'; a repeated delete resumes
        return removed
