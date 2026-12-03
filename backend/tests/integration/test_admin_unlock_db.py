"""POST /api/v1/admin/unlock against a real database for 1.5.2 (docker compose up -d db)."""

import logging
import time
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
from app.core.scope import Scope
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import AuditLog, Base, Organization, RefreshToken, User
from app.models.enums import AuditAction, UserRole
from app.repositories.audit_log import AuditLogRepository

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
PASSKEY = "first-admin-passkey"  # pragma: allowlist secret
PASSKEY2 = "second-admin-passkey"  # pragma: allowlist secret
OTHER_SECRET = "another-secret-that-is-at-least-32-chars-long"  # pragma: allowlist secret
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"
URL = "/api/v1/admin/unlock"
SET_URL = "/api/v1/admin/passkey"
LOGIN_REQUIRED = {"code": "unauthorized", "message": "Please log in to continue.", "details": {}}
FORBIDDEN = {"code": "forbidden", "message": "You don't have permission to do that.", "details": {}}


def _wrong(left: int) -> dict[str, Any]:
    return {
        "code": "invalid_credentials",
        "message": f"Incorrect passkey ({left} attempts left)",
        "details": {"attempts_left": left},
    }


NOT_SET = {"code": "conflict", "message": "No admin passkey is set yet.", "details": {}}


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
    bd = _mk(org_b, "admin", PASSKEY2)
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


def _claims(token: str) -> dict[str, Any]:
    claims: dict[str, Any] = jwt.decode(
        token, get_settings().jwt_secret.get_secret_value(), algorithms=["HS256"]
    )
    return claims


async def _login(http: httpx.AsyncClient, user: User) -> str:
    r = await http.post(LOGIN, json={"email": user.email, "password": PW})
    assert r.status_code == 200
    http.cookies.clear()
    token: str = r.json()["access_token"]
    return token


