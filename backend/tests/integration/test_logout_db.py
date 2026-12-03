"""POST /api/v1/auth/logout against a real database for 1.4.5 (docker compose up -d db)."""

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
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core import config
from app.core.security import generate_refresh_token, hash_password
from app.main import create_app
from app.models import Base, Organization, RefreshToken, User

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
PW_V = "another-horse-battery"  # pragma: allowlist secret
PW_W = "third-horse-battery"  # pragma: allowlist secret
EMAIL = "alice@example.test"
EMAIL_V = "victor@example.test"
EMAIL_W = "wendy@example.test"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
URL = "/api/v1/auth/logout"
SESSION_ENDED = {
    "code": "unauthorized",
    "message": "Your session has ended. Please log in again.",
    "details": {},
}
LOGIN_REQUIRED = {
    "code": "unauthorized",
    "message": "Please log in to continue.",
    "details": {},
}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    user: User
    v: User
    w: User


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

    def _user(org: Organization, email: str, pw: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=email,
            password_hash=hash_password(pw),
            role="user",
        )

    user = _user(org_a, EMAIL, PW)
    v = _user(org_a, EMAIL_V, PW_V)
    w = _user(org_b, EMAIL_W, PW_W)
    async with sessions() as s:
        for obj in (org_a, org_b, user, v, w):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a=org_a, org_b=org_b, user=user, v=v, w=w)


@pytest.fixture
def app(db_app: FastAPI, seeded: _Seed) -> FastAPI:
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


async def _login(http: httpx.AsyncClient, email: str = EMAIL, pw: str = PW) -> tuple[str, str]:
    r = await http.post(LOGIN, json={"email": email, "password": pw})
    assert r.status_code == 200
    raw = _cookie(r)
    http.cookies.clear()
    return r.json()["access_token"], raw


async def _logout(http: httpx.AsyncClient, access: str | None, raw: str | None) -> httpx.Response:
    http.cookies.clear()
    headers: dict[str, str] = {}
    if access is not None:
        headers["Authorization"] = f"Bearer {access}"
    if raw is not None:
        headers["Cookie"] = f"ei_refresh={raw}"
    return await http.post(URL, headers=headers)


async def _refresh(http: httpx.AsyncClient, raw: str | None) -> httpx.Response:
    http.cookies.clear()
    headers = {} if raw is None else {"Cookie": f"ei_refresh={raw}"}
    return await http.post(REFRESH, headers=headers)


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


def _err(r: httpx.Response) -> dict[str, Any]:
    return {k: v for k, v in r.json()["error"].items() if k != "request_id"}


def _assert_cleared(r: httpx.Response, secure: bool | None = None) -> None:
    cookies = r.headers.get_list("set-cookie")
    assert len(cookies) == 1
    c: SimpleCookie = SimpleCookie()
    c.load(cookies[0])
    morsel = c["ei_refresh"]
    assert morsel.value == ""
    assert morsel["max-age"] == "0"
    assert morsel["path"] == "/api/v1/auth"
    assert morsel["httponly"]
    assert morsel["samesite"].lower() == "lax"
    if secure is not None:
        assert bool(morsel["secure"]) is secure


def _snapshot(rows: list[RefreshToken]) -> list[tuple[Any, ...]]:
    return sorted((r.id.hex, r.revoked_at, r.replaced_by) for r in rows)


