"""Spec 2.1.5, tests 33-34: /health on the factory-built fakes (needs `docker compose up -d db`)."""

import httpx
import pytest
from fastapi import FastAPI

from app.providers.fake_vectors import InMemoryVectorIndex
from tests.network_guard import NetworkGuard

pytestmark = pytest.mark.integration


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


# 33 (EV-22)
async def test_AC_2_1_05_health_on_default_fakes_reports_ok_offline(
    db_app: FastAPI, network_guard: NetworkGuard
) -> None:
    assert isinstance(db_app.state.vector_index, InMemoryVectorIndex)
    async with _client(db_app) as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json() == {"postgres": "ok", "pinecone": "ok"}
    assert network_guard.blocked == []


# 34 (EV-17)
async def test_health_503_naming_pinecone_with_failing_fake(db_app: FastAPI) -> None:
    index = db_app.state.vector_index
    assert isinstance(index, InMemoryVectorIndex)
    index.fail_with = RuntimeError("down")
    async with _client(db_app) as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 503
    assert r.json() == {"postgres": "ok", "pinecone": "error"}
