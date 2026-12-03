"""POST /api/v1/auth/refresh against a real database for 1.4.4 (docker compose up -d db)."""

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core import config
from app.core.config import get_settings
from app.core.deps import CurrentUserDep
from app.core.errors import RefreshTokenReusedError
from app.core.security import decode_access_token, generate_refresh_token, hash_password
from app.main import create_app
from app.models import Base, Organization, RefreshToken, User
from app.models.enums import UserRole
from app.repositories.refresh_tokens import RefreshTokenRepository
from app.repositories.users import UserRepository
from app.services.auth import AuthService

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
EMAIL = "alice@example.test"
LOGIN = "/api/v1/auth/login"
URL = "/api/v1/auth/refresh"
SESSION_ENDED = {
    "code": "unauthorized",
    "message": "Your session has ended. Please log in again.",
    "details": {},
}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    user: User


@pytest.fixture
async def schema(db_engine: AsyncEngine) -> AsyncIterator[None]:
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield
    finally:
        async with db_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
def sessions(db_engine: AsyncEngine, schema: None) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest.fixture
async def seeded(sessions: async_sessionmaker[AsyncSession]) -> _Seed:
    org_a = Organization(id=uuid.uuid4(), name="Org A")
    org_b = Organization(id=uuid.uuid4(), name="Org B")
    user = User(
        id=uuid.uuid4(),
        organization_id=org_a.id,
        email=EMAIL,
        password_hash=hash_password(PW),
        role="user",
    )
    async with sessions() as s:
        for obj in (org_a, org_b, user):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a=org_a, org_b=org_b, user=user)


@pytest.fixture
def app(db_app: FastAPI, seeded: _Seed) -> FastAPI:
    @db_app.get("/api/v1/_t/whoami")
    async def whoami(current: CurrentUserDep) -> dict[str, Any]:
        return {"user_id": str(current.scope.user_id)}

    return db_app


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _cookie(resp: httpx.Response) -> str:
    c: SimpleCookie = SimpleCookie()
    c.load(resp.headers.get_list("set-cookie")[0])
    return c["ei_refresh"].value


async def _login(http: httpx.AsyncClient) -> str:
    r = await http.post(LOGIN, json={"email": EMAIL, "password": PW})
    assert r.status_code == 200
    raw = _cookie(r)
    http.cookies.clear()
    return raw


async def _refresh(http: httpx.AsyncClient, raw: str | None) -> httpx.Response:
    http.cookies.clear()
    headers = {} if raw is None else {"Cookie": f"ei_refresh={raw}"}
    return await http.post(URL, headers=headers)


