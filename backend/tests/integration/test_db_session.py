"""Integration tests for 1.1.4 against the Compose Postgres (docker compose up -d db)."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated

import httpx
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import String, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.db import DbSession
from app.core.errors import ConflictError
from app.models.base import TimestampMixin, UUIDPrimaryKeyMixin

pytestmark = pytest.mark.integration


class _TestBase(DeclarativeBase):
    pass


class Widget(UUIDPrimaryKeyMixin, TimestampMixin, _TestBase):
    __tablename__ = "t_db_widgets"
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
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


async def _sub(s: DbSession) -> AsyncSession:
    return s


def _add_routes(app: FastAPI) -> None:
    @app.post("/api/v1/_t/widgets-fail")
    async def fail(session: DbSession) -> None:
        session.add(Widget(name="rb-value"))
        await session.flush()
        raise ValueError("boom")

    @app.post("/api/v1/_t/widgets-conflict")
    async def conflict(session: DbSession) -> None:
        session.add(Widget(name="rb-conflict"))
        await session.flush()
        raise ConflictError()

    @app.post("/api/v1/_t/widgets-dup")
    async def dup(session: DbSession) -> dict[str, bool]:
        session.add(Widget(name="dup"))
        return {"ok": True}

    @app.post("/api/v1/_t/widgets/{name}")
    async def create(name: str, session: DbSession) -> dict[str, bool]:
        session.add(Widget(name=name))
        return {"ok": True}

    @app.get("/api/v1/_t/same-session")
    async def same(
        a: DbSession,
        b: DbSession,
        c: Annotated[AsyncSession, Depends(_sub)],
    ) -> dict[str, bool]:
        return {"same": a is b and b is c}


@pytest.fixture
async def wclient(db_app: FastAPI, widgets_table: None) -> AsyncIterator[httpx.AsyncClient]:
    _add_routes(db_app)
    transport = httpx.ASGITransport(app=db_app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def count(db_engine: AsyncEngine, name: str) -> int:
    async with db_engine.connect() as conn:
        res = await conn.execute(
            text("SELECT count(*) FROM t_db_widgets WHERE name = :n"), {"n": name}
        )
        return int(res.scalar_one())


async def test_get_db_commits_on_success(wclient, db_engine):
    r = await wclient.post("/api/v1/_t/widgets/commit-1")
    assert r.status_code == 200
    assert await count(db_engine, "commit-1") == 1


async def test_get_db_rolls_back_on_unhandled_exception(wclient, db_engine):
    r = await wclient.post("/api/v1/_t/widgets-fail")
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error"
    assert await count(db_engine, "rb-value") == 0


async def test_get_db_rolls_back_on_app_error(wclient, db_engine):
    r = await wclient.post("/api/v1/_t/widgets-conflict")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"
    assert await count(db_engine, "rb-conflict") == 0


async def test_commit_failure_returns_500_before_response(wclient, db_engine):
    async with db_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO t_db_widgets (id, name) VALUES (:i, 'dup')"), {"i": uuid.uuid4()}
        )
    r = await wclient.post("/api/v1/_t/widgets-dup")
    assert r.status_code == 500
    err = r.json()["error"]
    assert err["code"] == "internal_error"
    assert err["request_id"] == r.headers["X-Request-ID"]
    assert await count(db_engine, "dup") == 1


async def test_one_session_per_request(wclient):
    r = await wclient.get("/api/v1/_t/same-session")
    assert r.status_code == 200
    assert r.json() == {"same": True}


async def test_connections_returned_to_pool(wclient, db_app):
    pool = db_app.state.db_engine.pool
    await wclient.post("/api/v1/_t/widgets/pool-1")
    assert pool.checkedout() == 0
    await wclient.post("/api/v1/_t/widgets-fail")
    assert pool.checkedout() == 0


async def test_insert_fills_uuid_and_created_at(db_app, widgets_table):
    factory = db_app.state.db_sessionmaker
    async with factory() as s:
        w = Widget(name="m1")
        s.add(w)
        await s.commit()
        assert isinstance(w.id, uuid.UUID)
        assert w.id.version == 4
        assert w.created_at.tzinfo is not None
        assert w.created_at.utcoffset() == timedelta(0)
        assert abs(datetime.now(UTC) - w.created_at) < timedelta(seconds=60)
        assert w.updated_at is not None


async def test_update_bumps_updated_at_only(db_app, widgets_table):
    factory = db_app.state.db_sessionmaker
    t0 = datetime(2000, 1, 1, tzinfo=UTC)
    async with factory() as s:
        w0 = Widget(name="m2", created_at=t0, updated_at=t0)
        s.add(w0)
        await s.commit()
        wid = w0.id
    async with factory() as s:
        w = await s.get(Widget, wid)
        assert w is not None
        w.note = "x"
        await s.commit()
        assert w.updated_at > t0
        assert w.created_at == t0


async def test_mixin_columns_ddl(db_engine, widgets_table):
    async with db_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT column_name, data_type, is_nullable, column_default "
                    "FROM information_schema.columns WHERE table_name = 't_db_widgets'"
                )
            )
        ).all()
    cols = {r[0]: r for r in rows}
    assert cols["id"][1] == "uuid" and cols["id"][2] == "NO"
    for name in ("created_at", "updated_at"):
        assert cols[name][1] == "timestamp with time zone"
        assert cols[name][2] == "NO"
        assert "now()" in cols[name][3]
