"""Ingestion service: the synchronous part of an upload (spec 2.4.1, TRD section 6).

Validate, hash, duplicate check, store the raw file, insert a ``pending`` row, enqueue one job.
Parsing and embedding run in the job. Never logs file bytes or the filename.
"""

import asyncio
import hashlib
import logging
import re
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, get_args

from pydantic import BaseModel

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    DuplicateIdenticalError,
    DuplicateNameError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from app.core.logging import get_request_id
from app.core.scope import Scope
from app.ingestion.file_validation import validate_upload
from app.models.document import Document
from app.models.enums import AuditAction, DocScope, DocStatus, UserRole
from app.providers.jobs import JobFunc, JobRunner
from app.providers.storage import FileStorage
from app.repositories.audit_log import AuditLogRepository
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository, VersionGroupState
from app.schemas.audit import DocReplaceDetail, DocRetryDetail, DocUploadDetail
from app.schemas.documents import (
    DocumentDetailOut,
    DocumentOut,
    DuplicateAction,
    DuplicateConflict,
    KbCategory,
    OnConflict,
)
from app.services.summary import cached_results

logger = logging.getLogger(__name__)

KB_CATEGORIES: Final[frozenset[str]] = frozenset(get_args(KbCategory))
FILENAME_MAX: Final = 255
SUGGESTION_MAX_N: Final = 1001  # tries "(2)" .. "(1001)"
SUGGESTION_BATCH: Final = 50
EXT_MAX: Final = 16
_TRAILING_COUNTER = re.compile(r" \(\d+\)$")
NAME_CONFLICT_ACTIONS: Final[tuple[DuplicateAction, ...]] = ("replace", "keep_both", "cancel")
KEEP_BOTH_ONLY_ACTIONS: Final[tuple[DuplicateAction, ...]] = ("keep_both", "cancel")
IN_FLIGHT_MESSAGE: Final = "A new version of this file is still processing."
RETRY_NOT_FAILED_MESSAGE: Final = "Only failed documents can be retried."


@dataclass(frozen=True, slots=True)
class UploadRequest:
    data: bytes
    filename: str  # client-supplied display name, normalised by the service
    category: str | None = None
    effective_date: date | None = None
    on_conflict: OnConflict | None = None
    new_filename: str | None = None  # used only with on_conflict="keep_both"


@dataclass(frozen=True, slots=True)
class DuplicateResolution:
    filename: str  # name to store: the upload's own, or new_filename for keep_both
    replaces: Document | None  # set only for an allowed Replace
    version: int = 1  # next version of the group for a Replace, else 1


def _invalid(field: str, message: str) -> UnprocessableError:
    return UnprocessableError(
        "Some fields are missing or invalid.",
        code="validation_error",
        details={"fields": [{"field": field, "message": message}]},
    )


def _display_name(raw: str, field: str = "file") -> str:
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    # Drop control (Cc) and format (Cf: bidi overrides, zero-width) characters, then compose.
    name = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf"))
    name = unicodedata.normalize("NFC", name).strip()
    if not name:
        raise _invalid(field, "Filename is required.")
    if len(name) > FILENAME_MAX:
        raise _invalid(field, f"Filename must be at most {FILENAME_MAX} characters.")
    return name


def suggestion_candidates(name: str, start: int, count: int) -> list[str]:
    """``<base> (n)<ext>`` for n = start .. start + count - 1, each at most FILENAME_MAX long."""
    dot = name.rfind(".")
    if dot > 0 and len(name) - dot <= EXT_MAX:
        stem, ext = name[:dot], name[dot:]
    else:
        stem, ext = name, ""
    base = _TRAILING_COUNTER.sub("", stem)
    out: list[str] = []
    for n in range(start, start + count):
        suffix = f" ({n}){ext}"
        out.append(base[: FILENAME_MAX - len(suffix)].rstrip() + suffix)
    return out


