"""Document request/response schemas (Backend Schema section 7)."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

KbCategory = Literal["HR", "IT", "Finance", "Legal", "General"]


class DocumentOut(BaseModel):
    """Never carries a hash, storage path, namespace or owner id."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    scope: Literal["kb", "personal"]
    status: Literal["pending", "processing", "ready", "failed"]
    error_message: str | None
    category: str | None
    effective_date: date | None
    version: int
    page_count: int | None
    uploaded_by_email: str | None  # filled by the admin list (2.5.1), None on upload
    chat_id: uuid.UUID | None  # None for KB documents
    created_at: datetime


ListedDocStatus = Literal["pending", "processing", "ready", "failed"]


class DocumentListOut(BaseModel):
    items: list[DocumentOut]
    total: int  # rows matching the filters, all pages
    page: int
    page_size: int


class SummaryOut(BaseModel):
    summary: str
    cached: bool
    prompt_version: str


class GenerateIn(BaseModel):
    regenerate: bool = False


class KeyPoint(BaseModel):
    point: str
    page: int | None
    section: str | None


class KeyPointsOut(BaseModel):
    points: list[KeyPoint]
    cached: bool
    prompt_version: str


class DocumentDetailOut(DocumentOut):
    """GET /documents/{id} (TRD 9): the document plus its valid cached results, if any."""

    summary: SummaryOut | None = None  # cached=True when present
    key_points: KeyPointsOut | None = None  # cached=True when present


OnConflict = Literal["replace", "keep_both"]
DuplicateAction = Literal["replace", "keep_both", "cancel"]


class DuplicateConflict(BaseModel):
    """Details of a duplicate 409 (Backend Schema section 7)."""

    kind: Literal["duplicate_name", "duplicate_identical"]
    existing: DocumentOut
    allowed_actions: list[DuplicateAction]
    suggested_filename: str | None
