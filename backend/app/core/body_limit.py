"""Cap the request body with the TRD section 9 ``unsupported_file`` error (spec 2.4.1).

FastAPI parses a multipart body before it resolves auth, so without a cap an unauthenticated
client could spool any amount of data to disk. This guard refuses a declared oversized
Content-Length up front and cuts off a streamed (chunked) body once it passes the cap, both
before multipart parsing and before authentication.
"""

from fastapi import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import FileTooLargeError, handle_app_error


class _BodyTooLargeError(Exception):
    pass


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, max_body_size: int, message: str) -> None:
        self.app = app
        self.max_body_size = max_body_size
        self.message = message

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        for name, value in scope["headers"]:
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    break
                if declared > self.max_body_size:
                    await self._reject(scope, receive, send)
                    return
                break

        total = 0
        exceeded = False
        started = False

        async def limited_receive() -> Message:
            nonlocal total, exceeded
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > self.max_body_size:
                    exceeded = True
                    raise _BodyTooLargeError
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if exceeded:
                # The app is answering an aborted read (FastAPI turns it into a 400): replace it.
                if message["type"] == "http.response.start" and not started:
                    started = True
                    await self._reject(scope, receive, send)
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except _BodyTooLargeError:
            if started:
                raise
            await self._reject(scope, receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = await handle_app_error(Request(scope, receive), FileTooLargeError(self.message))
        await response(scope, receive, send)
