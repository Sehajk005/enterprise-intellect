"""Audit log writes for KB document admin actions, without a database (spec 2.4.8, plan U1-U16)."""

import ast
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.errors import ConflictError, DuplicateIdenticalError
from app.core.logging import request_id_var
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import AuditAction, DocScope, UserRole
from app.providers.storage import StorageError
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import (
    DeletionTarget,
    DocumentRepository,
    DuplicateMatches,
    VersionGroupState,
)
from app.schemas.audit import (
    DocDeleteDetail,
    DocReplaceDetail,
    DocRetryDetail,
    DocUploadDetail,
)
from app.services.document_delete import DeletionRepositories, DocumentDeletionService
from app.services.ingestion import IngestionService, UploadRequest
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage

APP = Path(__file__).resolve().parents[2] / "app"
DATA = b"Remote work is allowed on Tuesdays.\n"
NOT_FAILED = "Only failed documents can be retried."
RID = "req-audit-test-1"


async def _ingest_job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


def _admin() -> Scope:
    return Scope(uuid.uuid4(), uuid.uuid4(), UserRole.ADMIN)


def _user() -> Scope:
    return Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)


@pytest.fixture(autouse=True)
def _request_id() -> Any:
    token = request_id_var.set(RID)
    yield
    request_id_var.reset(token)


