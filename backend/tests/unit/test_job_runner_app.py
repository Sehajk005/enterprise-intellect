"""App-level tests for 2.1.4 (no DB): ordering after the response, failure isolation."""

import asyncio
import io
import json
import logging
import uuid
from typing import Any

import httpx
from fastapi import FastAPI

from app.core.deps import JobRunnerDep
from app.core.errors import ConflictError
from app.core.logging import configure_logging
from app.main import create_app
from app.providers.jobs import JobContext

FIXED_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")


def build_app(events: list[tuple[Any, ...]]) -> FastAPI:
    app = create_app()
    test_logger = logging.getLogger("tests.job_inside")

    async def record(ctx: JobContext, job_id: uuid.UUID) -> None:
        events.append(("job", job_id))

    async def ordered(ctx: JobContext, job_id: uuid.UUID) -> None:
        assert ("body", False) in events
        events.append(("job", job_id))

    async def boom(ctx: JobContext, *ids: uuid.UUID) -> None:
        raise RuntimeError("boom")

    async def inside(ctx: JobContext, *ids: uuid.UUID) -> None:
        await asyncio.sleep(0.01)
        test_logger.info("inside job")

    @app.post("/api/v1/_t/jobs/ok", status_code=202)
    async def ok(jobs: JobRunnerDep) -> dict[str, bool]:
        jobs.enqueue(ordered, FIXED_ID)
        return {"queued": True}

    @app.post("/api/v1/_t/jobs/boom", status_code=202)
    async def boom_route(jobs: JobRunnerDep) -> dict[str, bool]:
        jobs.enqueue(boom, FIXED_ID)
        return {"queued": True}

    @app.post("/api/v1/_t/jobs/then-fail")
    async def then_fail(jobs: JobRunnerDep) -> None:
        jobs.enqueue(record, FIXED_ID)
        raise ConflictError()

    @app.post("/api/v1/_t/jobs/inside", status_code=202)
    async def inside_route(jobs: JobRunnerDep) -> dict[str, bool]:
        jobs.enqueue(inside)
        return {"queued": True}

    return app


def parse(buf: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(x) for x in buf.getvalue().splitlines() if x.strip()]


async def test_AC_2_1_04_enqueued_job_runs_after_response_is_sent():
    events: list[tuple[Any, ...]] = []
    app = build_app(events)
    headers: list[tuple[bytes, bytes]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            events.append(("start", message["status"]))
            headers.extend(message["headers"])
        elif message["type"] == "http.response.body":
            events.append(("body", message.get("more_body", False)))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/_t/jobs/ok",
        "raw_path": b"/api/v1/_t/jobs/ok",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"x-request-id", b"rid-order-1"), (b"host", b"test")],
        "client": ("127.0.0.1", 1234),
        "server": ("test", 80),
        "state": {},
        "app": app,
    }
    await app(scope, receive, send)
    assert events == [("start", 202), ("body", False), ("job", FIXED_ID)]
    assert dict(headers)[b"x-request-id"] == b"rid-order-1"


async def test_AC_2_1_04_job_exception_logged_with_request_id_and_app_keeps_serving():
    app = build_app([])
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/_t/jobs/boom", headers={"X-Request-ID": "rid-job-boom"})
        assert r.status_code == 202
        r2 = await c.get("/api/v1/ping")
        assert r2.status_code == 200
    recs = parse(buf)
    failed = [x for x in recs if x["message"] == "job failed"]
    assert len(failed) == 1
    assert failed[0]["request_id"] == "rid-job-boom"
    assert "RuntimeError" in failed[0]["exception"]
    assert not [x for x in recs if x["message"] == "request failed"]
    mine = [x for x in recs if x.get("request_id") == "rid-job-boom"]
    assert not [x for x in mine if x.get("status") == 500]
    completed = [x for x in mine if x["message"] == "request completed"]
    assert completed and all(x.get("status") == 202 for x in completed)


async def test_job_not_run_when_route_fails_after_enqueue():
    events: list[tuple[Any, ...]] = []
    app = build_app(events)
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/_t/jobs/then-fail")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"
    assert events == []
    assert not [x for x in parse(buf) if x["message"] == "job started"]


async def test_logs_inside_job_carry_enqueuing_request_id():
    app = build_app([])
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/_t/jobs/inside", headers={"X-Request-ID": "rid-inside-1"})
        assert r.status_code == 202
        a, b = await asyncio.gather(
            c.post("/api/v1/_t/jobs/inside", headers={"X-Request-ID": "rid-inside-a"}),
            c.post("/api/v1/_t/jobs/inside", headers={"X-Request-ID": "rid-inside-b"}),
        )
        assert a.status_code == b.status_code == 202
    inside = [x["request_id"] for x in parse(buf) if x["message"] == "inside job"]
    assert sorted(inside) == ["rid-inside-1", "rid-inside-a", "rid-inside-b"]
