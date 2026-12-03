"""GET /api/v1/auth/me against a real database for 1.4.6 (docker compose up -d db)."""

import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import Base, Organization, User
from app.models.enums import UserRole

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
PASSKEY = "passkey-horse-battery"  # pragma: allowlist secret
OTHER_SECRET = "another-secret-that-is-at-least-32-chars-long"  # pragma: allowlist secret
LOGIN = "/api/v1/auth/login"
URL = "/api/v1/auth/me"
ME_KEYS = {
    "id",
    "email",
    "role",
    "organization_id",
    "organization_name",
    "passkey_set",
    "must_change_password",
}
LOGIN_REQUIRED = {"code": "unauthorized", "message": "Please log in to continue.", "details": {}}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    u: User
    ad: User
    ad2: User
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

    def _mk(org: Organization, role: str, passkey: str | None = None) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role=role,
            admin_passkey_hash=hash_password(passkey) if passkey else None,
        )

    u = _mk(org_a, "user")
    ad = _mk(org_a, "admin", PASSKEY)
    ad2 = _mk(org_a, "admin")
    w = _mk(org_b, "user")
    async with sessions() as s:
        for obj in (org_a, org_b, u, ad, ad2, w):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a=org_a, org_b=org_b, u=u, ad=ad, ad2=ad2, w=w)


@pytest.fixture
def app(db_app: FastAPI, seeded: _Seed) -> FastAPI:
    return db_app


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _token(
    user: User,
    *,
    org_id: uuid.UUID | None = None,
    role: UserRole = UserRole.USER,
    now: datetime | None = None,
) -> str:
    return create_access_token(
        get_settings(),
        user_id=user.id,
        organization_id=org_id or user.organization_id,
        role=role,
        now=now,
    )


def _expired(user: User) -> str:
    ttl = timedelta(minutes=get_settings().access_token_ttl_min)
    return _token(user, now=datetime.now(UTC) - ttl - timedelta(seconds=10))


def _tampered(user: User) -> str:
    payload = jwt.decode(_token(user), options={"verify_signature": False})
    return jwt.encode(payload, OTHER_SECRET, algorithm="HS256")


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _me(http: httpx.AsyncClient, headers: dict[str, str] | None = None) -> httpx.Response:
    http.cookies.clear()
    return await http.get(URL, headers=headers or {})


def _err(resp: httpx.Response) -> dict[str, Any]:
    error: dict[str, Any] = resp.json()["error"]
    return {k: v for k, v in error.items() if k != "request_id"}


async def _login(http: httpx.AsyncClient, user: User) -> str:
    r = await http.post(LOGIN, json={"email": user.email, "password": PW})
    assert r.status_code == 200
    http.cookies.clear()
    token: str = r.json()["access_token"]
    return token


