"""Spec 1.1.5: health route, service and schema (no Postgres needed)."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
import pytest
from pydantic import ValidationError
from starlette.requests import Request

import app.services.health as health_module
from app.api.v1.health import get_health_service
from app.core import config
from app.core.logging import JsonFormatter
from app.main import create_app
from app.providers.pinecone_vectors import PineconeVectorIndex
from app.schemas.health import HealthOut
from app.services.health import HealthService
from tests.fakes.vector_index import InMemoryVectorIndex

Probe = Callable[[], Awaitable[None]]


async def ok_probe() -> None:
    return None


def failing_probe(exc: BaseException) -> Probe:
    async def probe() -> None:
        raise exc

    return probe


async def slow_probe() -> None:
    await asyncio.sleep(10)


@asynccontextmanager
async def _client_for(app) -> AsyncIterator[httpx.AsyncClient]:  # type: ignore[no-untyped-def]
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
    finally:
        await app.state.db_engine.dispose()


@asynccontextmanager
async def override_app(
    probe: Probe, vector_probe: Probe = ok_probe
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()
    app.dependency_overrides[get_health_service] = lambda: HealthService(
        db_probe=probe, vector_probe=vector_probe
    )
    async with _client_for(app) as c:
        yield c


@asynccontextmanager
async def url_app(monkeypatch: pytest.MonkeyPatch, url: str) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("DATABASE_URL", url)
    config.get_settings.cache_clear()
    app = create_app()
    app.state.vector_index = InMemoryVectorIndex()  # never reach the real Pinecone
    async with _client_for(app) as c:
        yield c


def _health_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "app.health"]


def test_health_out_serializes_only_component_fields() -> None:
    ok = HealthOut(postgres="ok", pinecone="ok")
    assert ok.model_dump() == {"postgres": "ok", "pinecone": "ok"}
    assert HealthOut(postgres="error", pinecone="ok").model_dump() == {
        "postgres": "error",
        "pinecone": "ok",
    }
    assert ok.healthy is True
    assert HealthOut(postgres="error", pinecone="ok").healthy is False


def test_health_out_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError):
        HealthOut(postgres="down", pinecone="ok")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        HealthOut(postgres="ok", pinecone="down")  # type: ignore[arg-type]


async def test_service_reports_ok_when_probe_succeeds() -> None:
    result = await HealthService(db_probe=ok_probe, vector_probe=ok_probe).check()
    assert result == HealthOut(postgres="ok", pinecone="ok")


async def test_service_reports_error_when_probe_raises() -> None:
    service = HealthService(db_probe=failing_probe(ConnectionRefusedError()), vector_probe=ok_probe)
    result = await service.check()
    assert result == HealthOut(postgres="error", pinecone="ok")
    assert result.healthy is False


async def test_service_times_out_slow_probe(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="app.health")
    start = time.monotonic()
    result = await HealthService(db_probe=slow_probe, vector_probe=ok_probe, timeout_s=0.05).check()
    assert result.postgres == "error"
    assert time.monotonic() - start < 1
    records = _health_records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].error_type == "TimeoutError"  # type: ignore[attr-defined]


async def test_service_default_timeout_reads_module_constant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert health_module.PROBE_TIMEOUT_SECONDS == 3.0
    monkeypatch.setattr(health_module, "PROBE_TIMEOUT_SECONDS", 0.05)
    start = time.monotonic()
    result = await HealthService(db_probe=slow_probe, vector_probe=ok_probe).check()
    assert result.postgres == "error"
    assert time.monotonic() - start < 1


async def test_service_failure_log_has_no_exception_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="app.health")
    probe = failing_probe(RuntimeError("password=hunter2 host=db.internal"))
    await HealthService(db_probe=probe, vector_probe=ok_probe).check()
    records = _health_records(caplog)
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == "health check failed"
    assert record.component == "postgres"  # type: ignore[attr-defined]
    assert record.error_type == "RuntimeError"  # type: ignore[attr-defined]
    assert record.exc_info is None
    formatted = JsonFormatter().format(record)
    for secret in ("hunter2", "db.internal"):
        assert secret not in caplog.text
        assert secret not in formatted


async def test_service_does_not_swallow_cancellation() -> None:
    with pytest.raises(asyncio.CancelledError):
        await HealthService(
            db_probe=failing_probe(asyncio.CancelledError()), vector_probe=ok_probe
        ).check()


async def test_route_returns_200_when_healthy() -> None:
    async with override_app(ok_probe) as c:
        r = await c.get("/api/v1/health", headers={"X-Request-ID": "h-ok"})
    assert r.status_code == 200
    assert r.json() == {"postgres": "ok", "pinecone": "ok"}
    assert r.headers["X-Request-ID"] == "h-ok"


async def test_route_returns_503_naming_postgres_when_probe_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    async with override_app(failing_probe(OSError("boom"))) as c:
        r = await c.get("/api/v1/health", headers={"X-Request-ID": "h-bad"})
    assert r.status_code == 503
    assert r.json() == {"postgres": "error", "pinecone": "ok"}
    assert "boom" not in r.text
    assert r.headers["X-Request-ID"] == "h-bad"
    req = [x for x in caplog.records if x.name == "app.request"]
    assert not [x for x in req if x.getMessage() == "request failed"]
    completed = [x for x in req if x.getMessage() == "request completed"]
    assert len(completed) == 1
    assert completed[0].status == 503  # type: ignore[attr-defined]


async def test_health_503_when_db_url_points_at_closed_port(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    # pragma: allowlist nextline secret
    url = "postgresql+asyncpg://u:sekret-pw-123@127.0.0.1:1/nope"
    async with url_app(monkeypatch, url) as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 503
    assert r.json() == {"postgres": "error", "pinecone": "ok"}
    assert "sekret-pw-123" not in r.text
    assert "sekret-pw-123" not in caplog.text
    records = _health_records(caplog)
    assert any(
        x.levelno == logging.WARNING and x.component == "postgres"  # type: ignore[attr-defined]
        for x in records
    )


async def test_health_503_when_db_host_hangs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    writers: list[asyncio.StreamWriter] = []

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        await asyncio.sleep(30)

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(health_module, "PROBE_TIMEOUT_SECONDS", 0.5)
    try:
        async with url_app(monkeypatch, f"postgresql+asyncpg://u:p@127.0.0.1:{port}/x") as c:
            start = time.monotonic()
            r = await c.get("/api/v1/health")
            elapsed = time.monotonic() - start
    finally:
        for w in writers:
            w.close()
        server.close()
    assert r.status_code == 503
    assert r.json() == {"postgres": "error", "pinecone": "ok"}
    assert elapsed < 2.5
    records = _health_records(caplog)
    assert records
    assert records[-1].error_type == "TimeoutError"  # type: ignore[attr-defined]


async def test_post_health_uses_existing_405_shape() -> None:
    async with override_app(ok_probe) as c:
        r = await c.post("/api/v1/health")
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "method_not_allowed"


# 23
def test_health_out_has_postgres_and_pinecone_FR_2_1_06() -> None:
    assert set(HealthOut(postgres="ok", pinecone="ok").model_dump()) == {"postgres", "pinecone"}
    assert HealthOut(postgres="ok", pinecone="error").healthy is False
    assert HealthOut(postgres="error", pinecone="ok").healthy is False
    assert HealthOut(postgres="error", pinecone="error").healthy is False


# 24
async def test_service_reports_pinecone_error_when_vector_probe_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    probe = failing_probe(RuntimeError("api_key=pc-secret-123"))
    result = await HealthService(db_probe=ok_probe, vector_probe=probe).check()
    assert result == HealthOut(postgres="ok", pinecone="error")
    records = _health_records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].component == "pinecone"  # type: ignore[attr-defined]
    assert records[0].error_type == "RuntimeError"  # type: ignore[attr-defined]
    assert "pc-secret-123" not in caplog.text
    assert "pc-secret-123" not in JsonFormatter().format(records[0])


# 25
async def test_route_returns_503_naming_pinecone_FR_2_1_06() -> None:
    async with override_app(ok_probe, failing_probe(OSError("boom"))) as c:
        r = await c.get("/api/v1/health", headers={"X-Request-ID": "h-pc"})
    assert r.status_code == 503
    assert r.json() == {"postgres": "ok", "pinecone": "error"}
    assert "boom" not in r.text
    assert r.headers["X-Request-ID"] == "h-pc"


# 26
async def test_probes_run_concurrently() -> None:
    start = time.monotonic()
    result = await HealthService(
        db_probe=slow_probe, vector_probe=slow_probe, timeout_s=0.2
    ).check()
    assert result == HealthOut(postgres="error", pinecone="error")
    assert time.monotonic() - start < 0.35


# 27
@pytest.mark.usefixtures("use_live_providers")
async def test_get_health_service_wires_vector_index_describe_stats_FR_2_1_06() -> None:
    app = create_app()
    try:
        assert isinstance(app.state.vector_index, PineconeVectorIndex)
        fake = InMemoryVectorIndex()
        app.state.vector_index = fake
        request = Request({"type": "http", "app": app, "headers": [], "method": "GET"})
        service = get_health_service(request)
        await service._vector_probe()  # type: ignore[attr-defined]
        assert [c.op for c in fake.calls] == ["describe_index_stats"]
    finally:
        await app.state.db_engine.dispose()


# 28
async def test_lifespan_closes_vector_index() -> None:
    app = create_app()
    fake = InMemoryVectorIndex()
    app.state.vector_index = fake
    async with app.router.lifespan_context(app):
        assert fake.closed == 0
    assert fake.closed == 1
