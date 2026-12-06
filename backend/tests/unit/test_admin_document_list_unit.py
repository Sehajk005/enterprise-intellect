"""AdminDocumentService.list_documents and AdminDocQuery for 2.5.1 with fakes (U1-U5)."""

import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ForbiddenError
from app.core.scope import Scope
from app.models import Document
from app.models.enums import DocStatus, UserRole
from app.repositories.documents import DocumentRepository, KbListPage, KbListRow
from app.schemas.admin import AdminDocQuery
from app.services.admin_documents import AdminDocumentService

ORG = uuid.uuid4()
ADMIN = Scope(ORG, uuid.uuid4(), UserRole.ADMIN)
USER = Scope(ORG, uuid.uuid4(), UserRole.USER)
T = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _doc(name: str, status: str = "ready", version: int = 1) -> Document:
    doc = Document(
        organization_id=ORG,
        scope="kb",
        owner_user_id=None,
        uploaded_by=ADMIN.user_id,
        filename=name,
        mime_type="text/plain",
        size_bytes=1,
        content_hash="a" * 64,
        category="HR",
        version=version,
        status=status,
        namespace="ns",
        raw_path="raw",
        error_message="boom" if status == "failed" else None,
    )
    doc.created_at = T
    return doc


class _FakeRepo:
    def __init__(self, page: KbListPage | None = None) -> None:
        self.calls: list[tuple[Scope, dict[str, Any]]] = []
        self.page = page or KbListPage([], 0)

    async def list_kb(self, scope: Scope, **kwargs: Any) -> KbListPage:
        self.calls.append((scope, kwargs))
        return self.page


def _service(repo: _FakeRepo) -> AdminDocumentService:
    return AdminDocumentService(cast(DocumentRepository, repo))


# -- U1 ----------------------------------------------------------------------------------------
def test_admin_doc_query_defaults_and_bounds() -> None:
    q = AdminDocQuery()
    assert (q.q, q.category, q.status, q.page, q.page_size) == (None, None, None, 1, 20)
    bad: list[dict[str, Any]] = [
        {"page": 0},
        {"page": 10001},
        {"page_size": 0},
        {"page_size": 101},
        {"status": "superseded"},
        {"status": "deleting"},
        {"category": "Marketing"},
        {"q": "x" * 201},
    ]
    for kwargs in bad:
        with pytest.raises(ValidationError):
            AdminDocQuery(**kwargs)
    assert AdminDocQuery(page=10000, page_size=100, q="x" * 200).page == 10000


# -- U2 ----------------------------------------------------------------------------------------
async def test_service_rejects_non_admin_scope_without_repo_call() -> None:
    repo = _FakeRepo()
    with pytest.raises(ForbiddenError):
        await _service(repo).list_documents(USER, AdminDocQuery())
    assert repo.calls == []


# -- U3 ----------------------------------------------------------------------------------------
async def test_service_passes_trimmed_q_limit_offset() -> None:
    repo = _FakeRepo()
    svc = _service(repo)
    await svc.list_documents(
        ADMIN, AdminDocQuery(page=3, page_size=20, q="  leave ", status="failed")
    )
    scope, kw = repo.calls[0]
    assert scope == ADMIN
    assert kw["q"] == "leave"
    assert kw["limit"] == 20
    assert kw["offset"] == 40
    assert kw["status"] is DocStatus.FAILED
    assert kw["category"] is None
    await svc.list_documents(ADMIN, AdminDocQuery(q="   "))
    assert repo.calls[1][1]["q"] is None
    assert repo.calls[1][1]["status"] is None


# -- U4 ----------------------------------------------------------------------------------------
async def test_service_maps_rows_to_document_out() -> None:
    a, b = _doc("A.pdf", "failed", 2), _doc("B.txt")
    repo = _FakeRepo(KbListPage([KbListRow(a, "x@example.test"), KbListRow(b, None)], 41))
    out = await _service(repo).list_documents(ADMIN, AdminDocQuery(page=2, page_size=5))
    assert [i.filename for i in out.items] == ["A.pdf", "B.txt"]
    assert [i.uploaded_by_email for i in out.items] == ["x@example.test", None]
    assert all(i.chat_id is None and i.scope == "kb" for i in out.items)
    assert out.items[0].status == "failed" and out.items[0].error_message == "boom"
    assert out.items[0].version == 2
    assert (out.total, out.page, out.page_size) == (41, 2, 5)


# -- U5 ----------------------------------------------------------------------------------------
async def test_list_kb_requires_scope() -> None:
    repo = DocumentRepository(cast(AsyncSession, object()))
    with pytest.raises(TypeError):
        await repo.list_kb(
            cast(Scope, "not-a-scope"), q=None, category=None, status=None, limit=20, offset=0
        )
