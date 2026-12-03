"""Per-IP rate limit for POST /admin/unlock (TRD 2, 10). slowapi, in-memory, one process."""

from typing import Final

from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.requests import Request

from app.core.errors import RateLimitedError

UNLOCK_RATE_LIMIT: Final = "10/minute"  # per client IP, on POST /admin/unlock only

limiter = Limiter(
    key_func=get_remote_address,
    strategy="moving-window",
    storage_uri="memory://",
    headers_enabled=False,
)


@limiter.limit(UNLOCK_RATE_LIMIT)
async def _count_unlock_attempt(request: Request) -> None:
    """slowapi checks and counts the hit before this (empty) body runs."""


async def limit_unlock_attempts(request: Request) -> None:
    """Route dependency for /admin/unlock: one hit per request; 429 in the TRD 9 shape."""
    try:
        await _count_unlock_attempt(request)
    except RateLimitExceeded:
        raise RateLimitedError() from None
