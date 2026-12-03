"""POST /api/v1/admin/passkey against a real database for 1.5.1 (docker compose up -d db)."""

import asyncio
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
from fastapi.params import Depends as DependsParam
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.api.v1 import admin_session as admin_session_module
from app.core.config import get_settings
from app.core.deps import require_admin_role
from app.core.security import create_access_token, hash_password, verify_password
from app.main import create_app
from app.models import AuditLog, Base, Organization, RefreshToken, User
from app.models.enums import UserRole

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
PASSKEY = "first-admin-passkey"  # pragma: allowlist secret
PASSKEY2 = "second-admin-passkey"  # pragma: allowlist secret
OTHER_SECRET = "another-secret-that-is-at-least-32-chars-long"  # pragma: allowlist secret
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"
URL = "/api/v1/admin/passkey"
LOGIN_REQUIRED = {"code": "unauthorized", "message": "Please log in to continue.", "details": {}}
FORBIDDEN = {"code": "forbidden", "message": "You don't have permission to do that.", "details": {}}
ALREADY_SET = {"code": "conflict", "message": "An admin passkey is already set.", "details": {}}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    u: User
    ad: User
    ad2: User
    bd: User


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
    bd = _mk(org_b, "admin")
    async with sessions() as s:
        for obj in (org_a, org_b, u, ad, ad2, bd):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a=org_a, org_b=org_b, u=u, ad=ad, ad2=ad2, bd=bd)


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


def _err(resp: httpx.Response) -> dict[str, Any]:
    error: dict[str, Any] = resp.json()["error"]
    return {k: v for k, v in error.items() if k != "request_id"}


async def _login(http: httpx.AsyncClient, user: User) -> str:
    r = await http.post(LOGIN, json={"email": user.email, "password": PW})
    assert r.status_code == 200
    http.cookies.clear()
    token: str = r.json()["access_token"]
    return token


async def _set(
    http: httpx.AsyncClient, token: str | None, passkey: Any = PASSKEY, body: Any = None
) -> httpx.Response:
    http.cookies.clear()
    headers = _bearer(token) if token else {}
    return await http.post(
        URL, json=body if body is not None else {"passkey": passkey}, headers=headers
    )


