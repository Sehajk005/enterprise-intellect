"""Spec 2.1.3 tests 5-19: the Pinecone adapter, against a loopback stub HTTP server.

No test here reaches the network: the SDK is pointed at an ``asyncio.start_server`` on 127.0.0.1.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from pinecone import (
    ApiError,
    AsyncPinecone,
    ForbiddenError,
    NotFoundError,
    PineconeConnectionError,
    PineconeTimeoutError,
    PineconeValueError,
    RateLimitError,
    RetryConfig,
    ServiceError,
    UnauthorizedError,
)

from app.core.config import get_settings
from app.core.errors import UpstreamUnavailableError
from app.providers import get_vector_index
from app.providers.pinecone_vectors import PineconeVectorIndex, is_retryable_pinecone_error
from app.providers.vectors import IndexMatch, IndexRecord, IndexStats, VectorIndex

INDEX_NAME = "enterprise-intellect"


@dataclass
class Req:
    method: str
    path: str
    query: dict[str, str]
    body: Any


@dataclass
class Reply:
    status: int = 200
    body: Any = None
    hang: bool = False


_DEFAULTS: dict[tuple[str, str], Any] = {
    ("POST", "/describe_index_stats"): {
        "dimension": 3072,
        "totalVectorCount": 7,
        "namespaces": {},
        "indexFullness": 0.0,
    },
    ("POST", "/query"): {"matches": [], "namespace": ""},
    ("POST", "/vectors/upsert"): {"upsertedCount": 1},
    ("POST", "/vectors/delete"): {},
    ("GET", "/vectors/list"): {"vectors": [], "namespace": ""},
}

_REASONS = {200: "OK", 400: "Bad Request", 404: "Not Found", 429: "Too Many Requests"}


def _error(status: int, message: str = "stub error") -> Reply:
    return Reply(status, {"error": {"code": "STUB", "message": message}, "status": status})


@dataclass
class StubServer:
    requests: list[Req] = field(default_factory=list)
    _scripts: dict[tuple[str, str], list[Reply]] = field(default_factory=dict)
    _writers: list[asyncio.StreamWriter] = field(default_factory=list)
    _server: asyncio.Server | None = None
    port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for w in self._writers:
            w.close()
        if self._server is not None:
            self._server.close()

    def script(self, method: str, path: str, *replies: Reply) -> None:
        self._scripts[(method, path)] = list(replies)

    def reqs(self, method: str, path: str) -> list[Req]:
        return [r for r in self.requests if r.method == method and r.path == path]

    def _next_reply(self, key: tuple[str, str]) -> Reply:
        queue = self._scripts.get(key)
        if queue:
            return queue.pop(0) if len(queue) > 1 else queue[0]
        return Reply(200, _DEFAULTS.get(key, {}))

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.append(writer)
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            headers = {
                k.lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)
            }
            raw = await reader.readexactly(int(headers.get("content-length", "0")))
            parts = urlsplit(target)
            self.requests.append(
                Req(
                    method,
                    parts.path,
                    dict(parse_qsl(parts.query)),
                    json.loads(raw) if raw else None,
                )
            )
            reply = self._next_reply((method, parts.path))
            if reply.hang:
                await asyncio.sleep(30)
                return
            payload = json.dumps(reply.body if reply.body is not None else {}).encode()
            writer.write(
                f"HTTP/1.1 {reply.status} {_REASONS.get(reply.status, 'Error')}\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n"
                f"Connection: close\r\n\r\n".encode()
                + payload
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()


@pytest.fixture
async def stub() -> AsyncIterator[StubServer]:
    server = StubServer()
    await server.start()
    try:
        yield server
    finally:
        await server.stop()


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.calls.append(delay)


@pytest.fixture
def sleeps() -> Sleeps:
    return Sleeps()


def _client(stub: StubServer, api_key: str = "test-pinecone-key") -> AsyncPinecone:
    return AsyncPinecone(api_key=api_key, host=stub.url, retry_config=RetryConfig(max_retries=0))


@pytest.fixture
async def make_index(stub: StubServer, sleeps: Sleeps) -> AsyncIterator[Any]:
    made: list[PineconeVectorIndex] = []

    def factory(
        *, timeout_s: float = 10.0, index_host: str | None = "", api_key: str = "test-pinecone-key"
    ) -> PineconeVectorIndex:
        index = PineconeVectorIndex(
            _client(stub, api_key),
            index_name=INDEX_NAME,
            index_host=stub.url if index_host == "" else index_host,
            timeout_s=timeout_s,
            sleep=sleeps,
        )
        made.append(index)
        return index

    yield factory
    for index in made:
        await index.aclose()


def _records(n: int, **meta: Any) -> list[IndexRecord]:
    return [
        IndexRecord(
            id=f"d1#{i}", values=[0.1 * (i + 1), 0.2, 0.3], metadata={"chunk_index": i, **meta}
        )
        for i in range(n)
    ]


def _err_503() -> Reply:
    return _error(503)


# 5
@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (ApiError("x", 500), True),
        (ServiceError("x", 503), True),
        (RateLimitError("x", 429), True),
        (ApiError("x", 408), True),
        (PineconeTimeoutError("x"), True),
        (httpx.ReadTimeout("x"), True),
        (TimeoutError(), True),
        (ApiError("x", 400), False),
        (UnauthorizedError("x", 401), False),
        (ForbiddenError("x", 403), False),
        (NotFoundError("x", 404), False),
        (ApiError("x", 422), False),
        (PineconeConnectionError("x"), False),
        (PineconeValueError("x"), False),
        (ValueError(), False),
    ],
)
def test_is_retryable_pinecone_error_classification(exc: BaseException, expected: bool) -> None:
    assert is_retryable_pinecone_error(exc) is expected


# 6
@pytest.mark.usefixtures("use_live_providers")
async def test_factory_returns_pinecone_index_without_io(stub: StubServer) -> None:
    index = get_vector_index(get_settings())
    assert isinstance(index, PineconeVectorIndex)
    assert isinstance(index, VectorIndex)
    assert index._client._config.retry_config.max_retries == 0  # type: ignore[attr-defined]
    await index.aclose()

    built = PineconeVectorIndex.from_settings(
        get_settings(), client=_client(stub), index_host=stub.url
    )
    assert stub.requests == []
    await built.aclose()


# 7
async def test_index_host_resolved_lazily_once(stub: StubServer, make_index: Any) -> None:
    description = {
        "name": INDEX_NAME,
        "host": stub.url,
        "schema": {"fields": {"v": {"type": "dense_vector", "dimension": 3, "metric": "cosine"}}},
        "status": {"ready": True, "state": "Ready"},
        "deployment": {"deployment_type": "managed", "cloud": "aws", "region": "us-east-1"},
        "deletion_protection": "disabled",
    }
    stub._scripts[("GET", f"/indexes/{INDEX_NAME}")] = [Reply(200, description)]
    index = make_index(index_host=None)
    await asyncio.gather(
        index.query("ns", [0.1, 0.2, 0.3], 1), index.query("ns", [0.1, 0.2, 0.3], 1)
    )
    assert len(stub.reqs("GET", f"/indexes/{INDEX_NAME}")) == 1
    assert len(stub.reqs("POST", "/query")) == 2


async def test_index_host_lookup_is_retried_like_other_calls(
    stub: StubServer, sleeps: Sleeps, make_index: Any
) -> None:
    description = {
        "name": INDEX_NAME,
        "host": stub.url,
        "schema": {"fields": {"v": {"type": "dense_vector", "dimension": 3, "metric": "cosine"}}},
        "status": {"ready": True, "state": "Ready"},
        "deployment": {"deployment_type": "managed", "cloud": "aws", "region": "us-east-1"},
        "deletion_protection": "disabled",
    }
    path = f"/indexes/{INDEX_NAME}"
    stub.script("GET", path, _err_503(), _err_503(), Reply(200, description))
    index = make_index(index_host=None)
    assert await index.query("ns", [0.1, 0.2, 0.3], 1) == []
    assert len(stub.reqs("GET", path)) == 3
    assert len(sleeps.calls) == 2

    failing = make_index(index_host=None)
    stub.script("GET", path, _err_503())
    with pytest.raises(UpstreamUnavailableError):
        await failing.query("ns", [0.1, 0.2, 0.3], 1)


# 8
async def test_upsert_batches_requests_to_the_given_namespace_FR_2_1_05(
    stub: StubServer, make_index: Any
) -> None:
    index = make_index()
    records = _records(45, text="hello", filename="a.pdf")
    await index.upsert("ns-a", records)
    sent = stub.reqs("POST", "/vectors/upsert")
    assert [len(r.body["vectors"]) for r in sent] == [20, 20, 5]
    assert all(r.body["namespace"] == "ns-a" for r in sent)
    flat = [v for r in sent for v in r.body["vectors"]]
    assert [v["id"] for v in flat] == [r.id for r in records]
    assert flat[3]["values"] == pytest.approx(list(records[3].values))
    assert flat[3]["metadata"] == dict(records[3].metadata)

    await index.upsert("ns-a", [])
    assert len(stub.reqs("POST", "/vectors/upsert")) == 3


# 9
async def test_query_sends_namespace_filter_and_parses_matches_FR_2_1_05(
    stub: StubServer, make_index: Any
) -> None:
    stub.script(
        "POST",
        "/query",
        Reply(
            200,
            {
                "matches": [
                    {"id": "d1#0", "score": 0.9, "metadata": {"text": "t", "page": 2}},
                    {"id": "d1#1", "score": 0.5},
                ],
                "namespace": "ns-a",
            },
        ),
    )
    index = make_index()
    flt = {"doc_id": {"$eq": "d1"}}
    got = await index.query("ns-a", [0.1, 0.2, 0.3], 7, flt)
    body = stub.reqs("POST", "/query")[0].body
    assert body["namespace"] == "ns-a"
    assert body["topK"] == 7
    assert body["vector"] == pytest.approx([0.1, 0.2, 0.3])
    assert body["includeMetadata"] is True
    assert body["includeValues"] is False
    assert body["filter"] == flt
    assert got == [
        IndexMatch("d1#0", pytest.approx(0.9), {"text": "t", "page": 2}),  # type: ignore[arg-type]
        IndexMatch("d1#1", pytest.approx(0.5), {}),  # type: ignore[arg-type]
    ]


# 10
async def test_delete_by_prefix_lists_every_page_then_deletes_FR_2_1_05(
    stub: StubServer, make_index: Any
) -> None:
    stub.script(
        "GET",
        "/vectors/list",
        Reply(
            200,
            {
                "vectors": [{"id": "d1#0"}, {"id": "d1#1"}],
                "pagination": {"next": "t1"},
                "namespace": "ns",
            },
        ),
        Reply(200, {"vectors": [{"id": "d1#2"}], "namespace": "ns"}),
    )
    index = make_index()
    assert await index.delete_by_prefix("ns", "d1#") == 3
    listed = stub.reqs("GET", "/vectors/list")
    assert len(listed) == 2
    assert all(r.query["prefix"] == "d1#" and r.query["namespace"] == "ns" for r in listed)
    assert "paginationToken" not in listed[0].query
    assert listed[1].query["paginationToken"] == "t1"
    deleted = stub.reqs("POST", "/vectors/delete")
    assert len(deleted) == 1
    assert deleted[0].body["ids"] == ["d1#0", "d1#1", "d1#2"]
    assert deleted[0].body["namespace"] == "ns"


# 11
async def test_delete_by_prefix_nothing_to_delete_returns_zero(
    stub: StubServer, make_index: Any
) -> None:
    index = make_index()
    assert await index.delete_by_prefix("ns", "d1#") == 0  # A: empty list
    assert stub.reqs("POST", "/vectors/delete") == []

    stub.script("GET", "/vectors/list", _error(404, "namespace not found"))
    assert await index.delete_by_prefix("ns", "d1#") == 0  # B: 404
    assert stub.reqs("POST", "/vectors/delete") == []


# 12
async def test_delete_by_prefix_rejects_empty_prefix_without_request(
    stub: StubServer, make_index: Any
) -> None:
    index = make_index()
    with pytest.raises(ValueError):
        await index.delete_by_prefix("ns", "")
    assert stub.requests == []


# 13
async def test_pinecone_503_then_success_retries_exactly_once(
    stub: StubServer, sleeps: Sleeps, make_index: Any
) -> None:
    stub.script("POST", "/query", _err_503(), Reply(200, {"matches": [], "namespace": "ns"}))
    index = make_index()
    assert await index.query("ns", [0.1, 0.2, 0.3], 1) == []
    assert len(stub.reqs("POST", "/query")) == 2  # the SDK's own retries are off
    assert len(sleeps.calls) == 1


# 14
async def test_pinecone_gives_up_after_3_attempts_with_upstream_unavailable(
    stub: StubServer, make_index: Any
) -> None:
    stub.script("POST", "/query", _err_503())
    index = make_index()
    with pytest.raises(UpstreamUnavailableError) as info:
        await index.query("ns", [0.1, 0.2, 0.3], 1)
    assert info.value.code == "upstream_unavailable"
    assert info.value.status_code == 503
    assert info.value.message == "The assistant is temporarily unavailable, please try again."
    assert len(stub.reqs("POST", "/query")) == 3


# 15
async def test_pinecone_429_then_success_is_retried(stub: StubServer, make_index: Any) -> None:
    stub.script("POST", "/query", _error(429), Reply(200, {"matches": [], "namespace": "ns"}))
    index = make_index()
    assert await index.query("ns", [0.1, 0.2, 0.3], 1) == []
    assert len(stub.reqs("POST", "/query")) == 2


# 16
async def test_pinecone_400_is_not_retried(
    stub: StubServer, sleeps: Sleeps, make_index: Any
) -> None:
    stub.script("POST", "/vectors/upsert", _error(400, "bad vector"))
    index = make_index()
    with pytest.raises(ApiError) as info:
        await index.upsert("ns", _records(1))
    assert info.value.status_code == 400
    assert len(stub.reqs("POST", "/vectors/upsert")) == 1
    assert sleeps.calls == []


# 17
async def test_pinecone_call_times_out_each_attempt_and_gives_up(
    stub: StubServer, make_index: Any
) -> None:
    index = make_index(timeout_s=0.2)
    await index.describe_index_stats()  # warm up the lazy HTTP client, outside the timed path
    stub.script("POST", "/query", Reply(hang=True))
    async with asyncio.timeout(5):
        with pytest.raises(UpstreamUnavailableError):
            await index.query("ns", [0.1, 0.2, 0.3], 1)
    assert len(stub.reqs("POST", "/query")) == 3


# 18
async def test_describe_index_stats_is_a_single_attempt_FR_2_1_06(
    stub: StubServer, sleeps: Sleeps, make_index: Any
) -> None:
    index = make_index()
    assert await index.describe_index_stats() == IndexStats(dimension=3072, total_vector_count=7)

    stub.script("POST", "/describe_index_stats", _err_503())
    before = len(stub.reqs("POST", "/describe_index_stats"))
    with pytest.raises(Exception):  # noqa: B017
        await index.describe_index_stats()
    assert len(stub.reqs("POST", "/describe_index_stats")) - before == 1
    assert sleeps.calls == []


# 19
async def test_vector_calls_never_log_text_values_or_api_key(
    stub: StubServer, make_index: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    stub.script("POST", "/vectors/upsert", _err_503(), Reply(200, {"upsertedCount": 1}))
    index = make_index(api_key="pc-key-MARKER")
    await index.upsert("ns-log", _records(1, text="CHUNK-TEXT-MARKER"))
    for record in caplog.records:
        blob = record.getMessage() + " " + " ".join(f"{k}={v!r}" for k, v in vars(record).items())
        assert "CHUNK-TEXT-MARKER" not in blob
        assert "pc-key-MARKER" not in blob
    calls = [r for r in caplog.records if r.getMessage() == "vector call"]
    assert calls
    record = calls[-1]
    for attr in ("operation", "namespace", "count", "latency_ms"):
        assert hasattr(record, attr)
    assert record.namespace == "ns-log"  # type: ignore[attr-defined]
    retries = [r for r in caplog.records if r.name == "app.providers.retry" and r.levelno == 30]
    assert retries
    assert retries[0].operation == "pinecone_upsert"  # type: ignore[attr-defined]