async def _unlock(
    http: httpx.AsyncClient,
    token: str | None,
    passkey: Any = PASSKEY,
    body: Any = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    http.cookies.clear()
    hdrs = dict(_bearer(token)) if token else {}
    hdrs.update(headers or {})
    return await http.post(
        URL, json=body if body is not None else {"passkey": passkey}, headers=hdrs
    )


async def _row(sessions: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> User:
    async with sessions() as s:
        return (await s.execute(select(User).where(User.id == user_id))).scalar_one()


async def _count(sessions: async_sessionmaker[AsyncSession], model: Any) -> int:
    async with sessions() as s:
        return int((await s.execute(select(func.count()).select_from(model))).scalar_one())


async def _audits(
    sessions: async_sessionmaker[AsyncSession], action: str | None = None
) -> list[AuditLog]:
    async with sessions() as s:
        stmt = select(AuditLog).order_by(AuditLog.created_at)
        if action:
            stmt = stmt.where(AuditLog.action == action)
        return list((await s.execute(stmt)).scalars().all())


def _admin(user: User) -> str:
    return _token(user, role=UserRole.ADMIN)


async def test_ac_1_5_02_correct_passkey_returns_admin_token(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    token = await _login(http, seeded.ad)
    t0 = int(time.time())
    resp = await _unlock(http, token)
    t1 = int(time.time())
    assert resp.status_code == 200
    assert "set-cookie" not in resp.headers
    body = resp.json()
    assert body.keys() == {"admin_token", "expires_in"}
    assert body["expires_in"] == 900
    claims = _claims(body["admin_token"])
    assert claims.keys() == {"sub", "org", "scope", "exp"}
    assert claims["sub"] == str(seeded.ad.id)
    assert claims["org"] == str(seeded.org_a.id)
    assert claims["scope"] == "admin"
    assert t0 + 900 <= claims["exp"] <= t1 + 900
    assert jwt.get_unverified_header(body["admin_token"])["alg"] == "HS256"


async def test_ac_1_5_02_wrong_passkey_returns_401(http: httpx.AsyncClient, seeded: _Seed) -> None:
    token = _admin(seeded.ad)
    resp = await _unlock(http, token, PASSKEY2)
    assert resp.status_code == 401
    assert _err(resp) == _wrong(4)
    assert resp.json()["error"]["request_id"]
    assert "admin_token" not in resp.text
    resp = await _unlock(http, token, "x" * 8)
    assert resp.status_code == 401
    assert _err(resp) == _wrong(3)


async def test_fr_1_5_03_unlock_writes_admin_unlock_audit(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _admin(seeded.ad)
    resp = await _unlock(http, token)
    assert resp.status_code == 200
    rows = await _audits(sessions)
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "admin.unlock"
    assert row.organization_id == seeded.org_a.id
    assert row.actor_user_id == seeded.ad.id
    assert row.target_document_id is None
    assert row.target_user_id is None
    assert row.detail == {}
    assert row.request_id == resp.headers["X-Request-ID"]
    text = str(row.detail) + str(row.request_id)
    assert PASSKEY not in text
    assert resp.json()["admin_token"] not in text
    assert (await _unlock(http, token, PASSKEY2)).status_code == 401
    assert len(await _audits(sessions, "admin.unlock")) == 1


@pytest.mark.parametrize("forged", [False, True])
async def test_unlock_user_role_gets_403(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    forged: bool,
) -> None:
    async with sessions() as s:
        await s.execute(
            update(User)
            .where(User.id == seeded.u.id)
            .values(admin_passkey_hash=hash_password(PASSKEY))
        )
        await s.commit()
    token = _token(seeded.u, role=UserRole.ADMIN) if forged else _token(seeded.u)
    resp = await _unlock(http, token, PASSKEY)
    assert resp.status_code == 403
    assert _err(resp) == FORBIDDEN
    assert "admin_token" not in resp.text
    assert await _count(sessions, AuditLog) == 0


async def test_demoted_admin_cannot_unlock(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _admin(seeded.ad)
    async with sessions() as s:
        await s.execute(update(User).where(User.id == seeded.ad.id).values(role="user"))
        await s.commit()
    resp = await _unlock(http, token, PASSKEY)
    assert resp.status_code == 403
    assert _err(resp) == FORBIDDEN
    assert await _count(sessions, AuditLog) == 0


@pytest.mark.parametrize("case", ["none", "garbage", "expired", "tampered", "wrong_org"])
async def test_unlock_requires_valid_access_token(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    case: str,
) -> None:
    ad = seeded.ad
    token = {
        "none": None,
        "garbage": "not-a-jwt",
        "expired": _expired(ad),
        "tampered": _tampered(ad),
        "wrong_org": _token(ad, org_id=seeded.org_b.id, role=UserRole.ADMIN),
    }[case]
    resp = await _unlock(http, token)
    assert resp.status_code == 401
    assert _err(resp) == LOGIN_REQUIRED
    assert await _count(sessions, AuditLog) == 0


async def test_admin_token_is_not_accepted_as_access_token(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    resp = await _unlock(http, _admin(seeded.ad))
    assert resp.status_code == 200
    admin_token = resp.json()["admin_token"]
    resp = await _unlock(http, admin_token)
    assert resp.status_code == 401
    assert _err(resp) == LOGIN_REQUIRED
    resp = await http.get(ME, headers=_bearer(admin_token))
    assert resp.status_code == 401
    assert len(await _audits(sessions)) == 1


async def test_unlock_without_passkey_set_returns_409(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    t_ad2 = _admin(seeded.ad2)
    resp = await _unlock(http, t_ad2, PASSKEY)
    assert resp.status_code == 409
    assert _err(resp) == NOT_SET
    assert await _count(sessions, AuditLog) == 0
    assert (await _row(sessions, seeded.ad2.id)).admin_passkey_hash is None
    http.cookies.clear()
    resp = await http.post(SET_URL, json={"passkey": PASSKEY}, headers=_bearer(t_ad2))
    assert resp.status_code == 201
    assert (await _unlock(http, t_ad2, PASSKEY)).status_code == 200
    async with sessions() as s:
        await s.execute(update(User).where(User.id == seeded.ad.id).values(admin_passkey_hash=None))
        await s.commit()
    resp = await _unlock(http, _admin(seeded.ad), PASSKEY)
    assert resp.status_code == 409
    assert _err(resp) == NOT_SET


async def test_nfr_1_5_01_unlock_bad_body_422(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    token = _admin(seeded.ad)
    http.cookies.clear()
    responses = [
        await http.post(URL, json=body, headers=_bearer(token))
        for body in ({"passkey": "seven77"}, {}, {"passkey": None})
    ]
    responses.append(
        await http.post(
            URL,
            content=b'{"passkey":"abcdefgh\\ud800"}',
            headers={**_bearer(token), "Content-Type": "application/json"},
        )
    )
    for resp in responses:
        assert resp.status_code == 422
        error = resp.json()["error"]
        assert error["code"] == "validation_error"
        assert error["details"]["fields"][0]["field"] == "body.passkey"
        assert "seven77" not in resp.text
    assert await _count(sessions, AuditLog) == 0
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_unlock_scope_isolation(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    resp = await _unlock(http, _admin(seeded.ad), PASSKEY2)
    assert resp.status_code == 401
    assert _err(resp) == _wrong(4)
    resp = await _unlock(http, _admin(seeded.ad2), PASSKEY2)
    assert resp.status_code == 409
    assert _err(resp) == NOT_SET
    resp = await _unlock(http, _admin(seeded.bd), PASSKEY2)
    assert resp.status_code == 200
    claims = _claims(resp.json()["admin_token"])
    assert claims["sub"] == str(seeded.bd.id)
    assert claims["org"] == str(seeded.org_b.id)
    rows = await _audits(sessions, "admin.unlock")
    assert len(rows) == 1
    assert rows[0].organization_id == seeded.org_b.id
    assert rows[0].actor_user_id == seeded.bd.id
    async with sessions() as s:
        scope_a = Scope(seeded.org_a.id, seeded.ad.id, UserRole.ADMIN)
        rows_a = await AuditLogRepository(s).list_all(scope_a)
    assert [(r.action, r.actor_user_id) for r in rows_a] == [("admin.unlock_failed", seeded.ad.id)]


async def test_unlock_changes_no_user_or_token_rows(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = await _login(http, seeded.ad)

    async def snap() -> tuple[Any, ...]:
        r = await _row(sessions, seeded.ad.id)
        return (r.admin_passkey_hash, r.password_hash, r.role, r.must_change_password)

    before, tokens = await snap(), await _count(sessions, RefreshToken)
    assert (await _unlock(http, token, PASSKEY2)).status_code == 401
    assert (await _unlock(http, token, PASSKEY)).status_code == 200
    assert await snap() == before
    assert await _count(sessions, RefreshToken) == tokens


async def test_nfr_1_5_02_passkey_and_admin_token_never_logged(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    t_ad, t_ad2, t_u = _admin(seeded.ad), _admin(seeded.ad2), _token(seeded.u)
    ok = await _unlock(http, t_ad, PASSKEY)
    assert ok.status_code == 200
    assert (await _unlock(http, t_ad, PASSKEY2)).status_code == 401
    assert (await _unlock(http, t_ad, "seven77")).status_code == 422
    assert (await _unlock(http, t_u, PASSKEY)).status_code == 403
    assert (await _unlock(http, t_ad2, PASSKEY)).status_code == 409
    stored = (await _row(sessions, seeded.ad.id)).admin_passkey_hash
    secrets = [PASSKEY, PASSKEY2, "seven77", ok.json()["admin_token"], t_ad, t_ad2, t_u, stored]
    for record in caplog.records:
        text = record.getMessage() + str(record.__dict__)
        assert not any(s and s in text for s in secrets)


async def test_unlock_route_registered_on_role_router(seeded: _Seed) -> None:
    app = create_app()
    spec = app.openapi()
    op = spec["paths"][URL]["post"]
    ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("/PasskeyIn")
    assert op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/AdminTokenOut"
    )
    paths = {getattr(r, "path", "") for r in admin_session_module.router.routes}
    assert "/admin/unlock" in paths
    deps = admin_session_module.router.dependencies
    assert any(isinstance(d, DependsParam) and d.dependency is require_admin_role for d in deps)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        resp = await c.get(URL, headers=_bearer(_admin(seeded.ad)))
    assert resp.status_code == 405
    assert resp.json()["error"]["code"] == "method_not_allowed"


async def test_unlock_long_request_id_truncated_in_audit(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    rid = "a" * 128
    resp = await _unlock(http, _admin(seeded.ad), headers={"X-Request-ID": rid})
    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == rid
    rows = await _audits(sessions)
    assert len(rows) == 1
    assert rows[0].request_id == "a" * 64


async def test_audit_repository_record_db(
    seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    scope_a = Scope(seeded.org_a.id, seeded.ad.id, UserRole.ADMIN)
    scope_b = Scope(seeded.org_b.id, seeded.bd.id, UserRole.ADMIN)
    async with sessions() as s:
        repo = AuditLogRepository(s)
        row = await repo.record(scope_a, AuditAction.ADMIN_UNLOCK, request_id="r1")
        await s.commit()
        assert row.organization_id == seeded.org_a.id
        assert row.actor_user_id == seeded.ad.id
        assert row.action == "admin.unlock"
        assert row.detail == {}
        assert row.request_id == "r1"
        assert row.created_at is not None
        await repo.record(scope_b, AuditAction.ADMIN_UNLOCK)
        await s.commit()
        only_a = await repo.list_all(scope_a)
        assert [r.id for r in only_a] == [row.id]
