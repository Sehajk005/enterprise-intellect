"""IngestionService.start_upload without a database (spec 2.4.1)."""

import hashlib
import logging
import time
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.config import Settings, get_settings
from app.core.errors import (
    ConflictError,
    FileTooLargeError,
    ForbiddenError,
    UnprocessableError,
    UnsupportedFileError,
)
from app.core.scope import Scope
from app.ingestion.file_validation import FileKind, validate_upload
from app.models.document import Document
from app.models.enums import DocScope, UserRole
from app.providers.storage import StoredFileNotFoundError
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository, DuplicateMatches
from app.schemas.documents import OnConflict
from app.services.ingestion import DuplicateResolution, IngestionService, UploadRequest
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage

SEED = Path(__file__).resolve().parents[2] / "seed_docs"
UNSUPPORTED = "Only PDF, DOCX and TXT files up to 10 MB are supported."
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


async def _ingest_job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


def _scope(role: UserRole = UserRole.ADMIN) -> Scope:
    return Scope(uuid.uuid4(), uuid.uuid4(), role)


class _StubDocs:
    def __init__(self, log: list[str], fail: Exception | None = None) -> None:
        self.log = log
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    async def lock_duplicate_range(self, scope: Scope, **kw: Any) -> None:
        return None

    async def find_duplicates(self, scope: Scope, **kw: Any) -> DuplicateMatches:
        return DuplicateMatches(None, {})

    async def create_pending(self, scope: Scope, **kw: Any) -> Document:
        self.log.append("create_pending")
        self.calls.append({"scope": scope, **kw})
        if self.fail is not None:
            raise self.fail
        doc = Document(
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


class _Service(IngestionService):
    def __init__(self, *args: Any, log: list[str], **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.log = log
        self.dup_calls: list[tuple[str, str]] = []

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
        self.log.append("dup_check")
        self.dup_calls.append((filename, content_hash))
        return await super()._check_duplicates(
            scope,
            doc_scope,
            filename,
            content_hash,
            on_conflict=on_conflict,
            new_filename=new_filename,
        )


class _Env:
    def __init__(self, tmp_path: Path, fail: Exception | None = None) -> None:
        self.log: list[str] = []
        self.docs = _StubDocs(self.log, fail)
        self.root = tmp_path / "store"
        self.storage = TempDirFileStorage(self.root)
        self.jobs = RecordingJobRunner()
        self.settings: Settings = get_settings()
        self.service = _Service(
            cast(DocumentRepository, self.docs),
            self.storage,
            self.jobs,
            self.settings,
            ingest_job=_ingest_job,
            audit=cast(AuditLogRepository, RecordingAuditLog()),
            log=self.log,
        )
        orig_save = self.storage.save
        log = self.log

        async def save(data: bytes) -> str:
            log.append("save")
            return await orig_save(data)

        self.storage.save = save  # type: ignore[method-assign]
        orig_enqueue = self.jobs.enqueue

        def enqueue(job: Any, *ids: uuid.UUID) -> None:
            log.append("enqueue")
            orig_enqueue(job, *ids)

        self.jobs.enqueue = enqueue  # type: ignore[method-assign]

    def stored_files(self) -> list[Path]:
        return list(self.root.glob("*")) if self.root.exists() else []

    def nothing_happened(self) -> bool:
        return not self.stored_files() and not self.docs.calls and not self.jobs.calls


@pytest.fixture
def env(tmp_path: Path) -> _Env:
    return _Env(tmp_path)


def _upload(
    data: bytes = b"Remote work is allowed on Tuesdays.\n",
    filename: str = "Notes.txt",
    category: str | None = "HR",
    effective_date: date | None = None,
) -> UploadRequest:
    return UploadRequest(
        data=data, filename=filename, category=category, effective_date=effective_date
    )


async def test_ac_2_4_01_start_upload_stores_inserts_pending_enqueues_once_under_1s(
    env: _Env,
) -> None:
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    started = time.perf_counter()
    out = await env.service.start_upload(
        _scope(), DocScope.KB, _upload(data, "Remote_Work_Guidelines.txt", "HR")
    )
    assert time.perf_counter() - started < 1.0
    assert (out.status, out.scope, out.version, out.category) == ("pending", "kb", 1, "HR")
    assert out.chat_id is None and out.uploaded_by_email is None
    call = env.docs.calls[0]
    assert await env.storage.open(call["raw_path"]) == data
    assert len(env.stored_files()) == 1
    assert env.jobs.calls == [(_ingest_job, (out.id,))]
    assert env.log == ["dup_check", "save", "create_pending", "enqueue"]


async def test_fr_2_4_01_content_hash_is_sha256_hex(env: _Env) -> None:
    data = b"Some policy text.\n"
    await env.service.start_upload(_scope(), DocScope.KB, _upload(data))
    expected = hashlib.sha256(data).hexdigest()
    call = env.docs.calls[0]
    assert call["content_hash"] == expected
    assert len(expected) == 64 and expected == expected.lower()
    assert env.service.dup_calls[0][1] == expected
    assert call["mime_type"] == "text/plain"
    assert call["size_bytes"] == len(data)


async def test_fr_2_4_01_duplicate_check_runs_before_any_write(tmp_path: Path) -> None:
    env = _Env(tmp_path)

    async def boom(*_a: Any, **_k: Any) -> None:
        raise ConflictError()

    env.service._check_duplicates = boom  # type: ignore[method-assign,assignment]
    with pytest.raises(ConflictError):
        await env.service.start_upload(_scope(), DocScope.KB, _upload())
    assert env.nothing_happened()

    env2 = _Env(tmp_path / "second")
    with pytest.raises(UnsupportedFileError):
        await env2.service.start_upload(_scope(), DocScope.KB, _upload(PNG, "leave.pdf"))
    assert env2.service.dup_calls == []


async def test_unsupported_type_415_nothing_stored(env: _Env) -> None:
    with pytest.raises(UnsupportedFileError) as info:
        await env.service.start_upload(_scope(), DocScope.KB, _upload(PNG, "leave.pdf"))
    assert info.value.status_code == 415
    assert info.value.code == "unsupported_file"
    assert info.value.message == UNSUPPORTED
    assert env.nothing_happened()


async def test_oversize_413_nothing_stored(env: _Env) -> None:
    data = b"a" * (10 * 1024 * 1024 + 1)
    with pytest.raises(FileTooLargeError) as info:
        await env.service.start_upload(_scope(), DocScope.KB, _upload(data))
    assert info.value.status_code == 413
    assert info.value.code == "unsupported_file"
    assert info.value.message == UNSUPPORTED
    assert env.nothing_happened()


async def test_kb_upload_by_user_role_forbidden(env: _Env) -> None:
    with pytest.raises(ForbiddenError) as info:
        await env.service.start_upload(_scope(UserRole.USER), DocScope.KB, _upload())
    assert info.value.status_code == 403 and info.value.code == "forbidden"
    assert env.nothing_happened()


@pytest.mark.parametrize("category", [None, "Marketing", "hr"])
async def test_kb_category_required_and_from_fixed_list(env: _Env, category: str | None) -> None:
    with pytest.raises(UnprocessableError) as info:
        await env.service.start_upload(_scope(), DocScope.KB, _upload(category=category))
    assert info.value.code == "validation_error"
    assert info.value.details["fields"][0]["field"] == "category"
    assert env.nothing_happened()


async def test_kb_category_general_passes(env: _Env) -> None:
    out = await env.service.start_upload(_scope(), DocScope.KB, _upload(category="General"))
    assert out.category == "General"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("C:\\docs\\Policy.pdf", "Policy.pdf"),
        ("../x/Leave.txt", "Leave.txt"),
        ("  Notes.txt ", "Notes.txt"),
        ("a" * 251 + ".txt", "a" * 251 + ".txt"),
        ("a\x00b.txt", "ab.txt"),
        ("\u202etxt.exe", "txt.exe"),
    ],
)
async def test_filename_normalised_to_display_name(env: _Env, raw: str, expected: str) -> None:
    out = await env.service.start_upload(_scope(), DocScope.KB, _upload(filename=raw))
    assert out.filename == expected
    assert env.docs.calls[0]["filename"] == expected


