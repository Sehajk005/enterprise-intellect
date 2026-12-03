"""POST /api/v1/auth/login against a real database for 1.4.3 (docker compose up -d db)."""

import hashlib
import logging
import threading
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
from app.core.security import (
    decode_access_token,
    dummy_password_hash,
    hash_password,
    verify_password,
)
from app.main import create_app
from app.models import Base, Organization, RefreshToken, User
from app.models.enums import UserRole

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
PW_B = "another-org-password"  # pragma: allowlist secret
WRONG = "wrong-password-123"  # pragma: allowlist secret
EMAIL = "alice@example.test"
INVALID = {
    "code": "invalid_credentials",
    "message": "Email or password is incorrect",
    "details": {},
}
URL = "/api/v1/auth/login"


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


async def _login(http: httpx.AsyncClient, email: str, password: str) -> httpx.Response:
    return await http.post(URL, json={"email": email, "password": password})


async def _rows(
    sessions: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> list[RefreshToken]:
    async with sessions() as s:
        res = await s.execute(select(RefreshToken).where(RefreshToken.user_id == user_id))
        return list(res.scalars())


def _set_cookies(r: httpx.Response) -> list[str]:
    return r.headers.get_list("set-cookie")


def _cookie_value(r: httpx.Response) -> str:
    c: SimpleCookie = SimpleCookie()
    c.load(_set_cookies(r)[0])
    return c["ei_refresh"].value


def _error_no_rid(r: httpx.Response) -> dict[str, Any]:
    return {k: v for k, v in r.json()["error"].items() if k != "request_id"}


async def _login_on_fresh_app(database_url: str) -> httpx.Response:
    app = create_app()
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await _login(c, EMAIL, PW)
    finally:
        await app.state.db_engine.dispose()


async def test_correct_login_returns_200_token_and_cookie(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    r = await _login(http, EMAIL, PW)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"access_token", "expires_in"}
    assert body["expires_in"] == 900
    claims = decode_access_token(get_settings(), body["access_token"])
    assert claims.user_id == seeded.user.id
    assert claims.organization_id == seeded.org_a.id
    assert claims.role == UserRole.USER
    cookies = _set_cookies(r)
    assert len(cookies) == 1
    assert cookies[0].startswith("ei_refresh=")
    assert _cookie_value(r) not in r.text


@pytest.mark.parametrize("secure", ["false", "true"])
async def test_refresh_cookie_attributes(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
    secure: str,
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("COOKIE_SECURE", secure)
    config.get_settings.cache_clear()
    r = await _login_on_fresh_app(database_url)
    assert r.status_code == 200
    cookies = _set_cookies(r)
    assert len(cookies) == 1
    parts = [p.strip().lower() for p in cookies[0].split(";")]
    assert "httponly" in parts
    assert "samesite=lax" in parts
    assert "path=/api/v1/auth" in parts
    assert "max-age=604800" in parts
    assert ("secure" in parts) is (secure == "true")


async def test_must_change_password_user_can_log_in(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with sessions() as s:
        u = await s.get(User, seeded.user.id)
        assert u is not None
        u.must_change_password = True
        await s.commit()
    r = await _login(http, EMAIL, PW)
    assert r.status_code == 200
    assert _set_cookies(r)


@pytest.mark.parametrize("ttl", [None, "2"])
async def test_only_refresh_token_hash_is_stored(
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
    r = await _login_on_fresh_app(database_url)
    assert r.status_code == 200
    rows = await _rows(sessions, seeded.user.id)
    assert len(rows) == 1
    row = rows[0]
    value = _cookie_value(r)
    assert row.token_hash == hashlib.sha256(value.encode()).hexdigest()
    assert value not in (row.token_hash, str(row.user_id), str(row.id))
    assert row.revoked_at is None
    assert row.replaced_by is None
    expected = datetime.now(UTC) + timedelta(days=days)
    assert abs((row.expires_at - expected).total_seconds()) < 60
    assert f"max-age={days * 86400}" in _set_cookies(r)[0].lower()


async def test_mixed_case_email_logs_in(http: httpx.AsyncClient, seeded: _Seed) -> None:
    r = await _login(http, "  Alice@EXAMPLE.Test ", PW)
    assert r.status_code == 200
    claims = decode_access_token(get_settings(), r.json()["access_token"])
    assert claims.user_id == seeded.user.id


async def test_wrong_password_and_unknown_email_identical_401(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    a = await _login(http, EMAIL, WRONG)
    b = await _login(http, "nobody@example.test", PW)
    for r in (a, b):
        assert r.status_code == 401
        assert _error_no_rid(r) == INVALID
        assert r.headers["X-Request-ID"]
        assert not _set_cookies(r)
    assert _error_no_rid(a) == _error_no_rid(b)
    assert await _rows(sessions, seeded.user.id) == []


async def test_short_password_gets_invalid_credentials_not_422(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    r = await _login(http, EMAIL, "short")
    assert r.status_code == 401
    assert _error_no_rid(r) == INVALID


async def test_email_in_other_org_with_wrong_password_is_identical(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with sessions() as s:
        s.add(
            User(
                id=uuid.uuid4(),
                organization_id=seeded.org_b.id,
                email=EMAIL,
                password_hash=hash_password(PW_B),
            )
        )
        await s.commit()
    r = await _login(http, EMAIL, WRONG)
    assert r.status_code == 401
    assert _error_no_rid(r) == INVALID


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"email": "a@b.c"},
        {"password": PW},
        {"email": "", "password": PW},
        {"email": "a@b.c", "password": 123},
        "not json",
    ],
)
async def test_invalid_body_returns_422_without_echo(
    http: httpx.AsyncClient, seeded: _Seed, payload: Any
) -> None:
    if isinstance(payload, str):
        r = await http.post(URL, content=payload, headers={"Content-Type": "application/json"})
    else:
        r = await http.post(URL, json=payload)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"
    assert PW not in r.text


async def test_unknown_email_still_runs_one_argon2_verify(
    http: httpx.AsyncClient, seeded: _Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []

    def spy(password_hash: str, password: str) -> bool:
        calls.append((password_hash, password))
        return verify_password(password_hash, password)

    monkeypatch.setattr("app.services.auth.verify_password", spy)
    r = await _login(http, "nobody@example.test", PW)
    assert r.status_code == 401
    assert len(calls) == 1
    assert calls[0][0] == dummy_password_hash()
    assert calls[0][0].startswith("$argon2id$")
    calls.clear()
    r = await _login(http, EMAIL, WRONG)
    assert r.status_code == 401
    assert len(calls) == 1
    assert calls[0][0] == seeded.user.password_hash


@pytest.mark.parametrize("email", [EMAIL, "nobody@example.test"])
async def test_surrogate_password_is_uniform_401(
    http: httpx.AsyncClient, seeded: _Seed, email: str
) -> None:
    r = await http.post(
        URL,
        content=f'{{"email":"{email}","password":"\\ud800"}}',
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 401
    assert _error_no_rid(r) == INVALID


async def test_verify_runs_off_event_loop_thread(
    http: httpx.AsyncClient, seeded: _Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []

    def spy(password_hash: str, password: str) -> bool:
        seen.append(threading.current_thread() is threading.main_thread())
        return verify_password(password_hash, password)

    monkeypatch.setattr("app.services.auth.verify_password", spy)
    await _login(http, "nobody@example.test", PW)
    await _login(http, EMAIL, WRONG)
    assert len(seen) == 2
    assert not any(seen)


async def test_same_email_in_two_orgs_logs_into_matching_org(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with sessions() as s:
        s.add(
            User(
                id=uuid.uuid4(),
                organization_id=seeded.org_b.id,
                email=EMAIL,
                password_hash=hash_password(PW_B),
            )
        )
        await s.commit()
    r = await _login(http, EMAIL, PW)
    assert r.status_code == 200
    claims = decode_access_token(get_settings(), r.json()["access_token"])
    assert claims.organization_id == seeded.org_a.id
    r = await _login(http, EMAIL, PW_B)
    assert r.status_code == 200
    claims = decode_access_token(get_settings(), r.json()["access_token"])
    assert claims.organization_id == seeded.org_b.id


async def test_each_login_creates_a_new_refresh_token(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    r1 = await _login(http, EMAIL, PW)
    r2 = await _login(http, EMAIL, PW)
    assert _cookie_value(r1) != _cookie_value(r2)
    rows = await _rows(sessions, seeded.user.id)
    assert len(rows) == 2
    assert rows[0].token_hash != rows[1].token_hash
    assert all(row.revoked_at is None for row in rows)


async def test_password_and_tokens_never_logged(
    http: httpx.AsyncClient, seeded: _Seed, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ok = await _login(http, EMAIL, PW)
    bad = await _login(http, EMAIL, WRONG)
    assert ok.status_code == 200
    assert bad.status_code == 401
    secrets_ = [PW, WRONG, ok.json()["access_token"], _cookie_value(ok)]
    for record in caplog.records:
        text = record.getMessage() + str(record.__dict__)
        assert not any(s in text for s in secrets_)


async def test_login_access_token_works_on_protected_route(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    token = (await _login(http, EMAIL, PW)).json()["access_token"]
    r = await http.get("/api/v1/_t/whoami", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["user_id"] == str(seeded.user.id)


async def test_login_route_registered_on_real_app(http: httpx.AsyncClient) -> None:
    app = create_app()
    try:
        paths = app.openapi()["paths"]
    finally:
        await app.state.db_engine.dispose()
    assert "post" in paths[URL]
    r = await http.get(URL)
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "method_not_allowed"
