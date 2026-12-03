"""Admin console request/response schemas (Backend Schema section 7)."""

from datetime import datetime
from typing import Annotated, Final

from pydantic import BaseModel, Field, StrictInt

INVITE_MIN_DAYS: Final = 1
INVITE_MAX_DAYS: Final = 30


class InviteIn(BaseModel):
    # None (omitted or null): the service uses settings.invite_ttl_days (default 7).
    expires_in_days: Annotated[StrictInt, Field(ge=INVITE_MIN_DAYS, le=INVITE_MAX_DAYS)] | None = (
        None
    )


class InviteOut(BaseModel):
    code: str  # display form, shown once, never stored in plain text
    expires_at: datetime  # aware UTC