def _to_out(doc: Document, *, chat_id: uuid.UUID | None = None) -> DocumentOut:
    return DocumentOut(
        id=doc.id,
        filename=doc.filename,
        scope=DocScope(doc.scope).value,
        status=DocStatus(doc.status).value,
        error_message=doc.error_message,
        category=doc.category,
        effective_date=doc.effective_date,
        version=doc.version,
        page_count=doc.page_count,
        uploaded_by_email=None,
        chat_id=chat_id,
        created_at=doc.created_at,
    )


def _conflict(
    error: type[DuplicateNameError | DuplicateIdenticalError],
    existing: Document,
    allowed: Sequence[DuplicateAction],
    suggested: str | None,
    on_conflict: OnConflict | None,
    *,
    message: str | None = None,
) -> DuplicateNameError | DuplicateIdenticalError:
    """A duplicate 409 with TRD section 9 details. Logs ids only, never a filename or hash."""
    kind = "duplicate_identical" if error is DuplicateIdenticalError else "duplicate_name"
    logger.info(
        "duplicate upload refused",
        extra={"kind": kind, "existing_doc_id": str(existing.id), "on_conflict": on_conflict},
    )
    details = DuplicateConflict(
        kind=kind,
        existing=_to_out(existing),
        allowed_actions=list(allowed),
        suggested_filename=suggested,
    ).model_dump(mode="json")
    return error(message, details=details)


VISIBLE_STATUSES: Final = frozenset({"pending", "processing", "ready", "failed"})