def _row(
    scope: Scope,
    *,
    status: str = "ready",
    filename: str = "Policy.pdf",
    version: int = 1,
    group: uuid.UUID | None = None,
    text_path: str | None = None,
    doc_scope: str = "kb",
) -> Document:
    doc = Document(
        id=uuid.uuid4(),
        organization_id=scope.organization_id,
        scope=doc_scope,
        owner_user_id=None if doc_scope == "kb" else scope.user_id,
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


class _Audit(RecordingAuditLog):
    def __init__(self, log: list[str], *, fail: BaseException | None = None) -> None:
        super().__init__(fail=fail)
        self._log = log

    async def record(self, *args: Any, **kw: Any) -> None:
        self._log.append("audit")
        await super().record(*args, **kw)


class _Docs:
    def __init__(
        self,
        log: list[str],
        *,
        identical: Document | None = None,
        by_name: dict[str, Document] | None = None,
        state: VersionGroupState | None = None,
        row: Document | None = None,
    ) -> None:
        self.log = log
        self.identical = identical
        self.by_name = by_name or {}
        self.state = state or VersionGroupState(1, None)
        self.row = row

    async def lock_duplicate_range(self, scope: Scope, **kw: Any) -> None:
        return None

    async def find_duplicates(self, scope: Scope, **kw: Any) -> DuplicateMatches:
        return DuplicateMatches(self.identical, self.by_name)

    async def version_group_state(self, scope: Scope, **kw: Any) -> VersionGroupState:
        return self.state

    async def taken_filenames(self, scope: Scope, **kw: Any) -> set[str]:
        return set()

    async def create_pending(self, scope: Scope, **kw: Any) -> Document:
        self.log.append("create_pending")
        doc = _row(
            scope,
            status="pending",
            filename=kw["filename"],
            version=kw["version"],
            group=kw["version_group_id"],
            doc_scope=kw["doc_scope"].value,
        )
        return doc

    async def get_for_update(self, scope: Scope, **kw: Any) -> Document | None:
        return self.row

    async def reset_for_retry(self, scope: Scope, **kw: Any) -> Document | None:
        self.log.append("reset_for_retry")
        assert self.row is not None
        self.row.status = "pending"
        self.row.text_path = None
        return self.row


class _Storage(TempDirFileStorage):
    def __init__(self, root: Path, log: list[str]) -> None:
        super().__init__(root)
        self._log = log
        self.deleted: list[str] = []

    async def delete(self, key: str) -> None:
        self._log.append("storage_delete")
        self.deleted.append(key)
        await super().delete(key)


class _Env:
    def __init__(
        self,
        tmp_path: Path,
        docs_kw: dict[str, Any] | None = None,
        *,
        fail: Exception | None = None,
    ) -> None:
        self.log: list[str] = []
        self.docs = _Docs(self.log, **(docs_kw or {}))
        self.audit = _Audit(self.log, fail=fail)
        self.root = tmp_path / "store"
        self.storage = _Storage(self.root, self.log)
        self.jobs = RecordingJobRunner()
        self.service = IngestionService(
            cast(DocumentRepository, self.docs),
            self.storage,
            self.jobs,
            get_settings(),
            ingest_job=_ingest_job,
            audit=cast(AuditLogRepository, self.audit),
        )
        orig = self.jobs.enqueue
        log = self.log

        def enqueue(job: Any, *ids: uuid.UUID) -> None:
            log.append("enqueue")
            orig(job, *ids)

        self.jobs.enqueue = enqueue  # type: ignore[method-assign]

    def stored(self) -> list[Path]:
        return list(self.root.glob("*")) if self.root.exists() else []


def _upload(filename: str = "Policy.txt", **kw: Any) -> UploadRequest:
    kw.setdefault("category", "HR")
    return UploadRequest(data=DATA, filename=filename, **kw)


# -- U1 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_kb_upload_writes_one_doc_upload(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    scope = _admin()
    out = await env.service.start_upload(scope, DocScope.KB, _upload("Policy.txt"))
    (call,) = env.audit.calls
    assert call.action is AuditAction.DOC_UPLOAD
    assert call.scope == scope
    assert call.target_document_id == out.id
    assert call.detail == {"filename": "Policy.txt"}
    assert call.request_id == RID
    assert env.log == ["create_pending", "audit", "enqueue"]


# -- U2 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_keep_both_writes_doc_upload_with_new_name(tmp_path: Path) -> None:
    scope = _admin()
    existing = _row(scope, filename="Policy.pdf")
    env = _Env(tmp_path, {"by_name": {"Policy.pdf": existing}})
    await env.service.start_upload(
        scope,
        DocScope.KB,
        _upload("Policy.pdf", on_conflict="keep_both", new_filename="Policy (2).pdf"),
    )
    (call,) = env.audit.calls
    assert call.action is AuditAction.DOC_UPLOAD
    assert call.detail == {"filename": "Policy (2).pdf"}


# -- U3 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_replace_writes_doc_replace_not_upload(tmp_path: Path) -> None:
    scope = _admin()
    group = uuid.uuid4()
    original = _row(scope, version=3, group=group)
    env = _Env(
        tmp_path,
        {"by_name": {"Policy.pdf": original}, "state": VersionGroupState(4, None)},
    )
    out = await env.service.start_upload(
        scope, DocScope.KB, _upload("Policy.pdf", on_conflict="replace")
    )
    (call,) = env.audit.calls
    assert call.action is AuditAction.DOC_REPLACE
    assert call.target_document_id == out.id
    assert call.detail == {
        "filename": "Policy.pdf",
        "old_version": 3,
        "new_version": 5,
        "old_document_id": str(original.id),
    }


# -- U4 ---------------------------------------------------------------------------------------------
async def test_personal_upload_writes_no_audit(tmp_path: Path) -> None:
    env = _Env(tmp_path)
    await env.service.start_upload(_user(), DocScope.PERSONAL, _upload("Mine.txt", category=None))
    assert env.audit.calls == []
    assert len(env.jobs.calls) == 1


# -- U5 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_duplicate_identical_writes_no_audit(tmp_path: Path) -> None:
    scope = _admin()
    env = _Env(tmp_path, {"identical": _row(scope)})
    with pytest.raises(DuplicateIdenticalError) as info:
        await env.service.start_upload(scope, DocScope.KB, _upload("Policy.txt"))
    assert info.value.status_code == 409
    assert info.value.code == "duplicate_identical"
    assert env.audit.calls == []
    assert env.jobs.calls == []


# -- U6 ---------------------------------------------------------------------------------------------
async def test_audit_failure_on_upload_cleans_raw_file_and_enqueues_nothing(
    tmp_path: Path,
) -> None:
    env = _Env(tmp_path, fail=RuntimeError("db down"))
    with pytest.raises(RuntimeError, match="db down"):
        await env.service.start_upload(_admin(), DocScope.KB, _upload("Policy.txt"))
    assert env.stored() == []
    assert env.jobs.calls == []


# -- U7 ---------------------------------------------------------------------------------------------
async def test_AC_2_4_08_kb_retry_writes_one_doc_retry(tmp_path: Path) -> None:
    scope = _admin()
    row = _row(scope, status="failed", version=2, text_path="t")
    env = _Env(tmp_path, {"row": row})
    await env.service.retry(scope, DocScope.KB, row.id)
    (call,) = env.audit.calls
    assert call.action is AuditAction.DOC_RETRY
    assert call.scope == scope
    assert call.target_document_id == row.id
    assert call.detail == {"filename": "Policy.pdf", "version": 2}
    assert call.request_id == RID
    assert env.log == ["reset_for_retry", "audit", "storage_delete", "enqueue"]


# -- U8 ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("status", ["ready", "pending"])
async def test_AC_2_4_08_retry_non_failed_writes_no_audit(tmp_path: Path, status: str) -> None:
    scope = _admin()
    row = _row(scope, status=status)
    env = _Env(tmp_path, {"row": row})
    with pytest.raises(ConflictError) as info:
        await env.service.retry(scope, DocScope.KB, row.id)
    assert info.value.status_code == 409
    assert info.value.message == NOT_FAILED
    assert env.audit.calls == []


# -- U9 ---------------------------------------------------------------------------------------------
async def test_personal_retry_writes_no_audit(tmp_path: Path) -> None:
    scope = _user()
    row = _row(scope, status="failed", doc_scope="personal")
    env = _Env(tmp_path, {"row": row})
    await env.service.retry(scope, DocScope.PERSONAL, row.id)
    assert env.audit.calls == []
    assert len(env.jobs.calls) == 1


# -- delete stubs -----------------------------------------------------------------------------------
OLD = DeletionTarget(uuid.uuid4(), 1, "a" * 32, "b" * 32, "Old.txt")
TARGET = DeletionTarget(uuid.uuid4(), 2, "c" * 32, None, "Secret_Name_Marker.txt")


class _DelDocs:
    def __init__(self, stub: "_Stub") -> None:
        self._stub = stub

    async def mark_deleting(self, scope: Scope, **kw: Any) -> list[DeletionTarget]:
        self._stub.events.append("mark")
        return list(self._stub.targets)

    async def delete_deleting(self, scope: Scope, *, doc_id: uuid.UUID, **kw: Any) -> bool:
        self._stub.events.append(f"row:{doc_id}")
        return self._stub.row_result


class _DelVecs:
    async def delete_document(self, scope: Scope, doc_id: uuid.UUID) -> int:
        return 1


class _DelAudit(RecordingAuditLog):
    def __init__(self, stub: "_Stub") -> None:
        super().__init__(fail=stub.audit_exc)
        self._stub = stub

    async def record(self, *args: Any, **kw: Any) -> None:
        await super().record(*args, **kw)
        self._stub.events.append(f"audit:{kw['target_document_id']}")
        self._stub.audit.calls.append(self.calls[-1])


class _DelStorage:
    def __init__(self, stub: "_Stub") -> None:
        self._stub = stub

    async def delete(self, key: str) -> None:
        if self._stub.storage_exc is not None:
            raise self._stub.storage_exc


class _Stub:
    def __init__(
        self,
        targets: list[DeletionTarget],
        *,
        row_result: bool = True,
        storage_exc: BaseException | None = None,
        audit_exc: BaseException | None = None,
    ) -> None:
        self.targets = targets
        self.row_result = row_result
        self.storage_exc = storage_exc
        self.audit_exc = audit_exc
        self.events: list[str] = []
        self.audit = RecordingAuditLog()

    @asynccontextmanager
    async def units(self) -> AsyncIterator[DeletionRepositories]:
        self.events.append("open")
        repos = DeletionRepositories(
            documents=cast(Any, _DelDocs(self)),
            vectors=cast(Any, _DelVecs()),
            audit=cast(Any, _DelAudit(self)),
        )
        try:
            yield repos
        except BaseException:
            self.events.append("rollback")
            raise
        self.events.append("commit")

    def service(self) -> DocumentDeletionService:
        return DocumentDeletionService(self.units, cast(Any, _DelStorage(self)))


# -- U10 --------------------------------------------------------------------------------------------
async def test_AC_2_4_08_kb_delete_writes_one_doc_delete_in_row_unit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = _Stub([OLD, TARGET])
    caplog.set_level(logging.DEBUG)
    scope = _admin()
    await stub.service().delete(scope, DocScope.KB, TARGET.id)
    last_unit = stub.events[len(stub.events) - 1 - stub.events[::-1].index("open") :]
    assert last_unit == ["open", f"row:{TARGET.id}", f"audit:{TARGET.id}", "commit"]
    assert not any(e == f"audit:{OLD.id}" for e in stub.events)
    (call,) = stub.audit.calls
    assert call.action is AuditAction.DOC_DELETE
    assert call.scope == scope
    assert call.target_document_id == TARGET.id
    assert call.detail == {"filename": TARGET.filename, "version": 2}
    assert call.request_id == RID
    for r in caplog.records:
        assert TARGET.filename not in logging.Formatter().format(r) + repr(vars(r))


# -- U11 --------------------------------------------------------------------------------------------
async def test_delete_row_already_gone_writes_no_audit() -> None:
    stub = _Stub([OLD, TARGET], row_result=False)
    await stub.service().delete(_admin(), DocScope.KB, TARGET.id)
    assert stub.audit.calls == []


# -- U12 --------------------------------------------------------------------------------------------
async def test_failed_delete_step_writes_no_audit_then_resume_writes_one() -> None:
    stub = _Stub([TARGET], storage_exc=StorageError("disk"))
    with pytest.raises(StorageError):
        await stub.service().delete(_admin(), DocScope.KB, TARGET.id)
    assert stub.audit.calls == []
    stub.storage_exc = None
    await stub.service().delete(_admin(), DocScope.KB, TARGET.id)
    (call,) = stub.audit.calls
    assert call.action is AuditAction.DOC_DELETE


# -- U13 --------------------------------------------------------------------------------------------
async def test_personal_delete_writes_no_audit() -> None:
    stub = _Stub([TARGET])
    await stub.service().delete(_user(), DocScope.PERSONAL, TARGET.id)
    assert stub.audit.calls == []
    assert f"row:{TARGET.id}" in stub.events


# -- U14 --------------------------------------------------------------------------------------------
async def test_audit_failure_on_delete_rolls_back_row_unit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = _Stub([TARGET], audit_exc=RuntimeError("db down"))
    caplog.set_level(logging.INFO)
    with pytest.raises(RuntimeError, match="db down"):
        await stub.service().delete(_admin(), DocScope.KB, TARGET.id)
    assert stub.events[-1] == "rollback"
    warnings = [r for r in caplog.records if r.getMessage() == "document delete incomplete"]
    assert len(warnings) == 1
    assert warnings[0].__dict__["step"] == "audit"
    assert warnings[0].__dict__["error_type"] == "RuntimeError"
    assert "db down" not in repr(vars(warnings[0]))


# -- U15 --------------------------------------------------------------------------------------------
def test_audit_detail_models_validate_and_dump_json() -> None:
    old_id = uuid.uuid4()
    dumped = DocReplaceDetail(
        filename="a.pdf", old_version=1, new_version=2, old_document_id=old_id
    ).model_dump(mode="json")
    assert dumped == {
        "filename": "a.pdf",
        "old_version": 1,
        "new_version": 2,
        "old_document_id": str(old_id),
    }
    with pytest.raises(ValidationError):
        DocRetryDetail(filename="a", version=1, extra="x")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        DocDeleteDetail(filename="a", version="x")  # type: ignore[arg-type]
    assert DocUploadDetail(filename="a").model_dump(mode="json") == {"filename": "a"}
    assert DocRetryDetail(filename="a", version=2).model_dump(mode="json") == {
        "filename": "a",
        "version": 2,
    }


# -- U16 --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["ingestion.py", "document_delete.py"])
def test_ingestion_and_delete_services_import_no_session_or_sdk(name: str) -> None:
    tree = ast.parse((APP / "services" / name).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        for module in modules:
            assert not module.startswith(("sqlalchemy", "pinecone")), module
