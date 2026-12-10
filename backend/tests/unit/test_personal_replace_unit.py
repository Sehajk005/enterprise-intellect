"""Personal Replace reuses the group's upload chat (spec 4.1.2), without a database."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.core.config import Settings, get_settings
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import DocScope, UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository, DuplicateMatches, VersionGroupState
from app.services.ingestion import IngestionService, UploadRequest
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage

EXISTING = SimpleNamespace(id=uuid.uuid4())
NEW_CHAT_ID = uuid.uuid4()
NAME = "Notes.txt"


async def _ingest_job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


def _original(doc_scope: str = "personal") -> Document:
    doc = Document(
        id=uuid.uuid4(),
        scope=doc_scope,
        filename=NAME,
        version=1,
        status="ready",
        version_group_id=uuid.uuid4(),
    )
    doc.created_at = datetime.now(UTC)
    return doc


class _StubDocs:
    def __init__(self, log: list[str], original: Document | None) -> None:
        self.log = log
        self.original = original
        self.calls: list[dict[str, Any]] = []

    async def lock_duplicate_range(self, scope: Scope, **kw: Any) -> None:
        return None

    async def find_duplicates(self, scope: Scope, **kw: Any) -> DuplicateMatches:
        by_name = {} if self.original is None else {NAME: self.original}
        return DuplicateMatches(None, by_name)

    async def version_group_state(self, scope: Scope, **kw: Any) -> VersionGroupState:
        return VersionGroupState(1, None)

    async def taken_filenames(self, scope: Scope, **kw: Any) -> set[str]:
        return set()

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
            version=kw["version"],
            status="pending",
            namespace="ns",
            raw_path=kw["raw_path"],
            version_group_id=kw["version_group_id"],
        )
        doc.created_at = datetime.now(UTC)
        return doc


class _StubChats:
    def __init__(
        self, log: list[str], found: Any = None, find_fail: Exception | None = None
    ) -> None:
        self.log = log
        self.found = found
        self.find_fail = find_fail
        self.find_calls: list[tuple[Scope, dict[str, Any]]] = []
        self.create_calls: list[tuple[Scope, dict[str, Any]]] = []

    async def find_upload_chat_for_group(self, scope: Scope, **kw: Any) -> Any:
        self.log.append("find")
        self.find_calls.append((scope, kw))
        if self.find_fail is not None:
            raise self.find_fail
        return self.found

    async def create_upload(self, scope: Scope, **kw: Any) -> Any:
        self.log.append("create_upload")
        self.create_calls.append((scope, kw))
        return SimpleNamespace(id=NEW_CHAT_ID)


class _Env:
    def __init__(
        self,
        tmp_path: Path,
        *,
        original: Document | None,
        found: Any = None,
        find_fail: Exception | None = None,
    ) -> None:
        self.log: list[str] = []
        self.docs = _StubDocs(self.log, original)
        self.chats = _StubChats(self.log, found, find_fail)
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


def _replace(**kw: Any) -> UploadRequest:
    return UploadRequest(data=b"new", filename=NAME, on_conflict="replace", **kw)


async def test_fr_4_1_04_personal_replace_reuses_group_chat(tmp_path: Path) -> None:
    original = _original()
    env = _Env(tmp_path, original=original, found=EXISTING)
    out = await env.service.start_upload(_user(), DocScope.PERSONAL, _replace(category="HR"))
    assert len(env.chats.find_calls) == 1
    assert env.chats.find_calls[0][1] == {"version_group_id": original.version_group_id}
    assert env.chats.create_calls == []
    assert out.chat_id == EXISTING.id
    pending = env.docs.calls[0]
    assert pending["version_group_id"] == original.version_group_id
    assert pending["version"] == 2
    assert pending["category"] is None
    assert env.log == ["create_pending", "find", "enqueue"]
    assert len(env.jobs.calls) == 1


async def test_personal_replace_without_group_chat_creates_one(tmp_path: Path) -> None:
    env = _Env(tmp_path, original=_original(), found=None)
    out = await env.service.start_upload(_user(), DocScope.PERSONAL, _replace())
    assert len(env.chats.create_calls) == 1
    assert env.chats.create_calls[0][1] == {"document_id": out.id}
    assert out.chat_id == NEW_CHAT_ID


async def test_non_replace_personal_upload_never_looks_up_group_chat(tmp_path: Path) -> None:
    env = _Env(tmp_path, original=None)
    out = await env.service.start_upload(
        _user(), DocScope.PERSONAL, UploadRequest(data=b"new", filename=NAME)
    )
    assert env.chats.find_calls == []
    assert len(env.chats.create_calls) == 1
    assert out.chat_id == NEW_CHAT_ID


async def test_group_chat_lookup_failure_removes_raw_file_and_enqueues_nothing(
    tmp_path: Path,
) -> None:
    env = _Env(tmp_path, original=_original(), find_fail=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await env.service.start_upload(_user(), DocScope.PERSONAL, _replace())
    assert env.stored() == []
    assert env.jobs.calls == []


async def test_nfr_4_1_03_personal_replace_writes_no_audit_row(tmp_path: Path) -> None:
    env = _Env(tmp_path, original=_original(), found=EXISTING)
    await env.service.start_upload(_user(), DocScope.PERSONAL, _replace())
    assert env.audit.calls == []


async def test_kb_replace_never_touches_chats(tmp_path: Path) -> None:
    env = _Env(tmp_path, original=_original("kb"), found=EXISTING)
    admin = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.ADMIN)
    out = await env.service.start_upload(admin, DocScope.KB, _replace(category="HR"))
    assert env.chats.find_calls == []
    assert env.chats.create_calls == []
    assert out.chat_id is None
