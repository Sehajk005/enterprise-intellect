"""Shared retry helper for upstream calls (FR-2.1-03, TRD section 12).

Three attempts in total, exponential backoff with jitter, a per-attempt timeout. Only timeouts
and errors the caller's classifier calls retryable are retried; everything else is re-raised
unchanged. When the attempts run out the caller gets ``UpstreamUnavailableError``.

Logs carry the operation, model, attempt numbers and status code, never the error text (API
errors can echo request content) and never input text.
"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Final

from app.core.errors import UpstreamUnavailableError

logger = logging.getLogger("app.providers.retry")

RETRY_ATTEMPTS: Final = 3
RETRY_BASE_DELAY_S: Final = 0.5


def backoff_delay(
    attempt: int,
    *,
    base_delay_s: float = RETRY_BASE_DELAY_S,
    rand: Callable[[], float] = random.random,
) -> float:
    """Delay after the ``attempt``-th (1-based) failure: base * 2^(n-1) * (0.5 + jitter)."""
    return base_delay_s * 2 ** (attempt - 1) * (0.5 + rand())


def _status_code(exc: BaseException) -> int | None:
    for attr in ("code", "status_code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


async def with_retries[T](
    operation: Callable[[], Awaitable[T]],
    *,
    name: str,
    model: str | None,
    is_retryable: Callable[[BaseException], bool],
    timeout_s: float,
    attempts: int = RETRY_ATTEMPTS,
    base_delay_s: float = RETRY_BASE_DELAY_S,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    rand: Callable[[], float] = random.random,
) -> T:
    attempt = 0
    while True:
        attempt += 1
        try:
            async with asyncio.timeout(timeout_s):
                return await operation()
        except Exception as exc:  # CancelledError is a BaseException and is never caught
            extra = {
                "operation": name,
                "model": model,
                "attempt": attempt,
                "max_attempts": attempts,
                "error_type": type(exc).__name__,
                "status_code": _status_code(exc),
            }
            if not (isinstance(exc, TimeoutError) or is_retryable(exc)):
                logger.warning("upstream call rejected", extra=extra)
                raise
            if attempt >= attempts:
                logger.error("upstream call gave up", extra=extra)
                raise UpstreamUnavailableError() from exc
            delay = backoff_delay(attempt, base_delay_s=base_delay_s, rand=rand)
            logger.warning(
                "upstream call failed, retrying",
                extra={**extra, "retry_in_ms": round(delay * 1000)},
            )
            await sleep(delay)
