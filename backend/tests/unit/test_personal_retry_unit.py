"""Personal retry: the response carries the upload chat id, looked up after the reset (4.1.4)."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError
from app.core.scope import Scope
from app.models.chat import Chat
from app.models.document import Document
from app.models.enums import DocScope, UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository, VersionGroupState
from app.services.ingestion import IngestionService
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage

NOT_FAILED = "Only failed documents can be retried."


async def _ingest_job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


def _row(scope: Scope, *, status: str, kb: bool = False) -> Document:
    doc = Document(
        id=uuid.uuid4(),
        organization_id=scope.organization_id,
        scope="kb" if kb else "personal",
        owner_user_id=None if kb else scope.user_id,
        uploaded_by=scope.user_id,
        filename="Policy.txt",
        mime_type="text/plain",
        size_bytes=3,
        content_hash="a" * 64,
        version=1,
        version_group_id=uuid.uuid4(),
        status=status,
        namespace="ns",
        raw_path="raw",
        text_path=None,
        error_message="old error" if status == "failed" else None,
    )
    doc.created_at = datetime.now(UTC)
    return doc


class _Docs:
    def __init__(self, row: Document | None, log: list[str]) -> None:
        self.row = row
        self.log = log
        self.reset_returns_none = False

    async def lock_duplicate_range(self, scope: Scope, **kw: Any) -> None:
        self.log.append("lock_duplicate_range")

    async def get_for_update(self, scope: Scope, **kw: Any) -> Document | None:
        self.log.append("get_for_update")
        return self.row

    async def version_group_state(self, scope: Scope, **kw: Any) -> VersionGroupState:
        self.log.append("version_group_state")
        return VersionGroupState(1, None)

    async def reset_for_retry(self, scope: Scope, **kw: Any) -> Document | None:
        self.log.append("reset_for_retry")
        if self.reset_returns_none or self.row is None:
            return None
        self.row.status = "pending"
        self.row.error_message = None
        return self.row


class _Chats:
    def __init__(self, chat: Chat | None, log: list[str], jobs: RecordingJobRunner) -> None:
        self.chat = chat
        self.log = log
        self.jobs = jobs
        self.calls: list[tuple[Scope, uuid.UUID]] = []
        self.jobs_at_call: list[int] = []

    async def find_upload_chat_for_group(
        self, scope: Scope, *, version_group_id: uuid.UUID
    ) -> Chat | None:
        self.log.append("find_upload_chat_for_group")
        self.calls.append((scope, version_group_id))
        self.jobs_at_call.append(len(self.jobs.calls))
        return self.chat


def _build(
    tmp_path: Path, row: Document | None, chat: Chat | None
) -> tuple[IngestionService, _Docs, _Chats, RecordingJobRunner, RecordingAuditLog, list[str]]:
    log: list[str] = []
    jobs = RecordingJobRunner()
    docs = _Docs(row, log)
    chats = _Chats(chat, log, jobs)
    audit = RecordingAuditLog()
    service = IngestionService(
        cast(DocumentRepository, docs),
        TempDirFileStorage(tmp_path / "store"),
        jobs,
        get_settings(),
        ingest_job=_ingest_job,
        audit=cast(AuditLogRepository, audit),
        chats=cast(ChatRepository, chats),
    )
    return service, docs, chats, jobs, audit, log


async def test_FR_4_1_06_retry_response_carries_upload_chat_id_for_personal_only(
    tmp_path: Path,
) -> None:
    user = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
    row = _row(user, status="failed")
    chat = Chat(id=uuid.uuid4())
    service, _, chats, jobs, audit, _ = _build(tmp_path, row, chat)
    out = await service.retry(user, DocScope.PERSONAL, row.id)
    assert out.chat_id == chat.id
    assert out.status == "pending"
    assert out.scope == "personal"
    assert chats.calls == [(user, row.version_group_id)]
    assert len(jobs.calls) == 1
    assert audit.calls == []

    admin = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.ADMIN)
    kb_row = _row(admin, status="failed", kb=True)
    service, _, chats, jobs, audit, _ = _build(tmp_path / "kb", kb_row, chat)
    out = await service.retry(admin, DocScope.KB, kb_row.id)
    assert out.chat_id is None
    assert chats.calls == []
    assert len(jobs.calls) == 1
    assert len(audit.calls) == 1
    assert audit.calls[0].action.value == "doc.retry"


async def test_FR_4_1_06_personal_retry_chat_lookup_only_after_successful_reset(
    tmp_path: Path,
) -> None:
    user = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
    chat = Chat(id=uuid.uuid4())

    # success: order and lookup before enqueue
    row = _row(user, status="failed")
    service, _, chats, jobs, audit, log = _build(tmp_path / "a", row, chat)
    await service.retry(user, DocScope.PERSONAL, row.id)
    assert log == [
        "lock_duplicate_range",
        "get_for_update",
        "version_group_state",
        "reset_for_retry",
        "find_upload_chat_for_group",
    ]
    assert chats.jobs_at_call == [0]
    assert len(jobs.calls) == 1
    assert audit.calls == []

    # unknown document
    service, _, chats, jobs, audit, _ = _build(tmp_path / "b", None, chat)
    with pytest.raises(NotFoundError):
        await service.retry(user, DocScope.PERSONAL, uuid.uuid4())
    assert chats.calls == [] and jobs.calls == [] and audit.calls == []

    # ready document
    ready = _row(user, status="ready")
    service, _, chats, jobs, audit, _ = _build(tmp_path / "c", ready, chat)
    with pytest.raises(ConflictError) as info:
        await service.retry(user, DocScope.PERSONAL, ready.id)
    assert info.value.message == NOT_FAILED
    assert chats.calls == [] and jobs.calls == [] and audit.calls == []

    # lost race at reset
    lost = _row(user, status="failed")
    service, docs, chats, jobs, audit, _ = _build(tmp_path / "d", lost, chat)
    docs.reset_returns_none = True
    with pytest.raises(ConflictError) as info2:
        await service.retry(user, DocScope.PERSONAL, lost.id)
    assert info2.value.message == NOT_FAILED
    assert chats.calls == [] and jobs.calls == [] and audit.calls == []

    # no chat: still succeeds
    nochat = _row(user, status="failed")
    service, _, chats, jobs, audit, _ = _build(tmp_path / "e", nochat, None)
    out = await service.retry(user, DocScope.PERSONAL, nochat.id)
    assert out.chat_id is None
    assert len(jobs.calls) == 1
    assert audit.calls == []
