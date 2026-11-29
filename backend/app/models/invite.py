"""invites table (Backend Schema sections 3 and 4)."""

import uuid
from datetime import datetime

from sqlalchemy import CHAR, DateTime, ForeignKey, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from app.models.organization import organization_id_column


class Invite(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "invites"
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012  (mypy rejects ClassVar)

    organization_id: Mapped[uuid.UUID] = organization_id_column()
    code_hash: Mapped[str] = mapped_column(CHAR(64), unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    used_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
