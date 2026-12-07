"""Shared response schemas."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel


class Citation(BaseModel):
    """One source behind an answer (Backend Schema section 7)."""

    document_id: UUID
    filename: str
    page: int | None
    section: str | None
    chunk_index: int
    score: float


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    details: dict[str, Any] = {}
