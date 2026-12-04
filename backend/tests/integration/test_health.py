"""Spec 1.1.5: health route against the Compose Postgres (needs `docker compose up -d db`)."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core import config
from app.core.db import ping_database
from app.main import create_app
from tests.fakes.vector_index import InMemoryVectorIndex

pytestmark = pytest.mark.integration


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _bad_url(database_url: str) -> tuple[str, str]:
    name = f"ei_missing_{uuid.uuid4().hex}"
    return database_url.rsplit("/", 1)[0] + "/" + name, name


async def test_health_200_when_db_up(db_app: FastAPI) -> None:
    db_app.state.vector_index = InMemoryVectorIndex()
    async with _client(db_app) as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json() == {"postgres": "ok", "pinecone": "ok"}
    assert "X-Request-ID" in r.headers


async def test_health_503_naming_pinecone_when_index_down_and_db_up(db_app: FastAPI) -> None:
    fake = InMemoryVectorIndex()
    fake.fail_with = RuntimeError("pinecone is down")
    db_app.state.vector_index = fake
    async with _client(db_app) as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 503
    assert r.json() == {"postgres": "ok", "pinecone": "error"}
    assert "pinecone is down" not in r.text
    assert db_app.state.db_engine.pool.checkedout() == 0


@pytest.fixture
async def bad_db_app(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[FastAPI, str]]:
    url, name = _bad_url(database_url)
    monkeypatch.setenv("DATABASE_URL", url)
    config.get_settings.cache_clear()
    app = create_app()
    app.state.vector_index = InMemoryVectorIndex()  # never reach the real Pinecone
    try:
        yield app, name
    finally:
        await app.state.db_engine.dispose()


async def test_health_503_when_database_name_is_wrong(bad_db_app: tuple[FastAPI, str]) -> None:
    app, name = bad_db_app
    async with _client(app) as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 503
    assert r.json() == {"postgres": "error", "pinecone": "ok"}
    assert name not in r.text


async def test_health_releases_connection_and_repeats(db_app: FastAPI) -> None:
    db_app.state.vector_index = InMemoryVectorIndex()
    async with _client(db_app) as c:
        for _ in range(2):
            r = await c.get("/api/v1/health")
            assert r.status_code == 200
            assert r.json() == {"postgres": "ok", "pinecone": "ok"}
            assert db_app.state.db_engine.pool.checkedout() == 0


async def test_ping_database_runs_select_one(db_engine: AsyncEngine) -> None:
    await ping_database(db_engine)
    assert db_engine.pool.checkedout() == 0  # type: ignore[attr-defined]


async def test_ping_database_raises_on_bad_database(database_url: str) -> None:
    url, _ = _bad_url(database_url)
    engine = create_async_engine(url)
    try:
        with pytest.raises(Exception):  # noqa: B017
            await ping_database(engine)
    finally:
        await engine.dispose()
