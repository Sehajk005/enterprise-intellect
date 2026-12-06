"""Replace with versioning: service order and arguments with a stub repository (spec 2.4.5)."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.config import Settings, get_settings
from app.core.errors import DuplicateNameError
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import DocScope, UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository, DuplicateMatches, VersionGroupState
from app.services.ingestion import IN_FLIGHT_MESSAGE, IngestionService, UploadRequest
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage

DATA = b"Replacement policy text for the unit test.\n"


async def _ingest_job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


def _row(scope: Scope, *, version: int, group: uuid.UUID, status: str) -> Document:
    doc = Document(
        organization_id=scope.organization_id,
        scope="kb",
        owner_user_id=None,
        uploaded_by=scope.user_id,
        filename="Policy.pdf",
        mime_type="text/plain",
        size_bytes=3,
        content_hash="a" * 64,
        version=version,
        version_group_id=group,
        status=status,
        namespace="ns",
        raw_path="raw",
    )
    doc.created_at = datetime.now(UTC)
    return doc


class _Docs:
    def __init__(self, log: list[str], original: Document, state: VersionGroupState) -> None:
        self.log = log
        self.original = original
        self.state = state
        self.created: list[dict[str, Any]] = []

    async def lock_duplicate_range(self, scope: Scope, **kw: Any) -> None:
        self.log.append("lock")

    async def find_duplicates(self, scope: Scope, **kw: Any) -> DuplicateMatches:
        self.log.append("find")
        return DuplicateMatches(None, {self.original.filename: self.original})

    async def version_group_state(self, scope: Scope, **kw: Any) -> VersionGroupState:
        self.log.append("group_state")
        assert kw["version_group_id"] == self.original.version_group_id
        return self.state

    async def taken_filenames(self, scope: Scope, **kw: Any) -> set[str]:
        return set()

    async def create_pending(self, scope: Scope, **kw: Any) -> Document:
        self.log.append("create_pending")
        self.created.append(kw)
        doc = _row(scope, version=kw["version"], group=kw["version_group_id"], status="pending")
        doc.filename = kw["filename"]
        return doc


class _Env:
    def __init__(self, tmp_path: Path, state_in_flight: str | None) -> None:
        self.log: list[str] = []
        self.scope = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.ADMIN)
        self.group = uuid.uuid4()
        self.original = _row(self.scope, version=3, group=self.group, status="ready")
        self.in_flight = (
            None
            if state_in_flight is None
            else _row(self.scope, version=4, group=self.group, status=state_in_flight)
        )
        self.docs = _Docs(self.log, self.original, VersionGroupState(4, self.in_flight))
        self.root = tmp_path / "store"
        self.storage = TempDirFileStorage(self.root)
        self.jobs = RecordingJobRunner()
        settings: Settings = get_settings()
        self.service = IngestionService(
            cast(DocumentRepository, self.docs),
            self.storage,
            self.jobs,
            settings,
            ingest_job=_ingest_job,
            audit=cast(AuditLogRepository, RecordingAuditLog()),
        )
        log = self.log
        orig_save = self.storage.save

        async def save(data: bytes) -> str:
            log.append("save")
            return await orig_save(data)

        self.storage.save = save  # type: ignore[method-assign]
        orig_enqueue = self.jobs.enqueue

        def enqueue(job: Any, *ids: uuid.UUID) -> None:
            log.append("enqueue")
            orig_enqueue(job, *ids)

        self.jobs.enqueue = enqueue  # type: ignore[method-assign]

    def stored(self) -> list[Path]:
        return list(self.root.glob("*")) if self.root.exists() else []


def _upload() -> UploadRequest:
    return UploadRequest(DATA, "Policy.pdf", category="HR", on_conflict="replace")


async def test_FR_2_4_07_start_upload_replace_passes_group_and_next_version(tmp_path: Path) -> None:
    env = _Env(tmp_path, None)
    out = await env.service.start_upload(env.scope, DocScope.KB, _upload())
    assert env.log == ["lock", "find", "group_state", "save", "create_pending", "enqueue"]
    (kw,) = env.docs.created
    assert kw["filename"] == "Policy.pdf"
    assert kw["version_group_id"] == env.group
    assert kw["version"] == 5
    assert out.version == 5
    assert len(env.jobs.calls) == 1


async def test_edge_replace_in_flight_refused_before_any_write(tmp_path: Path) -> None:
    env = _Env(tmp_path, "processing")
    assert env.in_flight is not None
    with pytest.raises(DuplicateNameError) as info:
        await env.service.start_upload(env.scope, DocScope.KB, _upload())
    err = info.value
    assert err.message == IN_FLIGHT_MESSAGE
    assert err.details["allowed_actions"] == ["keep_both", "cancel"]
    assert err.details["existing"]["id"] == str(env.in_flight.id)
    assert env.docs.created == []
    assert env.stored() == []
    assert env.jobs.calls == []
    assert "save" not in env.log and "create_pending" not in env.log