@pytest.mark.parametrize("raw", ["", "   ", "\x00", "a" * 252 + ".txt"])
async def test_filename_blank_or_too_long_is_422(env: _Env, raw: str) -> None:
    with pytest.raises(UnprocessableError) as info:
        await env.service.start_upload(_scope(), DocScope.KB, _upload(filename=raw))
    assert info.value.code == "validation_error"
    assert info.value.details["fields"][0]["field"] == "file"
    assert env.nothing_happened()


async def test_row_insert_failure_removes_stored_raw_file(tmp_path: Path) -> None:
    env = _Env(tmp_path, fail=RuntimeError("db down"))
    with pytest.raises(RuntimeError, match="db down"):
        await env.service.start_upload(_scope(), DocScope.KB, _upload())
    key = env.docs.calls[0]["raw_path"]
    with pytest.raises(StoredFileNotFoundError):
        await env.storage.open(key)
    assert env.jobs.calls == []


def _max_txt(settings: Settings) -> bytes:
    """Exactly max_upload_bytes of valid UTF-8 (non-ASCII, tab, CRLF), so every scan really runs."""
    line = (
        "Remote work policy: staff may work from home up to 3 days – café rules apply.\tSee §4.\r\n"
    )
    unit = line.encode("utf-8")
    n = settings.max_upload_bytes
    data = unit * (n // len(unit))
    data += b"x" * (n - len(data))
    assert len(data) == n
    data.decode("utf-8")
    return data


class _MemStorage:
    """In-memory FileStorage: no disk, so only the CPU path is timed."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    async def save(self, data: bytes) -> str:
        self.files["k"] = data
        return "k"

    async def open(self, key: str) -> bytes:
        return self.files[key]

    async def delete(self, key: str) -> None:
        self.files.pop(key, None)


async def test_ac_2_4_01_max_size_valid_txt_start_upload_under_1s(env: _Env) -> None:
    data = _max_txt(env.settings)
    started = time.perf_counter()
    out = await env.service.start_upload(_scope(), DocScope.KB, _upload(data, "big.txt", "HR"))
    assert time.perf_counter() - started < 1.0
    assert out.status == "pending"
    call = env.docs.calls[0]
    assert call["mime_type"] == "text/plain"
    assert call["size_bytes"] == env.settings.max_upload_bytes
    assert await env.storage.open(call["raw_path"]) == data
    assert len(env.jobs.calls) == 1


async def test_ac_2_4_01_nfr_2_4_01_sync_cpu_path_at_max_size_within_budget(
    tmp_path: Path,
) -> None:
    settings = get_settings()
    data = _max_txt(settings)
    log: list[str] = []
    service = IngestionService(
        cast(DocumentRepository, _StubDocs(log)),
        _MemStorage(),
        RecordingJobRunner(),
        settings,
        ingest_job=_ingest_job,
        audit=cast(AuditLogRepository, RecordingAuditLog()),
    )
    best = float("inf")
    for _ in range(3):
        started = time.perf_counter()
        await service.start_upload(_scope(), DocScope.KB, _upload(data, "big.txt", "HR"))
        best = min(best, time.perf_counter() - started)
    assert best < 0.30


def _reference_txt_ok(data: bytes) -> bool:
    """The pre-change 2.2.1 rule, kept here as the oracle."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return not any(ord(ch) < 0x20 and ch not in "\t\n\r\f" for ch in text)


_VERDICT_INPUTS: list[bytes] = [
    *(b"ok " + bytes([b]) + b" end" for b in range(0x20)),
    b"del \x7f",
    "x\u0085y".encode(),
    b"\xef\xbb\xbf" + b"bom text\n",
    "日本語\r\n".encode(),
    "é\tx\f".encode(),
    b"\xc3(",
    b"\xff",
    b"\xe2\x82",
    "Café".encode("cp1252"),
]


@pytest.mark.parametrize("data", _VERDICT_INPUTS)
def test_nfr_2_4_01_txt_verdict_unchanged_by_speed_fix(data: bytes) -> None:
    if _reference_txt_ok(data):
        assert validate_upload(data, max_upload_mb=10).kind is FileKind.TXT
    else:
        with pytest.raises(UnsupportedFileError):
            validate_upload(data, max_upload_mb=10)


async def test_cleanup_failure_never_masks_insert_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class _LockedStorage(_MemStorage):
        async def delete(self, key: str) -> None:
            raise PermissionError("locked")

    log: list[str] = []
    storage = _LockedStorage()
    jobs = RecordingJobRunner()
    service = IngestionService(
        cast(DocumentRepository, _StubDocs(log, RuntimeError("db down"))),
        storage,
        jobs,
        get_settings(),
        ingest_job=_ingest_job,
        audit=cast(AuditLogRepository, RecordingAuditLog()),
    )
    caplog.set_level(logging.WARNING)
    with pytest.raises(RuntimeError, match="db down"):
        await service.start_upload(
            _scope(), DocScope.KB, _upload(b"Secret body text.\n", "Private-Name.txt")
        )
    records = [r for r in caplog.records if r.getMessage() == "raw file cleanup failed"]
    assert len(records) == 1
    assert records[0].storage_key == "k"  # type: ignore[attr-defined]
    blob = records[0].getMessage() + repr(records[0].__dict__)
    assert "Private-Name" not in blob and "Secret body" not in blob
    assert jobs.calls == []


async def test_upload_log_has_ids_not_document_text(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    doc_text = "Zebra-quartz-sentence-that-must-not-be-logged"
    caplog.set_level(logging.INFO)
    out = await env.service.start_upload(
        _scope(), DocScope.KB, _upload(f"{doc_text}\n".encode(), "Mystery-Filename.txt")
    )
    records = [r for r in caplog.records if r.getMessage() == "upload accepted"]
    assert len(records) == 1
    assert records[0].doc_id == str(out.id)  # type: ignore[attr-defined]
    for r in caplog.records:
        blob = r.getMessage() + repr(r.__dict__)
        assert doc_text not in blob
        assert "Mystery-Filename" not in blob
