"""Retry of a failed document: service order, guards and logging with a stub repository (2.4.7)."""

import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.config import get_settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import DocScope, UserRole
from app.providers.storage import StorageError
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository, VersionGroupState
from app.services.ingestion import IN_FLIGHT_MESSAGE, IngestionService
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage

NOT_FAILED = "Only failed documents can be retried."


async def _ingest_job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


def _row(
    scope: Scope,
    *,
    status: str,
    text_path: str | None = None,
    filename: str = "Policy.pdf",
    group: uuid.UUID | None = None,
    version: int = 1,
) -> Document:
    doc = Document(
        id=uuid.uuid4(),
        organization_id=scope.organization_id,
        scope="kb",
        owner_user_id=None,
        uploaded_by=scope.user_id,
        filename=filename,
        mime_type="text/plain",
        size_bytes=3,
        content_hash="a" * 64,
        version=version,
        version_group_id=group or uuid.uuid4(),
        status=status,
        namespace="ns",
        raw_path="raw",
        text_path=text_path,
        error_message="old error" if status == "failed" else None,
    )
    doc.created_at = datetime.now(UTC)
    return doc


class _Docs:
    def __init__(self, row: Document | None, in_flight: Document | None = None) -> None:
        self.log: list[str] = []
        self.kwargs: list[dict[str, Any]] = []
        self.scopes: list[Scope] = []
        self.row = row
        self.in_flight = in_flight
        self.reset_returns_none = False

    def _note(self, name: str, scope: Scope, kw: dict[str, Any]) -> None:
        self.log.append(name)
        self.kwargs.append(kw)
        self.scopes.append(scope)

    async def lock_duplicate_range(self, scope: Scope, **kw: Any) -> None:
        self._note("lock_duplicate_range", scope, kw)

    async def get_for_update(self, scope: Scope, **kw: Any) -> Document | None:
        self._note("get_for_update", scope, kw)
        return self.row

    async def version_group_state(self, scope: Scope, **kw: Any) -> VersionGroupState:
        self._note("version_group_state", scope, kw)
        return VersionGroupState(1, self.in_flight)

    async def reset_for_retry(self, scope: Scope, **kw: Any) -> Document | None:
        self._note("reset_for_retry", scope, kw)
        if self.reset_returns_none or self.row is None:
            return None
        self.row.status = "pending"
        self.row.error_message = None
        self.row.text_path = None
        return self.row


class _Storage(TempDirFileStorage):
    def __init__(self, root: Path, *, fail_delete: bool = False) -> None:
        super().__init__(root)
        self.deleted: list[str] = []
        self.opened: list[str] = []
        self.fail_delete = fail_delete

    async def delete(self, key: str) -> None:
        self.deleted.append(key)
        if self.fail_delete:
            raise StorageError("simulated")
        await super().delete(key)

    async def open(self, key: str) -> Any:
        self.opened.append(key)
        return await super().open(key)


def _service(
    tmp_path: Path, docs: _Docs, *, fail_delete: bool = False
) -> tuple[IngestionService, RecordingJobRunner, _Storage]:
    jobs = RecordingJobRunner()
    storage = _Storage(tmp_path / "store", fail_delete=fail_delete)
    service = IngestionService(
        cast(DocumentRepository, docs),
        storage,
        jobs,
        get_settings(),
        ingest_job=_ingest_job,
        audit=cast(AuditLogRepository, RecordingAuditLog()),
    )
    return service, jobs, storage


def _admin() -> Scope:
    return Scope(uuid.uuid4(), uuid.uuid4(), UserRole.ADMIN)


async def test_FR_2_4_09_retry_resets_failed_row_and_enqueues_once(tmp_path: Path) -> None:
    scope = _admin()
    row = _row(scope, status="failed")
    docs = _Docs(row)
    service, jobs, storage = _service(tmp_path, docs)
    out = await service.retry(scope, DocScope.KB, row.id)
    assert docs.log == [
        "lock_duplicate_range",
        "get_for_update",
        "version_group_state",
        "reset_for_retry",
    ]
    assert jobs.calls == [(_ingest_job, (row.id,))]
    assert out.status == "pending"
    assert out.error_message is None
    assert out.id == row.id
    assert storage.opened == []


