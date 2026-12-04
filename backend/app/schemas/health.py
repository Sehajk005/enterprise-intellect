"""Response model for GET /api/v1/health."""

from typing import Literal

from pydantic import BaseModel

HealthStatus = Literal["ok", "error"]


class HealthOut(BaseModel):
    postgres: HealthStatus
    pinecone: HealthStatus

    @property
    def healthy(self) -> bool:
        """True when every component is "ok". Not serialized."""
        return all(v == "ok" for v in self.model_dump().values())
