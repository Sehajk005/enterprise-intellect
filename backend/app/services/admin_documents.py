"""Admin document list (spec 2.5.1). Logs nothing: no search term, no filename."""

from app.core.errors import ForbiddenError
from app.core.scope import Scope
from app.models.enums import DocStatus, UserRole
from app.repositories.documents import DocumentRepository, KbListRow
from app.schemas.admin import AdminDocQuery
from app.schemas.documents import DocumentListOut, DocumentOut


def _to_list_item(row: KbListRow) -> DocumentOut:
    doc = row.document
    return DocumentOut(
        id=doc.id,
        filename=doc.filename,
        scope="kb",
        status=DocStatus(doc.status).value,  # type: ignore[arg-type]
        error_message=doc.error_message,
        category=doc.category,
        effective_date=doc.effective_date,
        version=doc.version,
        page_count=doc.page_count,
        uploaded_by_email=row.uploaded_by_email,
        chat_id=None,
        created_at=doc.created_at,
    )


class AdminDocumentService:
    def __init__(self, documents: DocumentRepository) -> None:
        self._documents = documents

    async def list_documents(self, scope: Scope, query: AdminDocQuery) -> DocumentListOut:
        if scope.role is not UserRole.ADMIN:
            raise ForbiddenError()
        page = await self._documents.list_kb(
            scope,
            q=(query.q or "").strip() or None,
            category=query.category,
            status=DocStatus(query.status) if query.status else None,
            limit=query.page_size,
            offset=(query.page - 1) * query.page_size,
        )
        return DocumentListOut(
            items=[_to_list_item(r) for r in page.rows],
            total=page.total,
            page=query.page,
            page_size=query.page_size,
        )
