"""Spec 3.3.2 plan tests 1-13 (eval EV-01, 03, 04, 07..13): errors and disconnects during a stream."""

import asyncio
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import anyio
import pytest

from app.core.errors import GENERIC_500_MESSAGE, UpstreamUnavailableError
from app.core.logging import request_id_var
from app.core.scope import Scope
from app.core.sse import EventStreamResponse, encode_stream
from app.models.enums import UserRole
from app.schemas.chats import (
    MessageOut,
    StreamDone,
    StreamError,
    StreamEvent,
    StreamMeta,
    StreamToken,
)
from app.services.message_stream import MessageStreamService, TurnUnit
from app.services.rag import AnswerDone, AnswerEvent, AnswerStarted, AnswerToken

UPSTREAM_MESSAGE = "The assistant is temporarily unavailable, please try again."
SCOPE = Scope(organization_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.USER)
CHAT_ID = uuid.uuid4()
X = uuid.uuid4()
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class _Hang:
    pass


HANG = _Hang()
Item = AnswerEvent | BaseException | _Hang


def _done() -> AnswerDone:
    return AnswerDone(
        MessageOut.model_validate(
            {
                "id": X,
                "role": "assistant",
                "content": "Employees get 14 days.",
                "status": "complete",
                "citations": [],
                "created_at": T0,
            }
        )
    )


class FakePipeline:
    def __init__(
        self,
        items: Sequence[Item],
        *,
        record_result: bool = True,
        record_error: Exception | None = None,
        record_delay: float = 0.0,
    ) -> None:
        self._items = list(items)
        self._record_result = record_result
        self._record_error = record_error
        self._record_delay = record_delay
        self.log: list[str] = []
        self.records: list[dict[str, Any]] = []
        self.closed = False

    async def answer(
        self, scope: Scope, chat_id: uuid.UUID, question: str, *, request_id: str | None = None
    ) -> AsyncIterator[AnswerEvent]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[AnswerEvent]:
        try:
            for item in self._items:
                if isinstance(item, BaseException):
                    raise item
                if isinstance(item, _Hang):
                    await asyncio.Event().wait()
                else:
                    yield item
        finally:
            self.closed = True

    async def record_interrupted_answer(
        self, scope: Scope, chat_id: uuid.UUID, **kwargs: Any
    ) -> bool:
        await asyncio.sleep(self._record_delay)
        self.log.append("record")
        self.records.append(kwargs)
        if self._record_error is not None:
            raise self._record_error
        return self._record_result


class FakeUnits:
    def __init__(
        self,
        pipeline: FakePipeline,
        log: list[str],
        *,
        commit_error: Exception | None = None,
        commit_delay: float = 0.0,
    ) -> None:
        self._pipeline = pipeline
        self._log = log
        self._commit_error = commit_error
        self._commit_delay = commit_delay

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[TurnUnit]:
        self._log.append("enter")

        async def commit() -> None:
            await asyncio.sleep(self._commit_delay)
            if self._commit_error is not None:
                raise self._commit_error
            self._log.append("commit")

        try:
            yield TurnUnit(rag=self._pipeline, commit=commit)
        finally:
            self._log.append("exit")


def _service(
    items: Sequence[Item],
    *,
    commit_error: Exception | None = None,
    commit_delay: float = 0.0,
    **pipeline_kwargs: Any,
) -> tuple[MessageStreamService, FakePipeline, list[str]]:
    log: list[str] = []
    pipeline = FakePipeline(items, **pipeline_kwargs)
    pipeline.log = log
    units = FakeUnits(pipeline, log, commit_error=commit_error, commit_delay=commit_delay)
    return MessageStreamService(units), pipeline, log


async def _collect(service: MessageStreamService, log: list[str]) -> list[StreamEvent]:
    events: list[StreamEvent] = []
    stream = await service.start(SCOPE, CHAT_ID, "question")
    async for event in stream:
        events.append(event)
        if isinstance(event, StreamError):
            log.append("error")
        elif isinstance(event, StreamDone):
            log.append("done")
    return events


def _started(rewrite: str | None = None, score: float | None = None) -> AnswerStarted:
    return AnswerStarted(X, rewrite, score)


def _error_of(events: Sequence[StreamEvent]) -> StreamError:
    last = events[-1]
    assert isinstance(last, StreamError)
    return last


