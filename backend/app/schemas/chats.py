"""Chat request and response schemas (Backend Schema section 7).

Responses carry no organization or user ids, namespaces or storage paths.
"""

from datetime import datetime
from typing import Annotated, ClassVar, Literal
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


# Streaming (Backend Schema 7). ``event`` is the SSE event name, not part of the JSON payload.
MessageContent = Annotated[str, StringConstraints(min_length=1, max_length=2000)]  # not stripped


class MessageIn(BaseModel):
    content: MessageContent


class StreamMeta(BaseModel):
    event: ClassVar[Literal["meta"]] = "meta"
    message_id: UUID
    rewritten_query: str | None


class StreamToken(BaseModel):
    event: ClassVar[Literal["token"]] = "token"
    text: str


class StreamDone(BaseModel):
    event: ClassVar[Literal["done"]] = "done"
    message: MessageOut


class StreamError(BaseModel):
    event: ClassVar[Literal["error"]] = "error"
    code: str
    message: str


type StreamEvent = StreamMeta | StreamToken | StreamDone | StreamError
