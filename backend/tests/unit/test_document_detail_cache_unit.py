"""GET /documents/{id} cached results (spec 4.4.3), without a database."""

import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.core.config import get_settings
from app.core.scope import Scope
from app.models.document import Document
from app.models.enums import UserRole
from app.prompts import keypoints_v1, summary_v1
from app.repositories.audit_log import AuditLogRepository
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.schemas.documents import KeyPoint, SummaryOut
from app.services.ingestion import IngestionService
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage

CHAT_ID = uuid.uuid4()


async def _ingest_job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


def _points(point: str = "P") -> dict[str, Any]:
    return {
        "prompt_version": keypoints_v1.VERSION,
        "points": [{"point": point, "page": 2, "section": None}],
    }


def _doc(
    status: str = "ready",
    *,
    token_count: int | None = 10,
    summary: str | None = "## S",
    summary_version: str | None = None,
    key_points: Any = "default",
    key_points_version: str | None = None,
) -> Document:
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
        namespace="ns",
        raw_path="p",
        token_count=token_count,
        summary=summary,
        summary_prompt_version=summary_version or summary_v1.VERSION,
        key_points=_points() if key_points == "default" else key_points,
        key_points_prompt_version=key_points_version or keypoints_v1.VERSION,
    )
    doc.created_at = datetime.now(UTC)
    return doc


class _Docs:
    def __init__(self, doc: Document | None) -> None:
        self.doc = doc

    async def get_personal(self, scope: Scope, doc_id: uuid.UUID) -> Document | None:
        return self.doc


class _Chats:
    async def find_upload_chat_for_group(self, scope: Scope, *, version_group_id: uuid.UUID) -> Any:
        return SimpleNamespace(id=CHAT_ID)


def _service(tmp_path: Path, doc: Document) -> IngestionService:
    return IngestionService(
        cast(DocumentRepository, _Docs(doc)),
        TempDirFileStorage(tmp_path / "store"),
        RecordingJobRunner(),
        get_settings(),
        ingest_job=_ingest_job,
        audit=cast(AuditLogRepository, RecordingAuditLog()),
        chats=cast(ChatRepository, _Chats()),
    )


def _scope() -> Scope:
    return Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)


async def test_nfr_4_4_01_ready_document_returns_cached_results(tmp_path: Path) -> None:
    doc = _doc()
    out = await _service(tmp_path, doc).get_personal_document(_scope(), doc.id)
    assert out.summary == SummaryOut(summary="## S", cached=True, prompt_version="summary-v1")
    assert out.key_points is not None
    assert out.key_points.points == [KeyPoint(point="P", page=2, section=None)]
    assert out.key_points.cached is True
    assert out.key_points.prompt_version == "keypoints-v1"


@pytest.mark.parametrize(
    "doc",
    [
        _doc(summary_version="summary-v0"),
        _doc(summary=""),
        _doc(summary="   \n"),
        _doc(summary=None),
    ],
)
async def test_stale_or_blank_summary_is_no_result(tmp_path: Path, doc: Document) -> None:
    out = await _service(tmp_path, doc).get_personal_document(_scope(), doc.id)
    assert out.summary is None
    assert out.key_points is not None  # judged independently


@pytest.mark.parametrize(
    "stored",
    [
        {"prompt_version": keypoints_v1.VERSION, "points": []},
        {"prompt_version": "keypoints-v0", "points": [{"point": "P", "page": 1, "section": None}]},
        {"prompt_version": keypoints_v1.VERSION},
        {"prompt_version": keypoints_v1.VERSION, "points": "x"},
        {"prompt_version": keypoints_v1.VERSION, "points": [{"page": 1}]},
        ["not", "a", "dict"],
        None,
    ],
)
async def test_malformed_stored_points_are_no_result(tmp_path: Path, stored: Any) -> None:
    doc = _doc(key_points=stored)
    out = await _service(tmp_path, doc).get_personal_document(_scope(), doc.id)
    assert out.key_points is None
    assert out.summary is not None


async def test_stale_key_points_column_version_is_no_result(tmp_path: Path) -> None:
    doc = _doc(key_points_version="keypoints-v0")
    out = await _service(tmp_path, doc).get_personal_document(_scope(), doc.id)
    assert out.key_points is None


@pytest.mark.parametrize("status", ["pending", "processing", "failed"])
async def test_not_ready_never_returns_cache(tmp_path: Path, status: str) -> None:
    doc = _doc(status)
    out = await _service(tmp_path, doc).get_personal_document(_scope(), doc.id)
    assert out.status == status
    assert out.summary is None
    assert out.key_points is None


@pytest.mark.parametrize("token_count", [get_settings().summary_max_tokens + 1, None])
async def test_too_long_never_returns_cache(tmp_path: Path, token_count: int | None) -> None:
    doc = _doc(token_count=token_count)
    out = await _service(tmp_path, doc).get_personal_document(_scope(), doc.id)
    assert out.summary is None
    assert out.key_points is None


async def test_at_the_limit_still_returns_cache(tmp_path: Path) -> None:
    doc = _doc(token_count=get_settings().summary_max_tokens)
    out = await _service(tmp_path, doc).get_personal_document(_scope(), doc.id)
    assert out.summary is not None and out.key_points is not None


async def test_cached_results_logs_no_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    doc = _doc(summary="SECRET-DETAIL-SUMMARY", key_points=_points("SECRET-DETAIL-POINT"))
    with caplog.at_level(logging.DEBUG):
        await _service(tmp_path, doc).get_personal_document(_scope(), doc.id)
    for rec in caplog.records:
        blob = rec.getMessage() + " ".join(str(v) for v in vars(rec).values())
        assert "SECRET-DETAIL" not in blob