# 1 (EV-01)
async def test_fails_after_3_tokens_keeps_partial_then_error_AC_3_3_02() -> None:
    service, pipeline, log = _service(
        [
            _started("rq", 0.8),
            AnswerToken("Emp"),
            AnswerToken("loyees "),
            AnswerToken("get"),
            UpstreamUnavailableError(),
        ]
    )
    token = request_id_var.set("rid-1")
    try:
        stream = await service.start(SCOPE, CHAT_ID, "question")
    finally:
        request_id_var.reset(token)
    events: list[StreamEvent] = []
    async for event in stream:
        events.append(event)
        if isinstance(event, StreamError):
            log.append("error")
    assert [e.event for e in events] == ["meta", "token", "token", "token", "error"]
    assert _error_of(events).model_dump() == {
        "code": "upstream_unavailable",
        "message": UPSTREAM_MESSAGE,
    }
    assert pipeline.records == [
        {
            "message_id": X,
            "content": "Employees get",
            "rewritten_query": "rq",
            "top_score": 0.8,
            "request_id": "rid-1",
        }
    ]
    assert log == ["enter", "record", "commit", "error", "exit"]
    assert pipeline.closed


# 2
async def test_upstream_fails_before_first_token_keeps_empty_message_edge_2() -> None:
    service, pipeline, log = _service([_started(), UpstreamUnavailableError()])
    events = await _collect(service, log)
    assert [e.event for e in events] == ["meta", "error"]
    assert pipeline.records[0]["message_id"] == X
    assert pipeline.records[0]["content"] == ""
    assert log == ["enter", "record", "commit", "error", "exit"]


# 3 (EV-04)
async def test_failure_before_meta_keeps_question_with_empty_error_Q1() -> None:
    service, pipeline, log = _service([UpstreamUnavailableError()])
    events = await _collect(service, log)
    assert [e.event for e in events] == ["error"]
    assert _error_of(events).code == "upstream_unavailable"
    record = pipeline.records[0]
    assert (record["message_id"], record["content"]) == (None, "")
    assert (record["rewritten_query"], record["top_score"]) == (None, None)
    assert log == ["enter", "record", "commit", "error", "exit"]


# 4 (EV-07)
async def test_unexpected_error_keeps_partial_as_internal_error_behaviour_3() -> None:
    service, pipeline, log = _service(
        [_started(), AnswerToken("a"), RuntimeError("boom secret text")]
    )
    events = await _collect(service, log)
    assert [e.event for e in events] == ["meta", "token", "error"]
    error = _error_of(events)
    assert (error.code, error.message) == ("internal_error", GENERIC_500_MESSAGE)
    assert pipeline.records[0]["content"] == "a"
    assert log == ["enter", "record", "commit", "error", "exit"]
    assert all("boom secret text" not in e.model_dump_json() for e in events)


# 5 (EV-08a)
async def test_record_failure_still_sends_error_and_never_commits() -> None:
    service, _, log = _service(
        [_started(), AnswerToken("a"), UpstreamUnavailableError()],
        record_error=RuntimeError("db down"),
    )
    events = await _collect(service, log)
    assert _error_of(events).code == "upstream_unavailable"
    assert "commit" not in log
    assert "exit" in log


# 6 (EV-08b)
async def test_chat_gone_nothing_kept_no_commit() -> None:
    service, _, log = _service(
        [_started(), AnswerToken("a"), UpstreamUnavailableError()], record_result=False
    )
    events = await _collect(service, log)
    assert _error_of(events).code == "upstream_unavailable"
    assert "commit" not in log


# 7 (EV-09a)
async def test_commit_failure_after_done_records_nothing_FR_3_3_02() -> None:
    service, _, log = _service(
        [_started(), AnswerToken("a"), _done()], commit_error=RuntimeError("db down")
    )
    events = await _collect(service, log)
    error = _error_of(events)
    assert error.code == "internal_error"
    assert not any(isinstance(e, StreamDone) for e in events)
    assert "record" not in log


# 8 (EV-10)
async def test_cancel_mid_stream_keeps_partial_and_reraises_FR_3_3_05() -> None:
    service, pipeline, log = _service(
        [_started(), AnswerToken("a"), AnswerToken("b"), asyncio.CancelledError()]
    )
    received: list[StreamEvent] = []
    stream = await service.start(SCOPE, CHAT_ID, "question")
    with pytest.raises(asyncio.CancelledError):
        async for event in stream:
            received.append(event)
    assert [e.event for e in received] == ["meta", "token", "token"]
    assert pipeline.records[0]["message_id"] == X
    assert pipeline.records[0]["content"] == "ab"
    assert log == ["enter", "record", "commit", "exit"]


