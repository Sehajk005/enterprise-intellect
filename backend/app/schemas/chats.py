"""Chat request and response schemas (Backend Schema section 7).

Responses carry no organization or user ids, namespaces or storage paths.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, StringConstraints

from app.schemas.common import Citation

ChatModeLiteral = Literal["kb", "upload"]
ChatTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ChatCreateIn(BaseModel):
    """Only KB chats are created here; upload chats come from POST /documents."""

    mode: Literal["kb"] = "kb"


class ChatRenameIn(BaseModel):
    title: ChatTitle


class ChatSummaryOut(BaseModel):
    id: UUID
    mode: ChatModeLiteral
    title: str
    document_id: UUID | None
    document_status: str | None
    updated_at: datetime


class MessageOut(BaseModel):
    id: UUID
    role: Literal["user", "assistant"]
    content: str
    status: Literal["complete", "not_found", "error"]
    citations: list[Citation]
    created_at: datetime


class ChatDetailOut(ChatSummaryOut):
    messages: list[MessageOut]
