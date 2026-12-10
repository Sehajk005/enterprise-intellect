"""Spec 3.3.1 plan tests 1-12 (eval EV-01, EV-02, EV-10, EV-12): SSE encoding and the stream service."""

import ast
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.errors import (
    GENERIC_500_MESSAGE,
    ChatNotFoundError,
    ConflictError,
    UpstreamUnavailableError,
)
from app.core.logging import request_id_var
from app.core.scope import Scope
from app.core.sse import SSE_HEADERS, encode_event
from app.main import create_app
from app.models.enums import UserRole
from app.providers.fake_llm import FakeLLMProvider
from app.providers.llm import LLMProvider
from app.schemas.chats import (
    MessageIn,
    MessageOut,
    StreamDone,
    StreamError,
    StreamEvent,
    StreamMeta,
    StreamToken,
)
from app.schemas.common import Citation
from app.services.message_stream import MessageStreamService, TurnUnit
from app.services.rag import AnswerDone, AnswerEvent, AnswerStarted, AnswerToken

STREAM_FILE = Path(__file__).resolve().parents[2] / "app" / "services" / "message_stream.py"
FORBIDDEN_PREFIXES = (
    "sqlalchemy",
    "pinecone",
    "google",
    "app.core.db",
    "app.providers.gemini_llm",
    "app.providers.gemini_embeddings",
    "app.providers.fake_",
)
UPSTREAM_MESSAGE = "The assistant is temporarily unavailable, please try again."
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SCOPE = Scope(organization_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.USER)
CHAT_ID = uuid.uuid4()


def _message(content: str = "Employees get 14 days.", status: str = "complete") -> MessageOut:
    return MessageOut.model_validate(
        {
            "id": uuid.uuid4(),
            "role": "assistant",
            "content": content,
            "status": status,
            "citations": [
                Citation(
                    document_id=uuid.uuid4(),
                    filename="HR.pdf",
                    page=2,
                    section=None,
                    chunk_index=0,
                    score=0.9,
                )
            ]
            if status == "complete"
            else [],
            "created_at": T0,
        }
    )


class FakePipeline:
    """``answer()`` returns a scripted list of events, or raises (before or while iterating)."""

    def __init__(
        self,
        events: Sequence[AnswerEvent | BaseException] = (),
        *,
        raises: BaseException | None = None,
    ) -> None:
        self._events = list(events)
        self._raises = raises
        self.request_ids: list[str | None] = []
        self.log: list[str] = []
        self.records: list[dict[str, Any]] = []

    async def answer(
        self, scope: Scope, chat_id: uuid.UUID, question: str, *, request_id: str | None = None
    ) -> AsyncIterator[AnswerEvent]:
        self.request_ids.append(request_id)
        if self._raises is not None:
            raise self._raises
        return self._iterate()

    async def record_interrupted_answer(
        self, scope: Scope, chat_id: uuid.UUID, **kwargs: Any
    ) -> bool:
        self.log.append("record")
        self.records.append(kwargs)
        return True

    async def _iterate(self) -> AsyncIterator[AnswerEvent]:
        for item in self._events:
            if isinstance(item, BaseException):
                raise item
            yield item


class FakeUnits:
    def __init__(
        self, pipeline: FakePipeline, log: list[str], *, commit_error: Exception | None = None
    ) -> None:
        self._pipeline = pipeline
        self._log = log
        self._commit_error = commit_error

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[TurnUnit]:
        self._log.append("enter")

        async def commit() -> None:
            if self._commit_error is not None:
                raise self._commit_error
            self._log.append("commit")

        try:
            yield TurnUnit(rag=self._pipeline, commit=commit)
        finally:
            self._log.append("exit")


def _service(
    pipeline: FakePipeline, *, commit_error: Exception | None = None
) -> tuple[MessageStreamService, list[str]]:
    log: list[str] = []
    pipeline.log = log
    return MessageStreamService(FakeUnits(pipeline, log, commit_error=commit_error)), log


async def _collect(
    service: MessageStreamService, log: list[str] | None = None
) -> list[StreamEvent]:
    events: list[StreamEvent] = []
    stream = await service.start(SCOPE, CHAT_ID, "question")
    async for event in stream:
        events.append(event)
        if log is not None and isinstance(event, StreamDone):
            log.append("done")
    return events


