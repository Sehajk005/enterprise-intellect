"""Personal upload creates its chat (spec 4.1.1), without a database."""

import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.core.config import Settings, get_settings
from app.core.errors import DuplicateIdenticalError
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import DocScope, UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository, DuplicateMatches
from app.services.ingestion import IngestionService, UploadRequest
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage

CHAT_ID = uuid.uuid4()


async def _ingest_job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


class _StubDocs:
    def __init__(self, log: list[str], identical: Document | None = None) -> None:
        self.log = log
        self.identical = identical
        self.calls: list[dict[str, Any]] = []

    async def lock_duplicate_range(self, scope: Scope, **kw: Any) -> None:
        return None

    async def find_duplicates(self, scope: Scope, **kw: Any) -> DuplicateMatches:
        return DuplicateMatches(self.identical, {})

    async def create_pending(self, scope: Scope, **kw: Any) -> Document:
        self.log.append("create_pending")
        self.calls.append({"scope": scope, **kw})
        doc = Document(
            id=uuid.uuid4(),
            organization_id=scope.organization_id,
            scope=kw["doc_scope"].value,
            owner_user_id=None if kw["doc_scope"] is DocScope.KB else scope.user_id,
            uploaded_by=scope.user_id,
            filename=kw["filename"],
            mime_type=kw["mime_type"],
            size_bytes=kw["size_bytes"],
            content_hash=kw["content_hash"],
            category=kw["category"],
            effective_date=kw["effective_date"],
            version=1,
            status="pending",
            namespace="ns",
            raw_path=kw["raw_path"],
        )
        doc.created_at = datetime.now(UTC)
        return doc


class _StubChats:
    def __init__(self, log: list[str], fail: Exception | None = None) -> None:
        self.log = log
        self.fail = fail
        self.calls: list[tuple[Scope, dict[str, Any]]] = []

    async def create_upload(self, scope: Scope, **kw: Any) -> Any:
        self.log.append("create_upload")
        self.calls.append((scope, kw))
        if self.fail is not None:
            raise self.fail
        return SimpleNamespace(id=CHAT_ID)


class _Env:
    def __init__(
        self,
        tmp_path: Path,
        *,
        chat_fail: Exception | None = None,
        identical: Document | None = None,
    ) -> None:
        self.log: list[str] = []
        self.docs = _StubDocs(self.log, identical)
        self.chats = _StubChats(self.log, chat_fail)
        self.root = tmp_path / "store"
        self.jobs = RecordingJobRunner()
        self.audit = RecordingAuditLog()
        settings: Settings = get_settings()
        self.service = IngestionService(
            cast(DocumentRepository, self.docs),
            TempDirFileStorage(self.root),
            self.jobs,
            settings,
            ingest_job=_ingest_job,
            audit=cast(AuditLogRepository, self.audit),
            chats=cast(ChatRepository, self.chats),
        )
        orig = self.jobs.enqueue
        log = self.log

        def enqueue(job: Any, *ids: uuid.UUID) -> None:
            log.append("enqueue")
            orig(job, *ids)

        self.jobs.enqueue = enqueue  # type: ignore[method-assign]

    def stored(self) -> list[Path]:
        return list(self.root.glob("*")) if self.root.exists() else []


def _user() -> Scope:
    return Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)


def _upload(**kw: Any) -> UploadRequest:
    return UploadRequest(data=b"Remote work is allowed.\n", filename="Brief.txt", **kw)


async def test_fr_4_1_02_personal_upload_creates_upload_chat_and_returns_chat_id(
    tmp_path: Path,
) -> None:
    env = _Env(tmp_path)
    scope = _user()
    out = await env.service.start_upload(scope, DocScope.PERSONAL, _upload())
    assert len(env.chats.calls) == 1
    call_scope, kw = env.chats.calls[0]
    assert call_scope == scope
    assert kw == {"document_id": out.id}
    assert out.chat_id == CHAT_ID
    assert out.scope == "personal"
    assert env.docs.calls[0]["doc_scope"] is DocScope.PERSONAL


async def test_chat_created_after_row_and_before_job_enqueue(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    out = await env.service.start_upload(_user(), DocScope.PERSONAL, _upload())
    assert env.log == ["create_pending", "create_upload", "enqueue"]
    assert env.jobs.calls == [(_ingest_job, (out.id,))]


async def test_chat_creation_failure_removes_raw_file_and_enqueues_nothing(
    tmp_path: Path,
) -> None:
    env = _Env(tmp_path, chat_fail=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await env.service.start_upload(_user(), DocScope.PERSONAL, _upload())
    assert env.stored() == []
    assert env.jobs.calls == []


async def test_kb_upload_never_creates_a_chat(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    admin = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.ADMIN)
    out = await env.service.start_upload(admin, DocScope.KB, _upload(category="HR"))
    assert env.chats.calls == []
    assert out.chat_id is None


async def test_personal_upload_drops_category_and_effective_date(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    out = await env.service.start_upload(
        _user(), DocScope.PERSONAL, _upload(category="HR", effective_date=date(2026, 1, 1))
    )
    assert env.docs.calls[0]["category"] is None
    assert env.docs.calls[0]["effective_date"] is None
    assert out.category is None
    assert out.effective_date is None


async def test_nfr_4_1_03_personal_upload_writes_no_audit_row(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    await env.service.start_upload(_user(), DocScope.PERSONAL, _upload())
    assert env.audit.calls == []


async def test_duplicate_409_creates_no_chat(tmp_path: Path) -> None:
    existing = Document(
        id=uuid.uuid4(),
        scope="personal",
        filename="Other.txt",
        version=1,
        status="ready",
    )
    existing.created_at = datetime.now(UTC)
    env = _Env(tmp_path, identical=existing)
    with pytest.raises(DuplicateIdenticalError):
        await env.service.start_upload(_user(), DocScope.PERSONAL, _upload())
    assert env.chats.calls == []
    assert env.stored() == []
    assert env.jobs.calls == []
