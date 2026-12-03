import asyncio
import io
import json
import logging
import re
from collections.abc import AsyncIterator, MutableMapping
from typing import Any

import httpx
import pytest

from app.core.logging import JsonFormatter, configure_logging, get_request_id
from app.core.middleware import RequestIdMiddleware
from app.main import create_app

HEX32 = re.compile(r"^[0-9a-f]{32}$")


def _access(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "app.request"]


def _fmt(rec: logging.LogRecord) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(JsonFormatter().format(rec))
    return parsed


@pytest.fixture
async def tclient(caplog: pytest.LogCaptureFixture) -> AsyncIterator[httpx.AsyncClient]:
    caplog.set_level(logging.INFO)
    app = create_app()

    @app.get("/api/v1/_t/log")
    async def _log() -> dict[str, bool]:
        logging.getLogger("t.inside").info("inside")
        return {"ok": True}

    @app.get("/api/v1/_t/slow/{n}")
    async def _slow(n: int) -> dict[str, int]:
        await asyncio.sleep(0.01)
        logging.getLogger("t.inside").info("slow", extra={"n": n})
        return {"n": n}

    @app.get("/api/v1/_t/boom")
    async def _boom() -> None:
        raise RuntimeError("boom")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_response_has_generated_request_id(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/ping")
    assert r.status_code == 200
    assert HEX32.match(r.headers["X-Request-ID"])


async def test_each_request_gets_a_new_id(client: httpx.AsyncClient) -> None:
    a = await client.get("/api/v1/ping")
    b = await client.get("/api/v1/ping")
    assert a.headers["X-Request-ID"] != b.headers["X-Request-ID"]


async def test_sent_request_id_is_echoed(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/ping", headers={"X-Request-ID": "abc-123.DEF_9"})
    assert r.headers["X-Request-ID"] == "abc-123.DEF_9"


@pytest.mark.parametrize("bad", ["has space", "a" * 129, "", "semi;colon"])
async def test_invalid_sent_request_id_is_replaced(client: httpx.AsyncClient, bad: str) -> None:
    r = await client.get("/api/v1/ping", headers={"X-Request-ID": bad})
    assert r.headers["X-Request-ID"] != bad
    assert HEX32.match(r.headers["X-Request-ID"])


async def test_404_response_still_has_request_id(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/does-not-exist")
    assert r.status_code == 404
    assert "X-Request-ID" in r.headers


async def test_access_log_line_has_method_path_status_latency_and_id(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.request")
    await client.get("/api/v1/ping", headers={"X-Request-ID": "trace-1"})
    recs = _access(caplog)
    assert len(recs) == 1
    p = _fmt(recs[0])
    assert p["method"] == "GET"
    assert p["path"] == "/api/v1/ping"
    assert p["status"] == 200
    assert isinstance(p["latency_ms"], int | float) and p["latency_ms"] >= 0
    assert p["request_id"] == "trace-1"


async def test_query_string_never_logged(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.request")
    await client.get("/api/v1/ping?token=s3cr3t-value&invite=INV999")
    recs = _access(caplog)
    assert _fmt(recs[0])["path"] == "/api/v1/ping"
    for rec in caplog.records:
        if rec.name == "httpx":  # the test client logs its own URL, not the app
            continue
        out = JsonFormatter().format(rec)
        assert "s3cr3t-value" not in out
        assert "INV999" not in out


async def test_logs_inside_endpoint_carry_request_id(
    tclient: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    await tclient.get("/api/v1/_t/log", headers={"X-Request-ID": "inner-1"})
    recs = [r for r in caplog.records if r.name == "t.inside"]
    assert len(recs) == 1
    assert _fmt(recs[0])["request_id"] == "inner-1"


async def test_concurrent_requests_keep_their_own_ids(
    tclient: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    r1, r2 = await asyncio.gather(
        tclient.get("/api/v1/_t/slow/1", headers={"X-Request-ID": "c-1"}),
        tclient.get("/api/v1/_t/slow/2", headers={"X-Request-ID": "c-2"}),
    )
    assert r1.headers["X-Request-ID"] == "c-1"
    assert r2.headers["X-Request-ID"] == "c-2"
    recs = [_fmt(r) for r in caplog.records if r.name == "t.inside"]
    assert len(recs) == 2
    assert {(p["n"], p["request_id"]) for p in recs} == {(1, "c-1"), (2, "c-2")}


async def test_unhandled_exception_logs_500_with_id(
    tclient: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    r = await tclient.get("/api/v1/_t/boom", headers={"X-Request-ID": "err-1"})
    assert r.status_code == 500
    recs = [x for x in _access(caplog) if x.levelno == logging.ERROR]
    assert len(recs) == 1
    p = _fmt(recs[0])
    assert p["status"] == 500
    assert p["request_id"] == "err-1"
    assert "RuntimeError" in p["exception"]


async def test_request_id_context_reset_after_request(client: httpx.AsyncClient) -> None:
    await client.get("/api/v1/ping")
    assert get_request_id() is None


async def test_stdout_lines_are_valid_json_with_request_id() -> None:
    app = create_app()
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        await c.get("/api/v1/ping", headers={"X-Request-ID": "out-1"})
    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    parsed = [json.loads(ln) for ln in lines]
    assert any(p["request_id"] == "out-1" and p["path"] == "/api/v1/ping" for p in parsed)


async def test_non_http_scope_passes_through(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    seen: list[MutableMapping[str, Any]] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope)

    scope: MutableMapping[str, Any] = {"type": "lifespan"}
    await RequestIdMiddleware(inner)(scope, None, None)  # type: ignore[arg-type,assignment]
    assert len(seen) == 1
    assert seen[0] is scope
    assert _access(caplog) == []
