"""Pure-ASGI request-ID middleware plus the one-line access log."""

import logging
import re
import time
import uuid
from collections.abc import Iterable

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import request_id_var

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

_HEADER_KEY = REQUEST_ID_HEADER.lower().encode("latin-1")

access_logger = logging.getLogger("app.request")


def _resolve_request_id(headers: Iterable[tuple[bytes, bytes]]) -> str:
    """Reuse a valid incoming request ID, otherwise generate one."""
    for name, value in headers:
        if name.lower() == _HEADER_KEY:
            candidate = value.decode("latin-1")
            if _VALID_ID.match(candidate):
                return candidate
            break
    return uuid.uuid4().hex


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        rid = _resolve_request_id(scope["headers"])

        token = request_id_var.set(rid)
        scope.setdefault("state", {})["request_id"] = rid
        start = time.perf_counter()
        status = 500

        async def wrapped_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = rid
            await send(message)

        def fields(code: int) -> dict[str, object]:
            return {
                "method": scope["method"],
                "path": scope["path"],
                "status": code,
                "latency_ms": round((time.perf_counter() - start) * 1000, 2),
            }

        try:
            await self.app(scope, receive, wrapped_send)
            access_logger.info("request completed", extra=fields(status))
        except Exception:
            access_logger.exception("request failed", extra=fields(500))
            raise
        finally:
            request_id_var.reset(token)