# 1 (EV-01)
def test_encode_event_exact_bytes_FR_3_3_01() -> None:
    meta = encode_event(StreamMeta(message_id=uuid.UUID(int=1), rewritten_query=None))
    token = encode_event(StreamToken(text="a\nb"))
    error = encode_event(StreamError(code="upstream_unavailable", message="x"))
    done = encode_event(StreamDone(message=_message()))

    assert meta == (
        b'event: meta\ndata: {"message_id":"00000000-0000-0000-0000-000000000001",'
        b'"rewritten_query":null}\n\n'
    )
    assert token == b'event: token\ndata: {"text":"a\\nb"}\n\n'
    assert token.count(b"\n") == 3
    assert error == b'event: error\ndata: {"code":"upstream_unavailable","message":"x"}\n\n'
    assert done.startswith(b"event: done\ndata: ")
    payload = json.loads(done.split(b"data: ", 1)[1])
    assert set(payload) == {"message"}
    assert set(payload["message"]) == {"id", "role", "content", "status", "citations", "created_at"}
    for frame in (meta, token, error, done):
        assert "event" not in json.loads(frame.split(b"data: ", 1)[1])
    assert SSE_HEADERS == {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


# EV-02
def test_hostile_token_text_cannot_forge_a_frame() -> None:
    hostile = [
        'x\n\nevent: done\ndata: {"message":null}\n\n',
        "a\r\nevent: error\rb",
    ]
    for text in hostile:
        frame = encode_event(StreamToken(text=text))
        assert frame.count(b"\n") == 3
        assert b"\r" not in frame
        data_line = frame.split(b"\n")[1]
        assert data_line.startswith(b"data: ")
        assert json.loads(data_line[len(b"data: ") :])["text"] == text


# 2
def test_message_in_bounds_behaviour_1() -> None:
    assert MessageIn(content="x").content == "x"
    assert MessageIn(content="x" * 2000).content == "x" * 2000
    for bad in ("", "x" * 2001):
        with pytest.raises(ValidationError):
            MessageIn(content=bad)
    with pytest.raises(ValidationError):
        MessageIn.model_validate({})
    assert MessageIn(content="  x  ").content == "  x  "
    assert MessageIn.model_validate({"content": "q", "organization_id": "z"}).content == "q"


# 3
def _imported(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            parts = ["app", "services"][: 3 - node.level] if node.level else []
            base = ".".join([*parts, *([node.module] if node.module else [])])
            found.append(base)
            if base != "app.providers":
                found += [f"{base}.{a.name}" for a in node.names]
    return found


def _violations(source: str) -> list[str]:
    return [
        module
        for module in _imported(source)
        if module == "app.providers"
        or any(
            module == p or module.startswith(p if p.endswith("_") else p + ".")
            for p in FORBIDDEN_PREFIXES
        )
    ]


def test_message_stream_service_layering() -> None:
    assert _violations(STREAM_FILE.read_text(encoding="utf-8")) == []
    bad = "from sqlalchemy import select\nfrom ..providers import get_llm_provider\n"
    bad += "from app.providers.fake_llm import FakeLLMProvider\n"
    assert len(_violations(bad)) >= 3


# 4
def test_create_app_exposes_llm_provider() -> None:
    app = create_app()
    assert isinstance(app.state.llm_provider, LLMProvider)
    assert isinstance(app.state.llm_provider, FakeLLMProvider)


# 5
@pytest.mark.parametrize("error", [ChatNotFoundError(), ConflictError("upload chat")])
async def test_start_raises_before_any_event_and_never_commits_behaviour_1(
    error: Exception,
) -> None:
    service, log = _service(FakePipeline(raises=error))
    with pytest.raises(type(error)) as caught:
        await service.start(SCOPE, CHAT_ID, "question")
    assert caught.value is error
    assert log == ["enter", "exit"]


# 6
async def test_commit_happens_before_done_FR_3_3_02() -> None:
    msg = _message()
    pipeline = FakePipeline(
        [
            AnswerStarted(msg.id, None),
            AnswerToken("Employees "),
            AnswerToken("get 14 days."),
            AnswerDone(msg),
        ]
    )
    service, log = _service(pipeline)
    events = await _collect(service, log)
    assert [type(e) for e in events] == [StreamMeta, StreamToken, StreamToken, StreamDone]
    assert log == ["enter", "commit", "exit", "done"]
    assert isinstance(events[-1], StreamDone)
    assert events[-1].message == msg


# 7 (EV-12)
async def test_app_error_mid_stream_keeps_partial_then_error_behaviour_3() -> None:
    pipeline = FakePipeline(
        [AnswerStarted(uuid.uuid4(), None), AnswerToken("a"), UpstreamUnavailableError()]
    )
    service, log = _service(pipeline)
    stream = await service.start(SCOPE, CHAT_ID, "question")
    events = [e async for e in stream]
    assert [type(e) for e in events] == [StreamMeta, StreamToken, StreamError]
    assert isinstance(events[-1], StreamError)
    assert (events[-1].code, events[-1].message) == ("upstream_unavailable", UPSTREAM_MESSAGE)
    assert log == ["enter", "record", "commit", "exit"]
    assert pipeline.records[0]["content"] == "a"
    assert [e async for e in stream] == []


# 8 (EV-12)
async def test_unexpected_error_gives_internal_error_behaviour_3() -> None:
    pipeline = FakePipeline([AnswerStarted(uuid.uuid4(), None), RuntimeError("boom secret text")])
    service, log = _service(pipeline)
    events = await _collect(service)
    assert [e.event for e in events] == ["meta", "error"]
    last = events[-1]
    assert isinstance(last, StreamError)
    assert (last.code, last.message) == ("internal_error", GENERIC_500_MESSAGE)
    assert all("boom secret text" not in e.model_dump_json() for e in events)
    assert log == ["enter", "record", "commit", "exit"]
    assert pipeline.records[0]["content"] == ""


# 9 (EV-10)
async def test_commit_failure_gives_error_not_done_FR_3_3_02() -> None:
    msg = _message()
    pipeline = FakePipeline([AnswerStarted(msg.id, None), AnswerToken("a"), AnswerDone(msg)])
    service, _ = _service(pipeline, commit_error=RuntimeError("db down"))
    events = await _collect(service)
    assert isinstance(events[-1], StreamError)
    assert events[-1].code == "internal_error"
    assert not any(isinstance(e, StreamDone) for e in events)


# 10
async def test_event_mapping_FR_3_3_01() -> None:
    msg = _message()
    x = uuid.uuid4()
    pipeline = FakePipeline(
        [
            AnswerStarted(x, "standalone q"),
            AnswerToken("A"),
            AnswerToken("B"),
            AnswerDone(msg),
        ]
    )
    service, _ = _service(pipeline)
    assert await _collect(service) == [
        StreamMeta(message_id=x, rewritten_query="standalone q"),
        StreamToken(text="A"),
        StreamToken(text="B"),
        StreamDone(message=msg),
    ]
    not_found = _message("I couldn't find this in the company documents.", "not_found")
    service, _ = _service(FakePipeline([AnswerDone(not_found)]))
    assert await _collect(service) == [StreamDone(message=not_found)]


# 11
async def test_request_id_captured_at_start() -> None:
    pipeline = FakePipeline([AnswerDone(_message())])
    service, _ = _service(pipeline)
    token = request_id_var.set("rid-11")
    try:
        stream = await service.start(SCOPE, CHAT_ID, "question")
    finally:
        request_id_var.reset(token)
    _ = [e async for e in stream]
    assert pipeline.request_ids == ["rid-11"]


# 12
async def test_missing_answer_done_is_an_error() -> None:
    pipeline = FakePipeline([AnswerStarted(uuid.uuid4(), None), AnswerToken("a")])
    service, log = _service(pipeline)
    events = await _collect(service)
    assert isinstance(events[-1], StreamError)
    assert events[-1].code == "internal_error"
    assert not any(isinstance(e, StreamDone) for e in events)
    assert log == ["enter", "record", "commit", "exit"]
    assert pipeline.records[0]["content"] == "a"
