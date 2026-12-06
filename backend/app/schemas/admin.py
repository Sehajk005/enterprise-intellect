"""Admin console request/response schemas (Backend Schema section 7)."""

from datetime import datetime
from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, Field, StrictInt

from app.schemas.documents import KbCategory, ListedDocStatus

INVITE_MIN_DAYS: Final = 1
INVITE_MAX_DAYS: Final = 30


ADMIN_DOCS_PAGE_SIZE: Final = 20
ADMIN_DOCS_MAX_PAGE_SIZE: Final = 100
ADMIN_DOCS_MAX_PAGE: Final = 10_000
ADMIN_DOCS_Q_MAX: Final = 200


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")  # static, never echoes input
    return value


class AdminDocQuery(BaseModel):
    """Query of GET /admin/documents. Unknown params are ignored (scope is never client input)."""

    q: Annotated[str, Field(max_length=ADMIN_DOCS_Q_MAX), AfterValidator(_no_nul)] | None = None
    category: KbCategory | None = None
    status: ListedDocStatus | None = None
    page: Annotated[int, Field(ge=1, le=ADMIN_DOCS_MAX_PAGE)] = 1
    page_size: Annotated[int, Field(ge=1, le=ADMIN_DOCS_MAX_PAGE_SIZE)] = ADMIN_DOCS_PAGE_SIZE


class InviteIn(BaseModel):
    # None (omitted or null): the service uses settings.invite_ttl_days (default 7).
    expires_in_days: Annotated[StrictInt, Field(ge=INVITE_MIN_DAYS, le=INVITE_MAX_DAYS)] | None = (
        None
    )


class InviteOut(BaseModel):
    code: str  # display form, shown once, never stored in plain text
    expires_at: datetime  # aware UTC