class IngestionService:
    def __init__(
        self,
        documents: DocumentRepository,
        storage: FileStorage,
        jobs: JobRunner,
        settings: Settings,
        *,
        ingest_job: JobFunc,
        audit: AuditLogRepository,
        chats: ChatRepository | None = None,
    ) -> None:
        self._chats = chats
        self._documents = documents
        self._storage = storage
        self._jobs = jobs
        self._settings = settings
        self._ingest_job = ingest_job
        self._audit = audit

    async def get_personal_document(self, scope: Scope, doc_id: uuid.UUID) -> DocumentDetailOut:
        """The caller's own personal document with its valid cached summary and key points
        (specs 4.4.2, 4.4.3, TRD 9). Missing, another user's or organization's, KB, deleting
        and superseded all look the same: NotFoundError."""
        doc = await self._documents.get_personal(scope, doc_id)
        if doc is None or doc.status not in VISIBLE_STATUSES:
            raise NotFoundError()
        chat_id = await self._upload_chat_id(scope, doc.version_group_id)
        summary, key_points = cached_results(doc, max_tokens=self._settings.summary_max_tokens)
        return DocumentDetailOut(
            **_to_out(doc, chat_id=chat_id).model_dump(), summary=summary, key_points=key_points
        )

    async def _upload_chat_id(self, scope: Scope, version_group_id: uuid.UUID) -> uuid.UUID | None:
        """Id of the caller's upload chat for a personal version group, if any."""
        if self._chats is None:
            return None
        chat = await self._chats.find_upload_chat_for_group(
            scope, version_group_id=version_group_id
        )
        return None if chat is None else chat.id

    async def start_upload(
        self, scope: Scope, doc_scope: DocScope, upload: UploadRequest
    ) -> DocumentOut:
        if doc_scope is DocScope.KB and scope.role is not UserRole.ADMIN:
            raise ForbiddenError()
        # CPU-bound: keep it off the event loop so other requests are not stalled.
        detected = await asyncio.to_thread(
            validate_upload, upload.data, max_upload_mb=self._settings.max_upload_mb
        )
        filename = _display_name(upload.filename)
        if doc_scope is DocScope.KB and upload.category not in KB_CATEGORIES:
            raise _invalid("category", "Choose a category.")
        new_name: str | None = None
        if upload.on_conflict == "keep_both":
            new_name = _display_name(upload.new_filename or "", field="new_filename")
        content_hash = await asyncio.to_thread(lambda: hashlib.sha256(upload.data).hexdigest())
        resolution = await self._check_duplicates(
            scope,
            doc_scope,
            filename,
            content_hash,
            on_conflict=upload.on_conflict,
            new_filename=new_name,
        )
        is_kb = doc_scope is DocScope.KB
        raw_path = await self._storage.save(upload.data)
        chat_id: uuid.UUID | None = None
        try:
            doc = await self._documents.create_pending(
                scope,
                doc_scope=doc_scope,
                filename=resolution.filename,
                mime_type=detected.mime_type,
                size_bytes=detected.size_bytes,
                content_hash=content_hash,
                raw_path=raw_path,
                category=upload.category if is_kb else None,
                effective_date=upload.effective_date if is_kb else None,
                version_group_id=(
                    None if resolution.replaces is None else resolution.replaces.version_group_id
                ),
                version=resolution.version,
            )
            if is_kb:
                await self._audit_upload(scope, doc, resolution)
            elif self._chats is not None:
                existing = None
                if resolution.replaces is not None:
                    existing = await self._chats.find_upload_chat_for_group(
                        scope, version_group_id=resolution.replaces.version_group_id
                    )
                if existing is not None:
                    chat_id = existing.id
                else:
                    chat_id = (await self._chats.create_upload(scope, document_id=doc.id)).id
        except BaseException:
            try:
                await self._storage.delete(raw_path)
            except Exception:  # noqa: BLE001 - best effort: never hide the original failure
                logger.warning("raw file cleanup failed", extra={"storage_key": raw_path})
            raise
        self._jobs.enqueue(self._ingest_job, doc.id)
        logger.info(
            "upload accepted",
            extra={
                "doc_id": str(doc.id),
                "doc_scope": doc_scope.value,
                "mime_type": detected.mime_type,
                "size_bytes": detected.size_bytes,
                "chat_id": None if chat_id is None else str(chat_id),
            },
        )
        return _to_out(doc, chat_id=chat_id)

    async def retry(self, scope: Scope, doc_scope: DocScope, doc_id: uuid.UUID) -> DocumentOut:
        """Re-run ingestion of a ``failed`` document from its stored raw file (spec 2.4.7)."""
        if doc_scope is DocScope.KB and scope.role is not UserRole.ADMIN:
            raise ForbiddenError()
        # Same lock as uploads: one in-flight version per group.
        await self._documents.lock_duplicate_range(scope, doc_scope=doc_scope)
        doc = await self._documents.get_for_update(scope, doc_scope=doc_scope, doc_id=doc_id)
        if doc is None:
            raise NotFoundError()
        if doc.status != DocStatus.FAILED.value:
            raise ConflictError(RETRY_NOT_FAILED_MESSAGE)
        group = await self._group_state(scope, doc_scope, doc)
        if group.in_flight is not None:
            raise ConflictError(IN_FLIGHT_MESSAGE)
        old_text = doc.text_path
        reset = await self._documents.reset_for_retry(scope, doc_scope=doc_scope, doc_id=doc_id)
        if reset is None:  # defensive: cannot happen under the row lock
            raise ConflictError(RETRY_NOT_FAILED_MESSAGE)
        if doc_scope is DocScope.KB:
            await self._record_audit(
                scope,
                AuditAction.DOC_RETRY,
                reset.id,
                DocRetryDetail(filename=reset.filename, version=reset.version),
            )
        # The job always re-parses from raw_path; the old extracted text is never re-used.
        if old_text is not None:
            try:
                await self._storage.delete(old_text)
            except Exception:  # noqa: BLE001 - best effort, as in start_upload
                logger.warning("old extracted text cleanup failed", extra={"storage_key": old_text})
        chat_id = (
            await self._upload_chat_id(scope, reset.version_group_id)
            if doc_scope is DocScope.PERSONAL
            else None
        )
        self._jobs.enqueue(self._ingest_job, reset.id)
        logger.info("retry accepted", extra={"doc_id": str(doc_id), "doc_scope": doc_scope.value})
        return _to_out(reset, chat_id=chat_id)

    async def _audit_upload(
        self, scope: Scope, doc: Document, resolution: DuplicateResolution
    ) -> None:
        """One row for the admin action: ``doc.replace`` for a Replace, else ``doc.upload``."""
        replaced = resolution.replaces
        if replaced is None:
            await self._record_audit(
                scope, AuditAction.DOC_UPLOAD, doc.id, DocUploadDetail(filename=doc.filename)
            )
            return
        await self._record_audit(
            scope,
            AuditAction.DOC_REPLACE,
            doc.id,
            DocReplaceDetail(
                filename=doc.filename,
                old_version=replaced.version,
                new_version=doc.version,
                old_document_id=replaced.id,
            ),
        )

    async def _record_audit(
        self, scope: Scope, action: AuditAction, target_id: uuid.UUID, detail: BaseModel
    ) -> None:
        await self._audit.record(
            scope,
            action,
            target_document_id=target_id,
            detail=detail.model_dump(mode="json"),
            request_id=get_request_id(),
        )

    async def _suggest(self, scope: Scope, doc_scope: DocScope, name: str) -> str | None:
        for start in range(2, SUGGESTION_MAX_N + 1, SUGGESTION_BATCH):
            count = min(SUGGESTION_BATCH, SUGGESTION_MAX_N + 1 - start)
            batch = suggestion_candidates(name, start, count)
            taken = await self._documents.taken_filenames(scope, doc_scope=doc_scope, names=batch)
            for candidate in batch:
                if candidate not in taken:
                    return candidate
        return None

    async def _group_state(
        self, scope: Scope, doc_scope: DocScope, original: Document
    ) -> VersionGroupState:
        return await self._documents.version_group_state(
            scope, doc_scope=doc_scope, version_group_id=original.version_group_id
        )

    async def _check_duplicates(
        self,
        scope: Scope,
        doc_scope: DocScope,
        filename: str,
        content_hash: str,
        *,
        on_conflict: OnConflict | None = None,
        new_filename: str | None = None,
    ) -> DuplicateResolution:
        """Decision table of TRD section 6; filename and new_filename are already normalised."""
        await self._documents.lock_duplicate_range(scope, doc_scope=doc_scope)
        names = [filename]
        if on_conflict == "keep_both" and new_filename is not None:
            names.append(new_filename)
        m = await self._documents.find_duplicates(
            scope, doc_scope=doc_scope, content_hash=content_hash, filenames=names
        )
        if m.identical is not None:
            raise _conflict(DuplicateIdenticalError, m.identical, ["cancel"], None, on_conflict)
        original = m.by_name.get(filename)
        if on_conflict is None:
            if original is None:
                return DuplicateResolution(filename, None)
            group = await self._group_state(scope, doc_scope, original)
            allowed = KEEP_BOTH_ONLY_ACTIONS if group.in_flight else NAME_CONFLICT_ACTIONS
            suggested = await self._suggest(scope, doc_scope, filename)
            raise _conflict(DuplicateNameError, original, allowed, suggested, None)
        if original is None:
            raise ConflictError("No file with this name exists any more. Upload it again.")
        if on_conflict == "replace":
            group = await self._group_state(scope, doc_scope, original)
            if group.in_flight is not None:
                suggested = await self._suggest(scope, doc_scope, filename)
                raise _conflict(
                    DuplicateNameError,
                    group.in_flight,
                    KEEP_BOTH_ONLY_ACTIONS,
                    suggested,
                    on_conflict,
                    message=IN_FLIGHT_MESSAGE,
                )
            return DuplicateResolution(filename, original, group.max_version + 1)
        # keep_both: the new name is checked again.
        target = new_filename if new_filename is not None else filename
        holder = m.by_name.get(target)
        if holder is not None:
            suggested = await self._suggest(scope, doc_scope, target)
            # A re-sent Replace would target the original-named document, not the holder.
            raise _conflict(
                DuplicateNameError, holder, KEEP_BOTH_ONLY_ACTIONS, suggested, on_conflict
            )
        return DuplicateResolution(target, None)
