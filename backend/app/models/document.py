"""documents table (Backend Schema sections 3 and 4)."""

import uuid
from datetime import date
from typing import Any

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.enums import DocScope, DocStatus, sql_in
from app.models.organization import organization_id_column


class Document(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    # Filename and content-hash uniqueness are enforced by the ingestion service, not here:
    # during a Replace the old and new versions briefly share a filename.
    __table_args__ = (
        Index("ix_documents_dup_name", "organization_id", "scope", "owner_user_id", "filename"),
        Index("ix_documents_dup_hash", "organization_id", "scope", "owner_user_id", "content_hash"),
        UniqueConstraint(
            "version_group_id", "version", name="uq_documents_version_group_id_version"
        ),
        CheckConstraint(sql_in("scope", DocScope), name="scope"),
        CheckConstraint(sql_in("status", DocStatus), name="status"),
        CheckConstraint(
            "(scope = 'kb' AND owner_user_id IS NULL) "
            "OR (scope = 'personal' AND owner_user_id IS NOT NULL)",
            name="scope_owner",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    organization_id: Mapped[uuid.UUID] = organization_id_column()
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    # Keep owner_user_id before uploaded_by: the CASCADE foreign key must be created first so
    # that deleting a user removes their personal documents before the RESTRICT check runs.
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    category: Mapped[str | None] = mapped_column(String(50), nullable=True)
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    # Same for every version of one file. Defaults to the id, so it is set in Python.
    version_group_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=DocStatus.PENDING.value
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    namespace: Mapped[str] = mapped_column(String(100), nullable=False)
    chunker_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(50), nullable=True)
    embedding_dim: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    chunk_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw_path: Mapped[str] = mapped_column(String(500), nullable=False)
    text_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_points: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    summary_prompt_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    key_points_prompt_version: Mapped[str | None] = mapped_column(String(20), nullable=True)

    def __init__(self, **kw: Any) -> None:
        # None counts as absent, as in Organization.
        doc_id = kw.get("id")
        kw["id"] = uuid.uuid4() if doc_id is None else uuid.UUID(str(doc_id))
        if kw.get("version_group_id") is None:
            kw["version_group_id"] = kw["id"]
        super().__init__(**kw)


# Admin list with filters.
Index(
    "ix_documents_admin_list",
    Document.organization_id,
    Document.scope,
    Document.status,
    Document.created_at.desc(),
)
