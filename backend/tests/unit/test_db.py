"""Unit tests for 1.1.4: engine, session factory, get_db, Base and mixins (no DB needed)."""

import uuid
from types import SimpleNamespace
from typing import Any, Self
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import DateTime, Uuid
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from starlette.requests import Request

from app.core import config
from app.core.db import build_engine, build_sessionmaker, get_db
from app.core.errors import NotFoundError
from app.main import create_app
from app.models.base import (
    Base,
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)


class FakeSession:
    def __init__(self, commit_error: Exception | None = None) -> None:
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0
        self.commit_error = commit_error

    async def commit(self) -> None:
        self.commits += 1
        if self.commit_error is not None:
            raise self.commit_error

    async def rollback(self) -> None:
        self.rollbacks += 1

    async def close(self) -> None:
        self.closes += 1

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


def fake_request(session: FakeSession) -> Request:
    state = SimpleNamespace(db_sessionmaker=lambda: session)
    return Request({"type": "http", "app": SimpleNamespace(state=state), "headers": []})


class _UnitBase(DeclarativeBase):
    pass


class _Full(UUIDPrimaryKeyMixin, TimestampMixin, _UnitBase):
    __tablename__ = "u_full"


class _CreatedOnly(UUIDPrimaryKeyMixin, CreatedAtMixin, _UnitBase):
    __tablename__ = "u_created_only"


async def test_build_engine_uses_settings_url_and_safe_options():
    settings = config.get_settings()
    engine = build_engine(settings)
    try:
        url = engine.url.render_as_string(hide_password=False)
        assert url == settings.database_url.get_secret_value()
        assert engine.url.drivername == "postgresql+asyncpg"
        assert engine.echo is False
        assert engine.sync_engine.hide_parameters is True
        assert engine.sync_engine.pool._pre_ping is True  # type: ignore[attr-defined]
    finally:
        await engine.dispose()


async def test_build_engine_does_not_connect(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:1/nope")
    config.get_settings.cache_clear()
    engine = build_engine(config.get_settings())
    assert isinstance(engine, AsyncEngine)
    await engine.dispose()


async def test_sessionmaker_config():
    engine = build_engine(config.get_settings())
    try:
        factory = build_sessionmaker(engine)
        assert factory.kw["expire_on_commit"] is False
        assert factory.class_ is AsyncSession
        assert factory().bind is engine
    finally:
        await engine.dispose()


async def test_get_db_commits_on_success():
    s = FakeSession()
    gen = get_db(fake_request(s))
    assert await anext(gen) is s
    with pytest.raises(StopAsyncIteration):
        await anext(gen)
    assert (s.commits, s.rollbacks, s.closes) == (1, 0, 1)


async def test_get_db_rolls_back_and_reraises_on_exception():
    s = FakeSession()
    gen = get_db(fake_request(s))
    await anext(gen)
    with pytest.raises(ValueError):
        await gen.athrow(ValueError("x"))
    assert (s.commits, s.rollbacks, s.closes) == (0, 1, 1)


async def test_get_db_reraises_app_error_unchanged():
    s = FakeSession()
    gen = get_db(fake_request(s))
    await anext(gen)
    err = NotFoundError()
    with pytest.raises(NotFoundError) as info:
        await gen.athrow(err)
    assert info.value is err
    assert (s.commits, s.rollbacks, s.closes) == (0, 1, 1)


async def test_get_db_rolls_back_when_commit_fails():
    s = FakeSession(commit_error=RuntimeError("commit"))
    gen = get_db(fake_request(s))
    await anext(gen)
    with pytest.raises(RuntimeError):
        await anext(gen)
    assert (s.commits, s.rollbacks, s.closes) == (1, 1, 1)


async def test_create_app_attaches_engine_and_sessionmaker():
    a = create_app()
    b = create_app()
    try:
        assert isinstance(a.state.db_engine, AsyncEngine)
        assert isinstance(a.state.db_sessionmaker, async_sessionmaker)
        assert a.state.db_sessionmaker.kw["bind"] is a.state.db_engine
        assert a.state.db_engine is not b.state.db_engine
    finally:
        await a.state.db_engine.dispose()
        await b.state.db_engine.dispose()


async def test_lifespan_disposes_engine():
    app = create_app()
    mock = AsyncMock()
    with patch.object(AsyncEngine, "dispose", mock):
        async with app.router.lifespan_context(app):
            mock.assert_not_awaited()
        mock.assert_awaited_once()


def test_base_metadata_naming_convention():
    assert issubclass(Base, DeclarativeBase)
    nc: dict[Any, Any] = dict(Base.metadata.naming_convention)
    assert nc["ix"] == "ix_%(column_0_label)s"
    assert nc["uq"] == "uq_%(table_name)s_%(column_0_name)s"
    assert nc["ck"] == "ck_%(table_name)s_%(constraint_name)s"
    assert nc["fk"] == "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"
    assert nc["pk"] == "pk_%(table_name)s"


def test_uuid_primary_key_mixin():
    col = _Full.__table__.c.id
    assert col.primary_key is True
    assert isinstance(col.type, Uuid)
    assert col.default is not None
    value = col.default.arg(None)  # type: ignore[attr-defined]
    assert isinstance(value, uuid.UUID)
    assert value.version == 4


def test_timestamp_mixins():
    cols = _Full.__table__.c
    for name in ("created_at", "updated_at"):
        c = cols[name]
        assert isinstance(c.type, DateTime)
        assert c.type.timezone is True
        assert c.nullable is False
        assert c.server_default is not None
    assert cols.updated_at.onupdate is not None
    assert cols.created_at.onupdate is None
    assert "created_at" in _CreatedOnly.__table__.c
    assert "updated_at" not in _CreatedOnly.__table__.c
    assert _Full.__mapper__.eager_defaults is True
