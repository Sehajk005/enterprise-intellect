"""One streamed chat turn (FR-3.3-01..03): maps ``RagService`` events to the SSE payloads.

``start`` runs the pre-stream checks (ownership, mode) so they surface as normal JSON errors,
then returns the stream. The turn commits before ``done`` is yielded. A failure while streaming
(spec 3.3.2) keeps the question and stores the partial answer with status ``error`` (record,
commit, then the ``error`` event); a client disconnect does the same and sends nothing. The save
runs shielded and time-bounded so a cancelled request can still finish it. Logs counts, enums and
codes only, never any question, answer, title or filename.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Final, Protocol

import anyio

from app.core.errors import GENERIC_500_MESSAGE, AppError
from app.core.logging import get_request_id
from app.core.scope import Scope
from app.schemas.chats import StreamDone, StreamError, StreamEvent, StreamMeta, StreamToken
from app.services.rag import AnswerDone, AnswerEvent, AnswerStarted, AnswerToken

logger = logging.getLogger("app.services.message_stream")

FAILED_TURN_SAVE_TIMEOUT_S: Final = 5.0


class AnswerPipeline(Protocol):
    async def answer(
        self, scope: Scope, chat_id: uuid.UUID, question: str, *, request_id: str | None = None
    ) -> AsyncIterator[AnswerEvent]: ...

    async def record_interrupted_answer(
        self,
        scope: Scope,
        chat_id: uuid.UUID,
        *,
        message_id: uuid.UUID | None,
        content: str,
        rewritten_query: str | None,
        top_score: float | None,
        request_id: str | None,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class TurnUnit:
    rag: AnswerPipeline
    commit: Callable[[], Awaitable[None]]


# One session per turn. Only an explicit commit() persists; leaving the context without it
# (normally, by error or by cancellation) rolls back, then closes.
TurnUnitOfWork = Callable[[], AbstractAsyncContextManager[TurnUnit]]


class MessageStreamService:
    def __init__(self, units: TurnUnitOfWork) -> None:
        self._units = units

    async def start(self, scope: Scope, chat_id: uuid.UUID, question: str) -> "TurnStream":
        """Raises ChatNotFoundError (404) / ConflictError (409) before any event."""
        rid = get_request_id()  # captured inside the request context
        gen = self._turn(scope, chat_id, question, rid)
        try:
            await anext(gen)  # prime: runs the pre-stream checks, raises here
        except StopAsyncIteration:  # unreachable: _turn always yields the ready marker
            raise RuntimeError("turn ended before it was ready") from None
        return TurnStream(gen)

    async def _turn(
        self, scope: Scope, chat_id: uuid.UUID, question: str, rid: str | None
    ) -> AsyncGenerator[StreamEvent | None]:
        done: AnswerDone | None = None
        started: AnswerStarted | None = None
        texts: list[str] = []
        async with self._units() as unit:
            events = await unit.rag.answer(scope, chat_id, question, request_id=rid)
            yield None  # ready marker, consumed by start(); never sent

            def keep_failed() -> Awaitable[bool]:
                return self._keep_failed(unit, events, scope, chat_id, rid, started, texts, done)

            try:
                async for event in events:
                    if isinstance(event, AnswerStarted):
                        started = event
                        yield StreamMeta(
                            message_id=event.message_id, rewritten_query=event.rewritten_query
                        )
                    elif isinstance(event, AnswerToken):
                        texts.append(event.text)
                        yield StreamToken(text=event.text)
                    else:
                        done = event
                if done is None:
                    raise RuntimeError("turn ended without AnswerDone")
                with anyio.CancelScope(shield=True):  # FR-3.3-02: a disconnect can't split it
                    await unit.commit()  # persisted before done
            except AppError as exc:
                kept = await keep_failed()
                logger.info(
                    "chat stream failed",
                    extra={"code": exc.code, "error_type": type(exc).__name__}
                    | _progress(started, texts, kept),
                )
                yield StreamError(code=exc.code, message=exc.message)
                return
            except Exception as exc:
                kept = await keep_failed()
                logger.exception(
                    "chat stream failed",
                    extra={"code": "internal_error", "error_type": type(exc).__name__}
                    | _progress(started, texts, kept),
                )
                yield StreamError(code="internal_error", message=GENERIC_500_MESSAGE)
                return
            except (asyncio.CancelledError, GeneratorExit):
                # Client disconnect: store what was streamed, send nothing (error row 2).
                kept = await keep_failed()
                logger.info("chat stream disconnected", extra=_progress(started, texts, kept))
                raise
        logger.info(
            "chat stream done",
            extra={
                "status": done.message.status,
                "tokens": len(texts),
                "citations": len(done.message.citations),
            },
        )
        yield StreamDone(message=done.message)

    async def _keep_failed(
        self,
        unit: TurnUnit,
        events: AsyncIterator[AnswerEvent],
        scope: Scope,
        chat_id: uuid.UUID,
        rid: str | None,
        started: AnswerStarted | None,
        texts: list[str],
        done: AnswerDone | None,
    ) -> bool:
        """Stops generation, then stores the partial answer as ``error`` and commits it.

        Never raises. Shielded and time-bounded, so a cancelled task can still save; on a
        timeout or any failure nothing is kept and the unit rolls back.
        """
        with anyio.move_on_after(FAILED_TURN_SAVE_TIMEOUT_S, shield=True):
            try:
                await _aclose(events)
                if done is not None:  # the assistant row is already in the transaction: roll back
                    return False
                kept = await unit.rag.record_interrupted_answer(
                    scope,
                    chat_id,
                    message_id=started.message_id if started else None,
                    content="".join(texts),
                    rewritten_query=started.rewritten_query if started else None,
                    top_score=started.top_score if started else None,
                    request_id=rid,
                )
                if kept:
                    await unit.commit()
                return kept
            except Exception as exc:  # noqa: BLE001  # saving is best effort; never mask the cause
                logger.warning(
                    "chat stream failed turn not kept", extra={"error_type": type(exc).__name__}
                )
                return False
        return False


def _progress(started: AnswerStarted | None, texts: list[str], kept: bool) -> dict[str, Any]:
    phase = "before_meta" if started is None else "streaming"
    return {"phase": phase, "tokens": len(texts), "kept": kept}


async def _aclose(iterator: AsyncIterator[AnswerEvent]) -> None:
    aclose = getattr(iterator, "aclose", None)
    if aclose is not None:
        await aclose()


class TurnStream:
    """The turn's events without the ready marker. ``aclose`` closes the turn (and its session)
    even when iteration never started, which an async generator wrapper cannot do."""

    def __init__(self, gen: AsyncGenerator[StreamEvent | None]) -> None:
        self._gen = gen

    def __aiter__(self) -> "TurnStream":
        return self

    async def __anext__(self) -> StreamEvent:
        async for event in self._gen:
            if event is not None:
                return event
        raise StopAsyncIteration

    async def aclose(self) -> None:
        await self._gen.aclose()