async def _row(sessions: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> User:
    async with sessions() as s:
        return (await s.execute(select(User).where(User.id == user_id))).scalar_one()


async def _count(sessions: async_sessionmaker[AsyncSession], model: Any) -> int:
    async with sessions() as s:
        return int((await s.execute(select(func.count()).select_from(model))).scalar_one())


async def test_ac_1_5_01_admin_sets_once_then_409(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = await _login(http, seeded.ad2)
    resp = await _set(http, token, PASSKEY)
    assert resp.status_code == 201
    assert resp.content == b""
    assert "set-cookie" not in resp.headers
    row = await _row(sessions, seeded.ad2.id)
    assert row.admin_passkey_hash and row.admin_passkey_hash.startswith("$argon2id$")
    assert verify_password(row.admin_passkey_hash, PASSKEY) is True
    assert row.passkey_failed_attempts == 0
    assert row.passkey_locked_until is None
    stored = row.admin_passkey_hash
    resp = await _set(http, token, PASSKEY2)
    assert resp.status_code == 409
    assert _err(resp) == ALREADY_SET
    assert resp.json()["error"]["request_id"]
    row = await _row(sessions, seeded.ad2.id)
    assert row.admin_passkey_hash == stored
    assert verify_password(stored, PASSKEY2) is False


@pytest.mark.parametrize("forged", [False, True])
async def test_ac_1_5_01_user_gets_403(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    forged: bool,
) -> None:
    token = _token(seeded.u, role=UserRole.ADMIN) if forged else _token(seeded.u)
    resp = await _set(http, token, PASSKEY)
    assert resp.status_code == 403
    assert _err(resp) == FORBIDDEN
    assert (await _row(sessions, seeded.u.id)).admin_passkey_hash is None


async def test_ac_1_5_01_admin_with_existing_passkey_gets_409(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    before = (await _row(sessions, seeded.ad.id)).admin_passkey_hash
    resp = await _set(http, _token(seeded.ad, role=UserRole.ADMIN), PASSKEY2)
    assert resp.status_code == 409
    assert _err(resp) == ALREADY_SET
    after = (await _row(sessions, seeded.ad.id)).admin_passkey_hash
    assert after == before
    assert after and verify_password(after, PASSKEY)


async def test_nfr_1_5_01_short_or_missing_passkey_422(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _token(seeded.ad2, role=UserRole.ADMIN)
    for body in ({"passkey": "seven77"}, {}, {"passkey": None}):
        resp = await http.post(URL, json=body, headers=_bearer(token))
        assert resp.status_code == 422
        error = resp.json()["error"]
        assert error["code"] == "validation_error"
        assert error["details"]["fields"][0]["field"] == "body.passkey"
        assert "seven77" not in resp.text
    assert (await _row(sessions, seeded.ad2.id)).admin_passkey_hash is None
    resp = await _set(http, token, "eight888")
    assert resp.status_code == 201


@pytest.mark.parametrize("case", ["none", "garbage", "expired", "tampered"])
async def test_set_passkey_requires_valid_access_token(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    case: str,
) -> None:
    token = {
        "none": None,
        "garbage": "not-a-jwt",
        "expired": _expired(seeded.ad2),
        "tampered": _tampered(seeded.ad2),
    }[case]
    resp = await _set(http, token, PASSKEY)
    assert resp.status_code == 401
    assert _err(resp) == LOGIN_REQUIRED
    assert (await _row(sessions, seeded.ad2.id)).admin_passkey_hash is None


async def test_set_passkey_scope_isolation(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    ad_before = (await _row(sessions, seeded.ad.id)).admin_passkey_hash
    resp = await _set(http, _token(seeded.bd, role=UserRole.ADMIN), PASSKEY)
    assert resp.status_code == 201
    assert (await _row(sessions, seeded.bd.id)).admin_passkey_hash is not None
    assert (await _row(sessions, seeded.ad2.id)).admin_passkey_hash is None
    assert (await _row(sessions, seeded.ad.id)).admin_passkey_hash == ad_before
    resp = await _set(
        http, _token(seeded.ad2, org_id=seeded.org_b.id, role=UserRole.ADMIN), PASSKEY
    )
    assert resp.status_code == 401
    assert (await _row(sessions, seeded.ad2.id)).admin_passkey_hash is None


async def test_demoted_admin_gets_403(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _token(seeded.ad2, role=UserRole.ADMIN)
    async with sessions() as s:
        await s.execute(update(User).where(User.id == seeded.ad2.id).values(role="user"))
        await s.commit()
    resp = await _set(http, token, PASSKEY)
    assert resp.status_code == 403
    assert _err(resp) == FORBIDDEN
    assert (await _row(sessions, seeded.ad2.id)).admin_passkey_hash is None


async def test_concurrent_first_sets_one_wins(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _token(seeded.ad2, role=UserRole.ADMIN)
    headers = _bearer(token)
    r1, r2 = await asyncio.gather(
        http.post(URL, json={"passkey": PASSKEY}, headers=headers),
        http.post(URL, json={"passkey": PASSKEY2}, headers=headers),
    )
    assert sorted([r1.status_code, r2.status_code]) == [201, 409]
    winner, loser = (PASSKEY, PASSKEY2) if r1.status_code == 201 else (PASSKEY2, PASSKEY)
    stored = (await _row(sessions, seeded.ad2.id)).admin_passkey_hash
    assert stored
    assert verify_password(stored, winner) is True
    assert verify_password(stored, loser) is False


async def test_nfr_1_5_02_passkey_never_logged(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    t_ad2 = _token(seeded.ad2, role=UserRole.ADMIN)
    t_bd = _token(seeded.bd, role=UserRole.ADMIN)
    t_u = _token(seeded.u)
    assert (await _set(http, t_ad2, PASSKEY)).status_code == 201
    assert (await _set(http, t_ad2, PASSKEY2)).status_code == 409
    assert (await _set(http, t_bd, "seven77")).status_code == 422
    assert (await _set(http, t_u, PASSKEY2)).status_code == 403
    stored = (await _row(sessions, seeded.ad2.id)).admin_passkey_hash
    secrets = [PASSKEY, PASSKEY2, "seven77", t_ad2, t_bd, t_u, stored]
    for record in caplog.records:
        text = record.getMessage() + str(record.__dict__)
        assert not any(s and s in text for s in secrets)


async def test_behaviour_1_me_reports_passkey_set_after_201(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    headers = _bearer(_token(seeded.ad2, role=UserRole.ADMIN))
    assert (await http.get(ME, headers=headers)).json()["passkey_set"] is False
    assert (await _set(http, _token(seeded.ad2, role=UserRole.ADMIN))).status_code == 201
    assert (await http.get(ME, headers=headers)).json()["passkey_set"] is True


async def test_edge_db_reset_allows_new_set(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _token(seeded.ad, role=UserRole.ADMIN)
    assert (await _set(http, token, PASSKEY2)).status_code == 409
    async with sessions() as s:
        await s.execute(update(User).where(User.id == seeded.ad.id).values(admin_passkey_hash=None))
        await s.commit()
    assert (await _set(http, token, PASSKEY2)).status_code == 201
    stored = (await _row(sessions, seeded.ad.id)).admin_passkey_hash
    assert stored
    assert verify_password(stored, PASSKEY2) is True
    assert verify_password(stored, PASSKEY) is False


async def test_passkey_route_registered_with_router_level_role_check(seeded: _Seed) -> None:
    app = create_app()
    spec = app.openapi()
    op = spec["paths"][URL]["post"]
    ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("/PasskeyIn")
    schema = spec["components"]["schemas"]["PasskeyIn"]
    assert "passkey" in schema["required"]
    deps = admin_session_module.router.dependencies
    assert any(isinstance(d, DependsParam) and d.dependency is require_admin_role for d in deps)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        resp = await c.get(URL, headers=_bearer(_token(seeded.ad, role=UserRole.ADMIN)))
    assert resp.status_code == 405
    assert resp.json()["error"]["code"] == "method_not_allowed"


async def test_set_passkey_does_not_touch_refresh_tokens_or_audit(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = await _login(http, seeded.ad2)
    before = await _count(sessions, RefreshToken)
    assert (await _set(http, token, PASSKEY)).status_code == 201
    assert await _count(sessions, RefreshToken) == before
    assert await _count(sessions, AuditLog) == 0
