"""Integration tests for 2.1.4 against the Compose Postgres (docker compose up -d db)."""

import io
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import String, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.db import DbSession
from app.core.deps import JobRunnerDep
from app.core.logging import configure_logging
from app.models.base import UUIDPrimaryKeyMixin
from app.providers.jobs import JobContext

pytestmark = pytest.mark.integration


class _TestBase(DeclarativeBase):
    pass


class JobWidget(UUIDPrimaryKeyMixin, _TestBase):
    __tablename__ = "t_job_widgets"
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str | None] = mapped_column(String(64), nullable=True)


@pytest.fixture
async def widgets_table(db_engine: AsyncEngine) -> AsyncIterator[None]:
    async with db_engine.begin() as conn:
        await conn.run_sync(_TestBase.metadata.create_all)
    try:
        yield
    finally:
        async with db_engine.begin() as conn:
            await conn.run_sync(_TestBase.metadata.drop_all)


def _add_routes(app: FastAPI, seen: dict[str, Any]) -> None:
    async def mark_processed(ctx: JobContext, widget_id: uuid.UUID) -> None:
        seen["job_args"] = (widget_id,)
        async with ctx.session() as s:
            seen["job_session"] = id(s)
            w = await s.get(JobWidget, widget_id)
            assert w is not None
            w.note = "processed"

    async def half_then_raise(ctx: JobContext, widget_id: uuid.UUID) -> None:
        async with ctx.session() as s:
            w = await s.get(JobWidget, widget_id)
            assert w is not None
            w.note = "half"
            await s.flush()
            raise RuntimeError("boom")

    @app.post("/api/v1/_t/jobs/widget", status_code=202)
    async def widget(session: DbSession, jobs: JobRunnerDep) -> dict[str, str]:
        w = JobWidget(name="w")
        session.add(w)
        await session.flush()
        seen["request_session"] = id(session)
        seen["widget_id"] = w.id
        jobs.enqueue(mark_processed, w.id)
        return {"id": str(w.id)}

    @app.post("/api/v1/_t/jobs/widget-fail", status_code=202)
    async def widget_fail(session: DbSession, jobs: JobRunnerDep) -> dict[str, str]:
        w = JobWidget(name="w")
        session.add(w)
        await session.flush()
        seen["widget_id"] = w.id
        jobs.enqueue(half_then_raise, w.id)
        return {"id": str(w.id)}


async def _note(db_engine: AsyncEngine, wid: uuid.UUID) -> str | None:
    async with db_engine.connect() as conn:
        res = await conn.execute(text("SELECT note FROM t_job_widgets WHERE id = :i"), {"i": wid})
        return res.scalar_one()


async def test_FR_2_1_07_job_opens_own_session_and_sees_committed_request_write(
    db_app: FastAPI, widgets_table: None, db_engine: AsyncEngine
):
    seen: dict[str, Any] = {}
    _add_routes(db_app, seen)
    transport = httpx.ASGITransport(app=db_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/_t/jobs/widget")
    assert r.status_code == 202
    assert await _note(db_engine, seen["widget_id"]) == "processed"
    assert seen["job_session"] != seen["request_session"]
    assert seen["job_args"] == (seen["widget_id"],)


async def test_job_session_rolls_back_on_error_and_app_keeps_serving(
    db_app: FastAPI, widgets_table: None, db_engine: AsyncEngine
):
    seen: dict[str, Any] = {}
    _add_routes(db_app, seen)
    buf = io.StringIO()
    configure_logging("INFO", stream=buf)
    transport = httpx.ASGITransport(app=db_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/v1/_t/jobs/widget-fail", headers={"X-Request-ID": "rid-db-fail"})
        assert r.status_code == 202
        r2 = await c.get("/api/v1/ping")
        assert r2.status_code == 200
    assert await _note(db_engine, seen["widget_id"]) is None
    recs = [json.loads(x) for x in buf.getvalue().splitlines() if x.strip()]
    failed = [x for x in recs if x["message"] == "job failed"]
    assert len(failed) == 1
    assert failed[0]["request_id"] == "rid-db-fail"
