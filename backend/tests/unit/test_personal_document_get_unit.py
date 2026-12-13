"""IngestionService.get_personal_document (spec 4.4.2), without a database."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.core.config import get_settings
from app.core.errors import NO_TEXT_LAYER_MESSAGE, NotFoundError
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.services.ingestion import IngestionService
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage

CHAT_ID = uuid.uuid4()


async def _ingest_job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


def _doc(status: str = "pending", error: str | None = None) -> Document:
    doc = Document(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        scope="personal",
        owner_user_id=uuid.uuid4(),
        uploaded_by=uuid.uuid4(),
        filename="Policy.pdf",
        mime_type="application/pdf",
        size_bytes=10,
        content_hash="h",
        version=1,
        version_group_id=uuid.uuid4(),
        status=status,
        error_message=error,
        namespace="ns",
        raw_path="p",
    )
    doc.created_at = datetime.now(UTC)
    return doc


class _Docs:
    def __init__(self, doc: Document | None) -> None:
        self.doc = doc
        self.calls: list[tuple[Scope, uuid.UUID]] = []

    async def get_personal(self, scope: Scope, doc_id: uuid.UUID) -> Document | None:
        self.calls.append((scope, doc_id))
        return self.doc


class _Chats:
    def __init__(self) -> None:
        self.calls: list[tuple[Scope, uuid.UUID]] = []

    async def find_upload_chat_for_group(self, scope: Scope, *, version_group_id: uuid.UUID) -> Any:
        self.calls.append((scope, version_group_id))
        return SimpleNamespace(id=CHAT_ID)


def _service(tmp_path: Path, docs: _Docs, chats: _Chats) -> IngestionService:
    return IngestionService(
        cast(DocumentRepository, docs),
        TempDirFileStorage(tmp_path / "store"),
        RecordingJobRunner(),
        get_settings(),
        ingest_job=_ingest_job,
        audit=cast(AuditLogRepository, RecordingAuditLog()),
        chats=cast(ChatRepository, chats),
    )


def _scope() -> Scope:
    return Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)


async def test_get_personal_document_returns_out_with_chat_id(tmp_path: Path) -> None:
    doc = _doc()
    out = await _service(tmp_path, _Docs(doc), _Chats()).get_personal_document(_scope(), doc.id)
    assert out.id == doc.id
    assert out.filename == "Policy.pdf"
    assert out.scope == "personal"
    assert out.status == "pending"
    assert out.error_message is None
    assert out.chat_id == CHAT_ID


async def test_get_personal_document_failed_carries_reason(tmp_path: Path) -> None:
    doc = _doc("failed", NO_TEXT_LAYER_MESSAGE)
    out = await _service(tmp_path, _Docs(doc), _Chats()).get_personal_document(_scope(), doc.id)
    assert out.status == "failed"
    assert out.error_message == NO_TEXT_LAYER_MESSAGE


async def test_get_personal_document_missing_is_not_found(tmp_path: Path) -> None:
    chats = _Chats()
    with pytest.raises(NotFoundError):
        await _service(tmp_path, _Docs(None), chats).get_personal_document(_scope(), uuid.uuid4())
    assert chats.calls == []


@pytest.mark.parametrize("status", ["deleting", "superseded"])
async def test_get_personal_document_deleting_or_superseded_is_not_found(
    tmp_path: Path, status: str
) -> None:
    doc = _doc(status)
    with pytest.raises(NotFoundError):
        await _service(tmp_path, _Docs(doc), _Chats()).get_personal_document(_scope(), doc.id)


async def test_get_personal_document_uses_caller_scope(tmp_path: Path) -> None:
    doc = _doc()
    docs, chats, scope = _Docs(doc), _Chats(), _scope()
    await _service(tmp_path, docs, chats).get_personal_document(scope, doc.id)
    assert docs.calls == [(scope, doc.id)]
    assert chats.calls == [(scope, doc.version_group_id)]
