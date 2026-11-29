"""Who is asking: the tenant scope every repository method takes (TRD section 3, Layering rules)."""

import uuid
from dataclasses import dataclass

from app.models.enums import UserRole


@dataclass(frozen=True, slots=True)
class Scope:
    """Built from the authenticated token only, never from client input."""

    organization_id: uuid.UUID
    user_id: uuid.UUID
    role: UserRole

    def __post_init__(self) -> None:
        # Ids must arrive parsed, so a malformed token claim never reaches a query.
        for name in ("organization_id", "user_id"):
            if not isinstance(getattr(self, name), uuid.UUID):
                raise TypeError(f"Scope.{name} must be a uuid.UUID")
        object.__setattr__(self, "role", UserRole(self.role))
