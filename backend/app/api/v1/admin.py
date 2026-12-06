"""Admin console routes (TRD 9 Auth "Admin"): every route here needs an unlocked admin session.

/admin/passkey and /admin/unlock are NOT here: they live on admin_session.py (admin role only),
because an admin must reach them before having a session.

Register routes only with `@router.<method>` / `include_router`; `add_route`,
`add_websocket_route`, `mount` and `host` get neither the /admin prefix nor require_admin_session.
"""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile

from app.core.config import Settings, get_settings
from app.core.deps import (
    AdminDocumentServiceDep,
    AdminServiceDep,
    AdminSessionDep,
    DocumentDeletionServiceDep,
    IngestionServiceDep,
    require_admin_session,
)
from app.models.enums import DocScope
from app.schemas.admin import AdminDocQuery, InviteIn, InviteOut
from app.schemas.documents import DocumentListOut, DocumentOut, KbCategory, OnConflict
from app.services.ingestion import UploadRequest

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin_session)])


@router.post("/invites", status_code=201, response_model=InviteOut)
async def create_invite(
    body: InviteIn, admin: AdminSessionDep, service: AdminServiceDep
) -> InviteOut:
    return await service.create_invite(admin, body.expires_in_days)


@router.get("/documents", response_model=DocumentListOut)
async def list_kb_documents(
    admin: AdminSessionDep,
    service: AdminDocumentServiceDep,
    query: Annotated[AdminDocQuery, Query()],
) -> DocumentListOut:
    return await service.list_documents(admin.scope, query)


@router.post("/documents", status_code=202, response_model=DocumentOut)
async def upload_kb_document(
    admin: AdminSessionDep,
    service: IngestionServiceDep,
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File()],
    category: Annotated[KbCategory, Form()],
    effective_date: Annotated[date | None, Form()] = None,
    on_conflict: Annotated[OnConflict | None, Form()] = None,
    new_filename: Annotated[str | None, Form()] = None,
) -> DocumentOut:
    data = await file.read(settings.max_upload_bytes + 1)  # bounded; validation decides
    return await service.start_upload(
        admin.scope,
        DocScope.KB,
        UploadRequest(
            data=data,
            filename=file.filename or "",
            category=category,
            effective_date=effective_date,
            on_conflict=on_conflict,
            new_filename=new_filename,
        ),
    )


@router.post("/documents/{doc_id}/retry", status_code=202, response_model=DocumentOut)
async def retry_kb_document(
    doc_id: uuid.UUID, admin: AdminSessionDep, service: IngestionServiceDep
) -> DocumentOut:
    return await service.retry(admin.scope, DocScope.KB, doc_id)


@router.delete("/documents/{doc_id}", status_code=204, response_class=Response)
async def delete_kb_document(
    doc_id: uuid.UUID, admin: AdminSessionDep, service: DocumentDeletionServiceDep
) -> Response:
    await service.delete(admin.scope, DocScope.KB, doc_id)
    return Response(status_code=204)
