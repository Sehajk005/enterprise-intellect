"""Server-Sent Events wire format: one frame per event, single-line JSON data."""

from collections.abc import AsyncGenerator, AsyncIterator
from typing import Final, Protocol

import anyio
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.schemas.chats import StreamEvent

SSE_HEADERS: Final = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def encode_event(payload: StreamEvent) -> bytes:
    """``model_dump_json`` escapes newlines and carriage returns, so one ``data:`` line is enough
    and model output can never start a new frame."""
    return f"event: {payload.event}\ndata: {payload.model_dump_json()}\n\n".encode()


class EventSource(Protocol):
    def __aiter__(self) -> AsyncIterator[StreamEvent]: ...

    async def __anext__(self) -> StreamEvent: ...

    async def aclose(self) -> None: ...


async def encode_stream(events: EventSource) -> AsyncGenerator[bytes]:
    try:
        async for event in events:
            yield encode_event(event)
    finally:
        await events.aclose()


class EventStreamResponse(StreamingResponse):
    """SSE response that always closes its event source (spec 3.3.1 IN-02).

    Starlette never closes ``body_iterator``, and a disconnect while a frame is being written
    leaves it suspended; closing it here lets the turn save its partial answer and release its
    session. The close is shielded: a cancelled request must still finish it.
    """

    media_type = "text/event-stream"

    def __init__(self, events: EventSource, status_code: int = 200) -> None:
        # status_code: FastAPI reads it from this signature when it builds the OpenAPI schema.
        self._events = events
        self._frames = encode_stream(events)
        super().__init__(
            self._frames,
            status_code=status_code,
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._frames.aclose()
                # An unstarted frames generator skips its finally; close the source directly.
                await self._events.aclose()
