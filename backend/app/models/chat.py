"""chats table (Backend Schema sections 3 and 4)."""

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.enums import ChatMode, sql_in
from app.models.organization import organization_id_column


class Chat(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "chats"
    __table_args__ = (
        CheckConstraint(sql_in("mode", ChatMode), name="mode"),
        # An upload chat keeps its row (document_id NULL) after its document is deleted.
        CheckConstraint(
            "(mode = 'kb' AND document_id IS NULL) OR mode = 'upload'",
            name="kb_has_no_document",
        ),
    )

    organization_id: Mapped[uuid.UUID] = organization_id_column()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, server_default="New chat")
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )


# Sidebar list.
Index("ix_chats_sidebar", Chat.user_id, Chat.mode, Chat.updated_at.desc())