@pytest.mark.parametrize("status", ["pending", "processing", "ready", "superseded", "deleting"])
async def test_AC_2_4_07_retry_on_non_failed_status_is_409(tmp_path: Path, status: str) -> None:
    scope = _admin()
    row = _row(scope, status=status, text_path="t")
    docs = _Docs(row)
    service, jobs, storage = _service(tmp_path, docs)
    with pytest.raises(ConflictError) as info:
        await service.retry(scope, DocScope.KB, row.id)
    assert info.value.status_code == 409
    assert info.value.code == "conflict"
    assert info.value.message == NOT_FAILED
    assert "reset_for_retry" not in docs.log
    assert jobs.calls == []
    assert storage.deleted == []


async def test_FR_2_4_09_retry_unknown_document_is_404(tmp_path: Path) -> None:
    docs = _Docs(None)
    service, jobs, _ = _service(tmp_path, docs)
    with pytest.raises(NotFoundError):
        await service.retry(_admin(), DocScope.KB, uuid.uuid4())
    assert "reset_for_retry" not in docs.log
    assert jobs.calls == []


async def test_FR_2_4_09_kb_retry_needs_admin_scope(tmp_path: Path) -> None:
    scope = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
    docs = _Docs(_row(scope, status="failed"))
    service, jobs, _ = _service(tmp_path, docs)
    with pytest.raises(ForbiddenError):
        await service.retry(scope, DocScope.KB, uuid.uuid4())
    assert docs.log == []
    assert jobs.calls == []


async def test_retry_refused_while_group_has_in_flight_version(tmp_path: Path) -> None:
    scope = _admin()
    row = _row(scope, status="failed")
    newer = _row(scope, status="pending", group=row.version_group_id, version=2)
    docs = _Docs(row, in_flight=newer)
    service, jobs, _ = _service(tmp_path, docs)
    with pytest.raises(ConflictError) as info:
        await service.retry(scope, DocScope.KB, row.id)
    assert info.value.status_code == 409
    assert info.value.code == "conflict"
    assert info.value.message == IN_FLIGHT_MESSAGE
    assert "reset_for_retry" not in docs.log
    assert jobs.calls == []


async def test_retry_removes_old_text_file_best_effort(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    scope = _admin()
    row = _row(scope, status="failed", text_path="abc")
    docs = _Docs(row)
    service, jobs, storage = _service(tmp_path, docs)
    out = await service.retry(scope, DocScope.KB, row.id)
    assert storage.deleted == ["abc"]
    assert out.status == "pending"
    assert len(jobs.calls) == 1

    caplog.set_level(logging.WARNING)
    caplog.clear()
    row2 = _row(scope, status="failed", text_path="xyz", filename="Secret_Name_Marker.txt")
    docs2 = _Docs(row2)
    service2, jobs2, storage2 = _service(tmp_path / "b", docs2, fail_delete=True)
    out2 = await service2.retry(scope, DocScope.KB, row2.id)
    assert out2.status == "pending"
    assert len(jobs2.calls) == 1
    assert storage2.deleted == ["xyz"]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].__dict__["storage_key"] == "xyz"
    assert "Secret_Name_Marker" not in repr(vars(warnings[0]))


async def test_retry_lost_race_at_reset_is_409(tmp_path: Path) -> None:
    scope = _admin()
    row = _row(scope, status="failed", text_path="t")
    docs = _Docs(row)
    docs.reset_returns_none = True
    service, jobs, storage = _service(tmp_path, docs)
    with pytest.raises(ConflictError) as info:
        await service.retry(scope, DocScope.KB, row.id)
    assert info.value.message == NOT_FAILED
    assert jobs.calls == []
    assert storage.deleted == []


async def test_retry_logs_ids_only(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    scope = _admin()
    row = _row(scope, status="failed", filename="Secret_Name_Marker.txt")
    service, _, _ = _service(tmp_path, _Docs(row))
    caplog.set_level(logging.INFO)
    caplog.clear()
    await service.retry(scope, DocScope.KB, row.id)
    accepted = [r for r in caplog.records if r.getMessage() == "retry accepted"]
    assert len(accepted) == 1
    assert accepted[0].__dict__["doc_id"] == str(row.id)
    for r in caplog.records:
        assert "Secret_Name_Marker" not in logging.Formatter().format(r) + repr(vars(r))


async def test_retry_is_generic_over_doc_scope(tmp_path: Path) -> None:
    scope = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
    row = _row(scope, status="failed")
    docs = _Docs(row)
    service, jobs, _ = _service(tmp_path, docs)
    await service.retry(scope, DocScope.PERSONAL, row.id)
    assert len(docs.log) == 4
    assert all(kw["doc_scope"] is DocScope.PERSONAL for kw in docs.kwargs)
    assert all(s == scope for s in docs.scopes)
    assert len(jobs.calls) == 1