# 9 (EV-10)
async def test_close_mid_stream_keeps_partial_and_closes_pipeline_FR_3_3_05() -> None:
    service, pipeline, log = _service(
        [_started(), AnswerToken("a"), AnswerToken("b"), AnswerToken("c"), _done()]
    )
    stream = await service.start(SCOPE, CHAT_ID, "question")
    assert isinstance(await anext(stream), StreamMeta)
    assert isinstance(await anext(stream), StreamToken)
    assert isinstance(await anext(stream), StreamToken)
    await stream.aclose()
    assert pipeline.records[0]["content"] == "ab"
    assert log == ["enter", "record", "commit", "exit"]
    assert pipeline.closed
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


# 10 (EV-12)
async def test_failed_turn_save_survives_level_triggered_cancel_FR_3_3_05() -> None:
    service, pipeline, log = _service(
        [_started(), AnswerToken("a"), AnswerToken("b"), HANG],
        record_delay=0.01,
        commit_delay=0.01,
    )
    stream = await service.start(SCOPE, CHAT_ID, "question")
    seen = 0
    with anyio.CancelScope() as scope:
        async for _event in stream:
            seen += 1
            if seen == 3:  # meta + 2 tokens: the next pull hangs
                scope.cancel()
    assert seen == 3
    assert pipeline.records[0]["content"] == "ab"
    assert "commit" in log


# 11 (EV-09b)
async def test_close_after_done_records_nothing() -> None:
    service, _, log = _service([_started(), AnswerToken("a"), _done()])
    stream = await service.start(SCOPE, CHAT_ID, "question")
    async for event in stream:
        if isinstance(event, StreamDone):
            log.append("done")
            break
    await stream.aclose()
    assert log == ["enter", "commit", "exit", "done"]


# 12 (EV-13)
async def test_encode_stream_closes_its_source_IN_02() -> None:
    state = {"closed": False}

    async def source() -> AsyncGenerator[StreamEvent]:
        try:
            for text in ("a", "b", "c"):
                yield StreamToken(text=text)
        finally:
            state["closed"] = True

    frames = encode_stream(source())
    assert await anext(frames) == b'event: token\ndata: {"text":"a"}\n\n'
    assert not state["closed"]
    await frames.aclose()
    assert state["closed"]


# 13 (EV-13)
async def test_event_stream_response_closes_body_on_disconnect_IN_02_NFR_3_3_03() -> None:
    state = {"closed": False}

    async def source() -> AsyncGenerator[StreamEvent]:
        try:
            yield StreamToken(text="a")
            await asyncio.Event().wait()
        finally:
            state["closed"] = True

    response = EventStreamResponse(source())
    first_sent = asyncio.Event()
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        await first_sent.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)
        if message["type"] == "http.response.body" and message.get("body"):
            first_sent.set()

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "method": "POST",
        "path": "/x",
        "headers": [],
    }
    await asyncio.wait_for(response(scope, receive, send), 5)  # type: ignore[arg-type]
    assert state["closed"]
    start = sent[0]
    headers = {k.decode(): v.decode() for k, v in start["headers"]}
    assert headers["content-type"].startswith("text/event-stream")
    assert headers["cache-control"] == "no-cache"
    assert headers["x-accel-buffering"] == "no"
    bodies = [m["body"] for m in sent if m["type"] == "http.response.body" and m.get("body")]
    assert bodies == [b'event: token\ndata: {"text":"a"}\n\n']


# WR-01
async def test_response_closes_turn_when_body_never_starts_WR_01() -> None:
    service, _, log = _service([AnswerToken("a")])
    response = EventStreamResponse(await service.start(SCOPE, CHAT_ID, "question"))
    assert log == ["enter"]

    async def receive() -> dict[str, Any]:
        await asyncio.Event().wait()
        return {}

    async def send(message: dict[str, Any]) -> None:
        raise OSError("client gone")

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "method": "POST",
        "path": "/x",
        "headers": [],
    }
    with pytest.raises(OSError):
        await asyncio.wait_for(response(scope, receive, send), 5)  # type: ignore[arg-type]
    assert "exit" in log


# EV-11
async def test_cancel_before_meta_keeps_empty_message_Q1() -> None:
    service, pipeline, log = _service([asyncio.CancelledError()])
    stream = await service.start(SCOPE, CHAT_ID, "question")
    received: list[StreamEvent] = []
    with pytest.raises(asyncio.CancelledError):
        async for event in stream:
            received.append(event)
    assert received == []
    record = pipeline.records[0]
    assert (record["message_id"], record["content"]) == (None, "")
    assert log == ["enter", "record", "commit", "exit"]
