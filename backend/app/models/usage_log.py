"""usage_log table (Backend Schema sections 3 and 4)."""

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from app.models.enums import UsageKind, sql_in
from app.models.organization import organization_id_column


class UsageLog(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "usage_log"
    __table_args__ = (
        Index("ix_usage_log_org_created_at", "organization_id", "created_at"),
        CheckConstraint(sql_in("kind", UsageKind), name="kind"),
    )
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012  (mypy rejects ClassVar)

    organization_id: Mapped[uuid.UUID] = organization_id_column()
    # Null for seed and background jobs.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(50), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