async def test_ac_1_4_05_refresh_with_old_cookie_after_logout_returns_401(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    a, t = await _login(http)
    assert (await _logout(http, a, t)).status_code == 204
    r = await _refresh(http, t)
    assert r.status_code == 401
    assert _err(r) == SESSION_ENDED
    assert not r.headers.get_list("set-cookie")


async def test_logout_revokes_current_row_in_db(
    http: httpx.AsyncClient, sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    a, t = await _login(http)
    assert (await _logout(http, a, t)).status_code == 204
    rows = await _rows(sessions, seeded.user.id)
    assert len(rows) == 1
    assert rows[0].revoked_at is not None
    assert abs(datetime.now(UTC) - rows[0].revoked_at) < timedelta(seconds=60)
    assert rows[0].replaced_by is None


@pytest.mark.parametrize("secure", ["false", "true"])
async def test_logout_clears_cookie(
    database_url: str, monkeypatch: pytest.MonkeyPatch, seeded: _Seed, secure: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("COOKIE_SECURE", secure)
    config.get_settings.cache_clear()
    app = create_app()
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            a, t = await _login(c)
            r = await _logout(c, a, t)
    finally:
        await app.state.db_engine.dispose()
    assert r.status_code == 204
    assert r.content == b""
    _assert_cleared(r, secure=secure == "true")
    assert t not in str(r.headers) and t not in r.text


async def test_logout_leaves_other_sessions_alone(
    http: httpx.AsyncClient, sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    a1, s1 = await _login(http)
    _, s2 = await _login(http)
    assert (await _logout(http, a1, s1)).status_code == 204
    assert (await _row_by_raw(sessions, s2)).revoked_at is None
    assert (await _refresh(http, s2)).status_code == 200


async def test_logout_with_rotated_cookie_revokes_successor(
    http: httpx.AsyncClient, sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    _, t1 = await _login(http)
    r = await _refresh(http, t1)
    assert r.status_code == 200
    t2 = _cookie(r)
    a2 = r.json()["access_token"]
    assert (await _logout(http, a2, t1)).status_code == 204
    rows = await _rows(sessions, seeded.user.id)
    assert len(rows) == 2 and all(x.revoked_at is not None for x in rows)
    r2 = await _refresh(http, t2)
    assert r2.status_code == 401
    assert _err(r2) == SESSION_ENDED


@pytest.mark.parametrize("case", ["no_cookie", "empty", "unknown", "twice"])
async def test_logout_noop_cases_return_204_and_clear_cookie(
    http: httpx.AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    seeded: _Seed,
    case: str,
) -> None:
    a, t = await _login(http)
    raw: str | None
    if case == "no_cookie":
        raw = None
    elif case == "empty":
        raw = ""
    elif case == "unknown":
        raw = generate_refresh_token()
    else:
        assert (await _logout(http, a, t)).status_code == 204
        raw = t
    before = _snapshot(await _rows(sessions, seeded.user.id))
    r = await _logout(http, a, raw)
    assert r.status_code == 204
    _assert_cleared(r)
    assert _snapshot(await _rows(sessions, seeded.user.id)) == before
    if case != "twice":
        assert (await _refresh(http, t)).status_code == 200


@pytest.mark.parametrize("other", ["v", "w"])
async def test_logout_cannot_revoke_another_users_token(
    http: httpx.AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    seeded: _Seed,
    other: str,
) -> None:
    au, tu = await _login(http)
    email, pw = (EMAIL_V, PW_V) if other == "v" else (EMAIL_W, PW_W)
    _, to = await _login(http, email, pw)
    r = await _logout(http, au, to)
    assert r.status_code == 204
    _assert_cleared(r)
    assert (await _row_by_raw(sessions, to)).revoked_at is None
    assert (await _row_by_raw(sessions, tu)).revoked_at is None
    assert (await _refresh(http, to)).status_code == 200


@pytest.mark.parametrize("case", ["missing", "garbage", "tampered"])
async def test_logout_requires_valid_access_token(
    http: httpx.AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    seeded: _Seed,
    case: str,
) -> None:
    a, t = await _login(http)
    access: str | None
    if case == "missing":
        access = None
    elif case == "garbage":
        access = "not-a-jwt"
    else:
        access = a[:-1] + ("A" if a[-1] != "A" else "B")
    r = await _logout(http, access, t)
    assert r.status_code == 401
    assert _err(r) == LOGIN_REQUIRED
    assert not r.headers.get_list("set-cookie")
    assert (await _row_by_raw(sessions, t)).revoked_at is None
    assert (await _refresh(http, t)).status_code == 200


async def test_logout_deleted_user_returns_401(
    http: httpx.AsyncClient, sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    a, t = await _login(http)
    async with sessions() as s:
        await s.execute(delete(RefreshToken).where(RefreshToken.user_id == seeded.user.id))
        await s.execute(delete(User).where(User.id == seeded.user.id))
        await s.commit()
    r = await _logout(http, a, t)
    assert r.status_code == 401
    assert _err(r) == LOGIN_REQUIRED


async def test_logout_never_logs_tokens(
    http: httpx.AsyncClient, seeded: _Seed, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    a, t = await _login(http)
    assert (await _logout(http, a, t)).status_code == 204
    secrets_ = [t, _h(t), a]
    for record in caplog.records:
        text = record.getMessage() + str(record.__dict__)
        assert not any(s in text for s in secrets_)


async def test_logout_route_registered_on_real_app(http: httpx.AsyncClient) -> None:
    app = create_app()
    try:
        paths = app.openapi()["paths"]
    finally:
        await app.state.db_engine.dispose()
    assert "post" in paths[URL]
    r = await http.get(URL)
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "method_not_allowed"


async def test_ac_1_4_07_login_refresh_logout_sequence(
    http: httpx.AsyncClient, sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    _, t1 = await _login(http)
    r = await _refresh(http, t1)
    assert r.status_code == 200
    t2 = _cookie(r)
    assert t2 != t1
    a2 = r.json()["access_token"]
    out = await _logout(http, a2, t2)
    assert out.status_code == 204
    _assert_cleared(out)
    again = await _refresh(http, t2)
    assert again.status_code == 401
    assert _err(again) == SESSION_ENDED
    rows = await _rows(sessions, seeded.user.id)
    assert len(rows) == 2 and all(x.revoked_at is not None for x in rows)
    first = await _row_by_raw(sessions, t1)
    second = await _row_by_raw(sessions, t2)
    assert first.replaced_by == second.id
