"""Shared fixtures.

- ``client``: async HTTP client bound to the app in-process (no server needed).
- ``database_url`` / ``test_database_name`` / ``db_engine``: a throwaway Postgres
  database created once per test session on the Compose ``db`` service and dropped
  at the end. If Postgres is unreachable, tests that use it are skipped with a hint.
- Providers: ``PROVIDERS=fake`` is the suite default, so the factories return the in-process
  fakes (``app/providers/fake_*.py``, re-exported from ``tests/fakes``; the LLM fake arrives in
  3.2.1). Tests marked ``live`` get ``PROVIDERS=live``; ``use_live_providers`` does the same for
  one test.
- ``_network_policy`` (autouse): every non-live test runs behind ``tests.network_guard``, which
  blocks anything but loopback and the test database. ``network_guard`` is for tests that
  expect a block.
"""

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator, Iterator

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core import config, recovery

# Fake values for the required settings so the app can be imported (and CI can run) without a
# real .env. setdefault: anything already in the environment wins. Never real keys.
os.environ.setdefault("APP_ENV", "test")
# pragma: allowlist nextline secret
os.environ.setdefault("JWT_SECRET", "test-only-jwt-secret-0123456789abcdef")
# pragma: allowlist nextline secret
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5434/ei")
# pragma: allowlist nextline secret
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
# pragma: allowlist nextline secret
os.environ.setdefault("PINECONE_API_KEY", "test-pinecone-key")
# pragma: allowlist nextline secret
os.environ.setdefault("SEED_ADMIN_PASSWORD", "test-seed-admin-password")
# The suite always runs on the in-process fakes; `live`-marked tests and the
# `use_live_providers` fixture switch back per test (see _network_policy).
os.environ["PROVIDERS"] = "fake"

from app.core.rate_limit import limiter
from app.main import create_app
from tests.network_guard import NetworkGuard, allowed_hosts, wants_live_network

# Admin connection (to the default "postgres" database) used only to create/drop test DBs.
# Defaults match docker-compose.yml's db service published on localhost:5434.
# pragma: allowlist nextline secret
_DEFAULT_DSN = "postgresql://postgres:postgres@localhost:5434/postgres"
ADMIN_DSN = os.environ.get("TEST_DATABASE_ADMIN_DSN", _DEFAULT_DSN)


async def _admin_execute(statement: str) -> None:
    conn = await asyncpg.connect(ADMIN_DSN, timeout=5)
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests ignore the developer's .env and never see another test's cached Settings."""
    monkeypatch.setattr(config, "ENV_FILE", None)
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _network_policy(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, _isolated_settings: None
) -> Iterator[NetworkGuard | None]:
    """Live tests use the live providers; every other test is offline (loopback + test DB only)."""
    if wants_live_network(request.node):
        monkeypatch.setenv("PROVIDERS", "live")
        config.get_settings.cache_clear()
        yield None
        return
    guard = NetworkGuard(allowed_hosts([ADMIN_DSN, os.environ["DATABASE_URL"]]))
    guard.install(monkeypatch)
    yield guard
    guard.assert_clean()


@pytest.fixture
def network_guard(_network_policy: NetworkGuard | None) -> NetworkGuard:
    """The active guard, for a test that expects a block (it then does not fail at teardown)."""
    if _network_policy is None:
        pytest.skip("live test: the network guard is off")
    _network_policy.expected = True
    return _network_policy


@pytest.fixture
def use_live_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the provider factories return the live classes. The guard stays on: they must
    still build without any I/O."""
    monkeypatch.setenv("PROVIDERS", "live")
    config.get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _no_startup_recovery(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lifespan-running tests use DATABASE_URL (the developer's `ei` DB by default); the real
    recovery would rewrite its rows. Only tests marked ``startup_recovery`` run it."""
    if request.node.get_closest_marker("startup_recovery") is None:

        async def _skip(app: FastAPI) -> None:
            return None

        monkeypatch.setattr(recovery, "run_startup_recovery", _skip)


@pytest.fixture(autouse=True)
def _reset_rate_limits() -> Iterator[None]:
    """The unlock limiter is process-global; clear its counts around every test."""
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """configure_logging() mutates global logger state; undo it after every test."""
    saved = []
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access", "pypdf"):
        lg = logging.getLogger(name)
        saved.append((lg, list(lg.handlers), lg.level, lg.propagate, lg.disabled))
    factory = logging.getLogRecordFactory()
    yield
    logging.setLogRecordFactory(factory)
    for lg, handlers, level, propagate, disabled in saved:
        lg.handlers = handlers
        lg.setLevel(level)
        lg.propagate = propagate
        lg.disabled = disabled


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture(scope="session")
def test_database_name() -> Iterator[str]:
    name = f"test_ei_{uuid.uuid4().hex[:12]}"
    try:
        asyncio.run(_admin_execute(f'CREATE DATABASE "{name}"'))
    except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
        pytest.skip(f"Postgres not reachable ({exc!r}); run `docker compose up -d db`")
    yield name
    asyncio.run(_admin_execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture(scope="session")
def database_url(test_database_name: str) -> str:
    base = ADMIN_DSN.rsplit("/", 1)[0]
    return base.replace("postgresql://", "postgresql+asyncpg://", 1) + f"/{test_database_name}"


@pytest.fixture
async def db_app(database_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FastAPI]:
    """An app whose DATABASE_URL points at the throwaway test database."""
    monkeypatch.setenv("DATABASE_URL", database_url)
    config.get_settings.cache_clear()
    app = create_app()
    try:
        yield app
    finally:
        await app.state.db_engine.dispose()


@pytest.fixture
async def db_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url)
    try:
        yield engine
    finally:
        await engine.dispose()
