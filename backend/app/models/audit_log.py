"""audit_log table (Backend Schema sections 3 and 4). Append-only."""

import uuid
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from app.models.enums import AuditAction, sql_in
from app.models.organization import organization_id_column


class AuditLog(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "audit_log"
    __table_args__ = (CheckConstraint(sql_in("action", AuditAction), name="action"),)
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012  (mypy rejects ClassVar)

    organization_id: Mapped[uuid.UUID] = organization_id_column()
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    # No foreign keys on the targets, so entries survive deletes.
    target_document_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


# Audit screen.
Index("ix_audit_log_org_created_at", AuditLog.organization_id, AuditLog.created_at.desc())
