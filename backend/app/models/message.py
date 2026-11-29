"""messages table (Backend Schema sections 3 and 4)."""

import uuid
from typing import Any

from sqlalchemy import REAL, CheckConstraint, ForeignKey, Index, String, Text, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from app.models.enums import MessageRole, MessageStatus, sql_in
from app.models.organization import organization_id_column


class Message(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_chat_id_created_at", "chat_id", "created_at"),
        CheckConstraint(sql_in("role", MessageRole), name="role"),
        CheckConstraint(sql_in("status", MessageStatus), name="status"),
    )
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012  (mypy rejects ClassVar)

    chat_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("chats.id", ondelete="CASCADE"), nullable=False
    )
    organization_id: Mapped[uuid.UUID] = organization_id_column()
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=MessageStatus.COMPLETE.value
    )
    citations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    rewritten_query: Mapped[str | None] = mapped_column(Text, nullable=True)
    top_score: Mapped[float | None] = mapped_column(REAL, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
