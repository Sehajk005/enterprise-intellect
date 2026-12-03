"""organizations table (Backend Schema section 3)."""

import uuid
from typing import Any

from sqlalchemy import ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, MappedColumn, mapped_column

from app.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin


def kb_namespace_for(org_id: uuid.UUID) -> str:
    """Pinecone namespace of an organization's knowledge base."""
    return f"org_{org_id}_kb"


def organization_id_column() -> MappedColumn[uuid.UUID]:
    """The ``organization_id`` tenant key carried by every data table (NFR-13).

    Call it in the class body: the column keeps its position among the model's columns.
    """
    return mapped_column(Uuid, ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)


class Organization(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "organizations"
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012  (mypy rejects ClassVar)

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Pointer flipped after a re-index. Defaults from the id, so it is set in Python.
    active_kb_namespace: Mapped[str] = mapped_column(String(100), nullable=False)

    def __init__(self, **kw: Any) -> None:
        # None and blank count as absent: otherwise the namespace would be shared across orgs.
        org_id = kw.get("id")
        kw["id"] = uuid.uuid4() if org_id is None else uuid.UUID(str(org_id))
        namespace = kw.get("active_kb_namespace")
        if namespace is None or not str(namespace).strip():
            kw["active_kb_namespace"] = kb_namespace_for(kw["id"])
        super().__init__(**kw)