def _h(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


async def _rows(
    sessions: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> list[RefreshToken]:
    async with sessions() as s:
        res = await s.execute(select(RefreshToken).where(RefreshToken.user_id == user_id))
        return list(res.scalars())


async def _row_by_raw(sessions: async_sessionmaker[AsyncSession], raw: str) -> RefreshToken:
    async with sessions() as s:
        res = await s.execute(select(RefreshToken).where(RefreshToken.token_hash == _h(raw)))
        return res.scalar_one()


async def _set(sessions: async_sessionmaker[AsyncSession], raw: str, **values: Any) -> None:
    async with sessions() as s:
        res = await s.execute(select(RefreshToken).where(RefreshToken.token_hash == _h(raw)))
        row = res.scalar_one()
        for k, v in values.items():
            setattr(row, k, v)
        await s.commit()


def _err(r: httpx.Response) -> dict[str, Any]:
    return {k: v for k, v in r.json()["error"].items() if k != "request_id"}


def _no_cookie(r: httpx.Response) -> bool:
    return not r.headers.get_list("set-cookie")


async def test_refresh_returns_new_access_token_and_new_cookie(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    login = await http.post(LOGIN, json={"email": EMAIL, "password": PW})
    t1 = _cookie(login)
    first = login.json()["access_token"]
    r = await _refresh(http, t1)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"access_token", "expires_in"}
    assert body["expires_in"] == 900
    claims = decode_access_token(get_settings(), body["access_token"])
    assert claims.user_id == seeded.user.id
    assert claims.organization_id == seeded.org_a.id
    assert claims.role == UserRole.USER
    assert claims.jti != decode_access_token(get_settings(), first).jti
    cookies = r.headers.get_list("set-cookie")
    assert len(cookies) == 1 and cookies[0].startswith("ei_refresh=")
    t2 = _cookie(r)
    assert t2 != t1
    assert t2 not in r.text


@pytest.mark.parametrize("secure", ["false", "true"])
async def test_refresh_cookie_attributes(
    database_url: str, monkeypatch: pytest.MonkeyPatch, seeded: _Seed, secure: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("COOKIE_SECURE", secure)
    config.get_settings.cache_clear()
    app = create_app()
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            t1 = await _login(c)
            r = await _refresh(c, t1)
    finally:
        await app.state.db_engine.dispose()
    assert r.status_code == 200
    cookies = r.headers.get_list("set-cookie")
    assert len(cookies) == 1
    parts = [p.strip().lower() for p in cookies[0].split(";")]
    assert "httponly" in parts
    assert "samesite=lax" in parts
    assert "path=/api/v1/auth" in parts
    assert "max-age=604800" in parts
    assert ("secure" in parts) is (secure == "true")


@pytest.mark.parametrize("ttl", [None, "2"])
async def test_rotation_revokes_old_row_and_links_replaced_by(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    ttl: str | None,
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    if ttl is not None:
        monkeypatch.setenv("REFRESH_TOKEN_TTL_DAYS", ttl)
    config.get_settings.cache_clear()
    days = get_settings().refresh_token_ttl_days
    assert days == (int(ttl) if ttl else 7)
    app = create_app()
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            t1 = await _login(c)
            r = await _refresh(c, t1)
    finally:
        await app.state.db_engine.dispose()
    assert r.status_code == 200
    t2 = _cookie(r)
    rows = await _rows(sessions, seeded.user.id)
    assert len(rows) == 2
    old = next(x for x in rows if x.token_hash == _h(t1))
    new = next(x for x in rows if x.token_hash == _h(t2))
    now = datetime.now(UTC)
    assert old.revoked_at is not None
    assert abs((old.revoked_at - now).total_seconds()) < 60
    assert old.replaced_by == new.id
    assert new.revoked_at is None and new.replaced_by is None
    assert abs((new.expires_at - (now + timedelta(days=days))).total_seconds()) < 60
    assert f"max-age={days * 86400}" in r.headers.get_list("set-cookie")[0].lower()
    for raw in (t1, t2):
        for row in rows:
            assert raw not in (row.token_hash, str(row.id), str(row.user_id))


async def test_old_cookie_no_longer_works(http: httpx.AsyncClient, seeded: _Seed) -> None:
    t1 = await _login(http)
    assert (await _refresh(http, t1)).status_code == 200
    r = await _refresh(http, t1)
    assert r.status_code == 401
    assert _err(r) == SESSION_ENDED
    assert _no_cookie(r)


@pytest.mark.parametrize("reuse", ["t1", "t2"])
async def test_reuse_of_rotated_token_revokes_whole_chain(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    reuse: str,
) -> None:
    t1 = await _login(http)
    t2 = _cookie(await _refresh(http, t1))
    t3 = _cookie(await _refresh(http, t2))
    r = await _refresh(http, {"t1": t1, "t2": t2}[reuse])
    assert r.status_code == 401
    assert _err(r) == SESSION_ENDED
    rows = await _rows(sessions, seeded.user.id)
    assert len(rows) == 3
    assert all(x.revoked_at is not None for x in rows)
    assert (await _refresh(http, t3)).status_code == 401
    assert len(await _rows(sessions, seeded.user.id)) == 3


async def test_reuse_leaves_other_sessions_alone(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    a1 = await _login(http)
    b1 = await _login(http)
    assert (await _refresh(http, a1)).status_code == 200
    assert (await _refresh(http, a1)).status_code == 401
    assert (await _row_by_raw(sessions, b1)).revoked_at is None
    assert (await _refresh(http, b1)).status_code == 200


async def test_expired_refresh_token_returns_401(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    t1 = await _login(http)
    await _set(sessions, t1, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    r = await _refresh(http, t1)
    assert r.status_code == 401
    assert _err(r) == SESSION_ENDED
    assert _no_cookie(r)
    rows = await _rows(sessions, seeded.user.id)
    assert len(rows) == 1 and rows[0].revoked_at is None


async def test_reused_token_that_is_also_expired_still_revokes_chain(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    t1 = await _login(http)
    t2 = _cookie(await _refresh(http, t1))
    await _set(sessions, t1, expires_at=datetime.now(UTC) - timedelta(days=1))
    r = await _refresh(http, t1)
    assert r.status_code == 401
    assert (await _row_by_raw(sessions, t2)).revoked_at is not None


@pytest.mark.parametrize("kind", ["none", "empty", "unknown", "hash"])
async def test_missing_unknown_or_hash_cookie_returns_401(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    kind: str,
) -> None:
    t1 = await _login(http)
    before = [(x.id, x.revoked_at) for x in await _rows(sessions, seeded.user.id)]
    value = {
        "none": None,
        "empty": "",
        "unknown": generate_refresh_token(),
        "hash": _h(t1),
    }[kind]
    r = await _refresh(http, value)
    assert r.status_code == 401
    assert _err(r) == SESSION_ENDED
    assert _no_cookie(r)
    after = [(x.id, x.revoked_at) for x in await _rows(sessions, seeded.user.id)]
    assert after == before
    assert (await _refresh(http, t1)).status_code == 200


async def test_all_refresh_failures_have_identical_body(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    t1 = await _login(http)
    exp = await _login(http)
    await _set(sessions, exp, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    assert (await _refresh(http, t1)).status_code == 200
    resps = [
        await _refresh(http, None),
        await _refresh(http, generate_refresh_token()),
        await _refresh(http, exp),
        await _refresh(http, t1),
    ]
    for r in resps:
        assert r.status_code == 401
        assert _err(r) == SESSION_ENDED
        assert r.headers["X-Request-ID"]


async def test_revoked_token_without_successor_returns_401(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    t1 = await _login(http)
    other = await _login(http)
    await _set(sessions, t1, revoked_at=datetime.now(UTC))
    r = await _refresh(http, t1)
    assert r.status_code == 401
    assert _err(r) == SESSION_ENDED
    assert (await _row_by_raw(sessions, other)).revoked_at is None


async def test_deleted_user_refresh_returns_401(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    t1 = await _login(http)
    async with sessions() as s:
        u = await s.get(User, seeded.user.id)
        assert u is not None
        await s.delete(u)
        await s.commit()
    r = await _refresh(http, t1)
    assert r.status_code == 401
    assert _err(r) == SESSION_ENDED


async def test_concurrent_refresh_same_cookie_one_wins_then_chain_revoked(
    app: FastAPI,
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    t1 = await _login(http)
    transport = httpx.ASGITransport(app=app)

    async def one() -> httpx.Response:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await c.post(URL, headers={"Cookie": f"ei_refresh={t1}"})

    results = await asyncio.gather(one(), one())
    assert sorted(r.status_code for r in results) == [200, 401]
    rows = await _rows(sessions, seeded.user.id)
    assert len(rows) == 2
    assert all(x.revoked_at is not None for x in rows)
    winner = next(r for r in results if r.status_code == 200)
    assert (await _refresh(http, _cookie(winner))).status_code == 401


async def test_refreshed_token_uses_db_role_and_works_on_protected_route(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    t1 = await _login(http)
    async with sessions() as s:
        u = await s.get(User, seeded.user.id)
        assert u is not None
        u.role = "admin"
        await s.commit()
    r = await _refresh(http, t1)
    assert r.status_code == 200
    token = r.json()["access_token"]
    assert decode_access_token(get_settings(), token).role == UserRole.ADMIN
    w = await http.get("/api/v1/_t/whoami", headers={"Authorization": f"Bearer {token}"})
    assert w.status_code == 200
    assert w.json()["user_id"] == str(seeded.user.id)


async def test_refresh_never_logs_tokens(
    http: httpx.AsyncClient, seeded: _Seed, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    t1 = await _login(http)
    ok = await _refresh(http, t1)
    t2 = _cookie(ok)
    assert (await _refresh(http, t1)).status_code == 401
    secrets_ = [t1, t2, ok.json()["access_token"], _h(t1)]
    for record in caplog.records:
        text = record.getMessage() + str(record.__dict__)
        assert not any(s in text for s in secrets_)


async def test_refresh_route_registered_on_real_app(http: httpx.AsyncClient) -> None:
    app = create_app()
    try:
        paths = app.openapi()["paths"]
    finally:
        await app.state.db_engine.dispose()
    assert "post" in paths[URL]
    r = await http.get(URL)
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "method_not_allowed"


async def test_reuse_during_inflight_rotation_revokes_new_token(
    http: httpx.AsyncClient, sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    t1 = await _login(http)
    t2 = _cookie(await _refresh(http, t1))

    def _svc(s: AsyncSession) -> AuthService:
        return AuthService(UserRepository(s), RefreshTokenRepository(s), get_settings())

    async with sessions() as a, sessions() as b:
        res_a = await _svc(a).refresh(t2)  # rotation in flight, not committed
        t3 = res_a.refresh_token

        async def replay() -> None:
            with pytest.raises(RefreshTokenReusedError):
                await _svc(b).refresh(t1)
            await b.commit()

        task = asyncio.create_task(replay())
        await asyncio.sleep(0.5)
        await a.commit()
        await task

    assert (await _row_by_raw(sessions, t3)).revoked_at is not None
    r = await _refresh(http, t3)
    assert r.status_code == 401
    assert _err(r) == SESSION_ENDED
