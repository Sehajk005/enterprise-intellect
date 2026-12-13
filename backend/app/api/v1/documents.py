"""User document routes (TRD 9): thin; one service call, scoped to the token's user."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile

from app.core.config import Settings, get_settings
from app.core.deps import (
    CurrentUserDep,
    DocumentDeletionServiceDep,
    IngestionServiceDep,
    SummaryServiceDep,
)
from app.models.enums import DocScope
from app.schemas.documents import (
    DocumentDetailOut,
    DocumentOut,
    GenerateIn,
    KeyPointsOut,
    OnConflict,
    SummaryOut,
)
from app.services.ingestion import UploadRequest

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("", status_code=202, response_model=DocumentOut)
async def upload_personal_document(
    current: CurrentUserDep,
    service: IngestionServiceDep,
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File()],
    on_conflict: Annotated[OnConflict | None, Form()] = None,
    new_filename: Annotated[str | None, Form()] = None,
) -> DocumentOut:
    data = await file.read(settings.max_upload_bytes + 1)  # bounded; validation decides
    return await service.start_upload(
        current.scope,
        DocScope.PERSONAL,
        UploadRequest(
            data=data,
            filename=file.filename or "",
            on_conflict=on_conflict,
            new_filename=new_filename,
        ),
    )


@router.get("/{doc_id}", response_model=DocumentDetailOut)
async def get_personal_document(
    doc_id: uuid.UUID, current: CurrentUserDep, service: IngestionServiceDep
) -> DocumentDetailOut:
    return await service.get_personal_document(current.scope, doc_id)


@router.post("/{doc_id}/retry", status_code=202, response_model=DocumentOut)
async def retry_personal_document(
    doc_id: uuid.UUID, current: CurrentUserDep, service: IngestionServiceDep
) -> DocumentOut:
    return await service.retry(current.scope, DocScope.PERSONAL, doc_id)


@router.delete("/{doc_id}", status_code=204, response_class=Response)
async def delete_personal_document(
    doc_id: uuid.UUID, current: CurrentUserDep, service: DocumentDeletionServiceDep
) -> Response:
    await service.delete(current.scope, DocScope.PERSONAL, doc_id)
    return Response(status_code=204)


@router.post("/{doc_id}/summary", response_model=SummaryOut)
async def generate_summary(
    doc_id: uuid.UUID,
    current: CurrentUserDep,
    service: SummaryServiceDep,
    body: GenerateIn | None = None,
) -> SummaryOut:
    return await service.summarize(
        current.scope, doc_id, regenerate=body is not None and body.regenerate
    )


@router.post("/{doc_id}/key-points", response_model=KeyPointsOut)
async def generate_key_points(
    doc_id: uuid.UUID,
    current: CurrentUserDep,
    service: SummaryServiceDep,
    body: GenerateIn | None = None,
) -> KeyPointsOut:
    return await service.key_points(
        current.scope, doc_id, regenerate=body is not None and body.regenerate
    )