async def test_ac_1_4_06_me_returns_role_org_name_passkey_set_and_no_hash(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    ad = seeded.ad
    token = await _login(http, ad)
    resp = await _me(http, _bearer(token))
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == ME_KEYS
    assert body == {
        "id": str(ad.id),
        "email": ad.email,
        "role": "admin",
        "organization_id": str(seeded.org_a.id),
        "organization_name": "Org A",
        "passkey_set": True,
        "must_change_password": False,
    }
    assert not any("hash" in k for k in body)
    for secret in (ad.password_hash, ad.admin_passkey_hash, "$argon2", PW, PASSKEY, token):
        assert secret and secret not in resp.text
    assert "set-cookie" not in resp.headers


async def test_me_for_plain_user(http: httpx.AsyncClient, seeded: _Seed) -> None:
    resp = await _me(http, _bearer(_token(seeded.u)))
    assert resp.status_code == 200
    body = resp.json()
    assert body["role"] == "user"
    assert body["organization_name"] == "Org A"
    assert body["organization_id"] == str(seeded.org_a.id)
    assert body["passkey_set"] is False
    assert body["must_change_password"] is False
    assert body["email"] == seeded.u.email


async def test_me_passkey_set_false_without_passkey_or_for_users(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    resp = await _me(http, _bearer(_token(seeded.ad2, role=UserRole.ADMIN)))
    assert resp.status_code == 200
    assert resp.json()["passkey_set"] is False
    async with sessions() as s:
        await s.execute(
            update(User)
            .where(User.id == seeded.u.id)
            .values(admin_passkey_hash=hash_password(PASSKEY))
        )
        await s.commit()
    resp = await _me(http, _bearer(_token(seeded.u)))
    assert resp.status_code == 200
    assert resp.json()["passkey_set"] is False
    assert resp.json()["role"] == "user"


async def test_me_reports_must_change_password(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with sessions() as s:
        await s.execute(
            update(User).where(User.id == seeded.u.id).values(must_change_password=True)
        )
        await s.commit()
    resp = await _me(http, _bearer(_token(seeded.u)))
    assert resp.status_code == 200
    assert resp.json()["must_change_password"] is True


async def test_me_scope_isolation_between_orgs(http: httpx.AsyncClient, seeded: _Seed) -> None:
    b = (await _me(http, _bearer(_token(seeded.w)))).json()
    assert b["organization_id"] == str(seeded.org_b.id)
    assert b["organization_name"] == "Org B"
    a = (await _me(http, _bearer(_token(seeded.u)))).json()
    assert a["organization_id"] == str(seeded.org_a.id)
    assert a["organization_name"] == "Org A"
    resp = await _me(http, _bearer(_token(seeded.u, org_id=seeded.org_b.id)))
    assert resp.status_code == 401
    assert _err(resp) == LOGIN_REQUIRED
    assert "Org B" not in resp.text and "Org A" not in resp.text


async def test_me_role_comes_from_database_not_token(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    resp = await _me(http, _bearer(_token(seeded.u, role=UserRole.ADMIN)))
    assert resp.status_code == 200
    assert resp.json()["role"] == "user"
    assert resp.json()["passkey_set"] is False


@pytest.mark.parametrize("case", ["none", "garbage", "basic", "expired", "tampered"])
async def test_me_requires_valid_access_token(
    http: httpx.AsyncClient, seeded: _Seed, case: str
) -> None:
    headers: dict[str, str] = {
        "none": {},
        "garbage": {"Authorization": "Bearer not-a-jwt"},
        "basic": {"Authorization": "Basic abc"},
        "expired": _bearer(_expired(seeded.u)),
        "tampered": _bearer(_tampered(seeded.u)),
    }[case]
    resp = await _me(http, headers)
    assert resp.status_code == 401
    assert resp.json()["error"]["request_id"]
    assert _err(resp) == LOGIN_REQUIRED
    assert "set-cookie" not in resp.headers


async def test_me_deleted_user_returns_401(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    headers = _bearer(_token(seeded.u))
    assert (await _me(http, headers)).status_code == 200
    async with sessions() as s:
        await s.execute(delete(User).where(User.id == seeded.u.id))
        await s.commit()
    resp = await _me(http, headers)
    assert resp.status_code == 401
    assert _err(resp) == LOGIN_REQUIRED


async def test_me_never_logs_tokens_or_hashes(
    http: httpx.AsyncClient, seeded: _Seed, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    token = await _login(http, seeded.ad)
    assert (await _me(http, _bearer(token))).status_code == 200
    secrets = [token, PW, PASSKEY, seeded.ad.password_hash, seeded.ad.admin_passkey_hash]
    for record in caplog.records:
        text = record.getMessage() + str(record.__dict__)
        assert not any(s and s in text for s in secrets)


async def test_me_route_registered_on_real_app() -> None:
    app = create_app()
    spec = app.openapi()
    op = spec["paths"][URL]["get"]
    ref = op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    schema = spec["components"]["schemas"][ref.rsplit("/", 1)[1]]
    assert ref.endswith("/MeOut")
    assert set(schema["properties"]) == ME_KEYS
    assert set(schema["required"]) == ME_KEYS
    assert schema["properties"]["role"]["enum"] == ["user", "admin"]
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        resp = await c.post(URL)
    assert resp.status_code == 405
    assert resp.json()["error"]["code"] == "method_not_allowed"


async def test_me_org_name_read_from_database(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with sessions() as s:
        await s.execute(
            update(Organization)
            .where(Organization.id == seeded.org_a.id)
            .values(name="Org A Renamed")
        )
        await s.commit()
    resp = await _me(http, _bearer(_token(seeded.u)))
    assert resp.status_code == 200
    assert resp.json()["organization_name"] == "Org A Renamed"
