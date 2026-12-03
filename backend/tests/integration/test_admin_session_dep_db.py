"""require_admin_session against a real database for 1.5.4 (docker compose up -d db)."""

import logging
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.api.v1 import admin as admin_module
from app.core.config import get_settings
from app.core.deps import AdminSessionDep
from app.core.security import create_access_token, create_admin_token, hash_password
from app.main import create_app
from app.models import AuditLog, Base, Organization, RefreshToken, User
from app.models.enums import UserRole

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
PASSKEY = "first-admin-passkey"  # pragma: allowlist secret
PASSKEY2 = "second-admin-passkey"  # pragma: allowlist secret
OTHER_SECRET = "another-secret-that-is-at-least-32-chars-long"  # pragma: allowlist secret
LOGIN = "/api/v1/auth/login"
UNLOCK = "/api/v1/admin/unlock"
PASSKEY_URL = "/api/v1/admin/passkey"
PROBE = "/api/v1/admin/_t/probe"
WHOAMI = "/api/v1/admin/_t/whoami"
ROLE_ONLY = {PASSKEY_URL, UNLOCK}
LOGIN_REQUIRED = {"code": "unauthorized", "message": "Please log in to continue.", "details": {}}
FORBIDDEN = {"code": "forbidden", "message": "You don't have permission to do that.", "details": {}}
SESSION_REQUIRED = {
    "code": "admin_session_required",
    "message": "Unlock Admin Mode to continue.",
    "details": {},
}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    u: User
    ad: User
    ad2: User
    bd: User


class _ProbeIn(BaseModel):
    name: str = Field(min_length=1)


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
    ad2 = _mk(org_a, "admin", PASSKEY2)
    bd = _mk(org_b, "admin")
    async with sessions() as s:
        for obj in (org_a, org_b, u, ad, ad2, bd):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a=org_a, org_b=org_b, u=u, ad=ad, ad2=ad2, bd=bd)


@pytest.fixture
def probe_routes() -> Iterator[None]:
    router = admin_module.router
    before = list(router.routes)

    async def probe_get() -> dict[str, bool]:
        return {"ok": True}

    async def probe_post(body: _ProbeIn) -> dict[str, bool]:
        return {"ok": True}

    async def whoami(admin: AdminSessionDep) -> dict[str, str]:
        return {
            "user_id": str(admin.scope.user_id),
            "organization_id": str(admin.scope.organization_id),
            "role": admin.scope.role.value,
        }

    try:
        router.add_api_route("/_t/probe", probe_get, methods=["GET"])
        router.add_api_route("/_t/probe", probe_post, methods=["POST"])
        router.add_api_route("/_t/whoami", whoami, methods=["GET"])
        yield
    finally:
        router.routes[:] = before


@pytest.fixture
async def app(
    probe_routes: None,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
) -> AsyncIterator[FastAPI]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    application = create_app()
    try:
        yield application
    finally:
        await application.state.db_engine.dispose()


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


def _admin_token(
    user: User, *, org_id: uuid.UUID | None = None, now: datetime | None = None
) -> str:
    return create_admin_token(
        get_settings(),
        user_id=user.id,
        organization_id=org_id or user.organization_id,
        now=now,
    )


def _expired_admin(user: User) -> str:
    ttl = timedelta(minutes=get_settings().admin_token_ttl_min)
    return _admin_token(user, now=datetime.now(UTC) - ttl - timedelta(seconds=10))


def _err(resp: httpx.Response) -> dict[str, Any]:
    error: dict[str, Any] = resp.json()["error"]
    return {k: v for k, v in error.items() if k != "request_id"}


def _h(access: str | None, admin: str | None = None) -> dict[str, str]:
    headers: dict[str, str] = {}
    if access is not None:
        headers["Authorization"] = f"Bearer {access}"
    if admin is not None:
        headers["X-Admin-Token"] = admin
    return headers


async def _login(http: httpx.AsyncClient, user: User) -> str:
    r = await http.post(LOGIN, json={"email": user.email, "password": PW})
    assert r.status_code == 200
    http.cookies.clear()
    token: str = r.json()["access_token"]
    return token


async def _unlock(http: httpx.AsyncClient, access: str, passkey: str) -> str:
    http.cookies.clear()
    r = await http.post(UNLOCK, json={"passkey": passkey}, headers=_h(access))
    assert r.status_code == 200, r.text
    token: str = r.json()["admin_token"]
    return token


def _admin_routes(app: FastAPI) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for route in iter_route_contexts(app.routes):
        if (
            not isinstance(route.original_route, APIRoute)
            or route.path is None
            or not route.path.startswith("/api/v1/admin")
        ):
            continue
        path = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), route.path)
        for method in sorted((route.methods or set()) - {"HEAD", "OPTIONS"}):
            pairs.append((path, method))
    return pairs


async def _count(sessions: async_sessionmaker[AsyncSession], model: Any) -> int:
    async with sessions() as s:
        return int((await s.execute(select(func.count()).select_from(model))).scalar_one())


async def _row(sessions: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> User:
    async with sessions() as s:
        return (await s.execute(select(User).where(User.id == user_id))).scalar_one()


async def test_ac_1_5_04_unlocked_admin_reaches_admin_route(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    access = await _login(http, seeded.ad)
    admin = await _unlock(http, access, PASSKEY)
    r = await http.get(PROBE, headers=_h(access, admin))
    assert r.status_code == 200
    assert r.json() == {"ok": True}
    r = await http.post(PROBE, json={"name": "x"}, headers=_h(access, admin))
    assert r.status_code == 200
    r = await http.get(WHOAMI, headers=_h(access, admin))
    assert r.status_code == 200
    assert r.json() == {
        "user_id": str(seeded.ad.id),
        "organization_id": str(seeded.org_a.id),
        "role": "admin",
    }


async def test_ac_1_5_04_iso_06_user_gets_403_on_every_admin_route(
    app: FastAPI,
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    access = await _login(http, seeded.u)
    forged = _token(seeded.u, role=UserRole.ADMIN)
    adm = _admin_token(seeded.u)
    pairs = _admin_routes(app)
    assert len(pairs) >= 5
    for path, method in pairs:
        for headers in (_h(access), _h(access, adm), _h(forged, adm)):
            http.cookies.clear()
            r = await http.request(method, path, json={}, headers=headers)
            assert r.status_code == 403, (path, method)
            expected = FORBIDDEN if path in ROLE_ONLY else SESSION_REQUIRED
            assert _err(r) == expected, (path, method)
    assert await _count(sessions, AuditLog) == 0
    assert (await _row(sessions, seeded.u.id)).admin_passkey_hash is None


async def test_ac_1_5_04_iso_07_admin_without_valid_admin_token_gets_403(
    app: FastAPI, http: httpx.AsyncClient, seeded: _Seed
) -> None:
    access = await _login(http, seeded.ad)
    access2 = await _login(http, seeded.ad2)
    tok_ad2 = await _unlock(http, access2, PASSKEY2)
    variants: list[str | None] = [
        None,
        "",
        _expired_admin(seeded.ad),
        tok_ad2,
        _admin_token(seeded.bd),
    ]
    pairs = [(p, m) for p, m in _admin_routes(app) if p not in ROLE_ONLY]
    assert pairs
    for path, method in pairs:
        for variant in variants:
            http.cookies.clear()
            r = await http.request(method, path, json={}, headers=_h(access, variant))
            assert r.status_code == 403, (path, method, variant)
            assert _err(r) == SESSION_REQUIRED
            assert r.json()["error"]["request_id"]
            assert "ok" not in r.json()


async def test_admin_token_variants_rejected(http: httpx.AsyncClient, seeded: _Seed) -> None:
    access = await _login(http, seeded.ad)
    ad = seeded.ad
    valid = _admin_token(ad)
    claims = jwt.decode(valid, options={"verify_signature": False})
    variants = [
        jwt.encode(claims, OTHER_SECRET, algorithm="HS256"),
        jwt.encode(claims, key="", algorithm="none"),
        jwt.encode(
            {**claims, "scope": "user"},
            get_settings().jwt_secret.get_secret_value(),
            algorithm="HS256",
        ),
        access,
        _admin_token(ad, org_id=seeded.org_b.id),
        f"Bearer {valid}",
        "garbage",
    ]
    for variant in variants:
        http.cookies.clear()
        r = await http.get(PROBE, headers=_h(access, variant))
        assert r.status_code == 403, variant
        assert _err(r) == SESSION_REQUIRED
    http.cookies.clear()
    http.cookies.set("X-Admin-Token", valid)
    r = await http.get(PROBE, headers=_h(access))
    http.cookies.clear()
    assert r.status_code == 403
    assert _err(r) == SESSION_REQUIRED


async def test_behaviour_4_admin_token_expires_after_ttl(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    access = await _login(http, seeded.ad)
    ttl = timedelta(minutes=get_settings().admin_token_ttl_min)
    assert ttl == timedelta(minutes=15)
    now = datetime.now(UTC)
    young = _admin_token(seeded.ad, now=now - ttl + timedelta(seconds=60))
    old = _admin_token(seeded.ad, now=now - ttl - timedelta(seconds=10))
    assert (await http.get(PROBE, headers=_h(access, young))).status_code == 200
    r = await http.get(PROBE, headers=_h(access, old))
    assert r.status_code == 403
    assert _err(r) == SESSION_REQUIRED


async def test_edge_demoted_admin_with_admin_token_gets_403(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    access = await _login(http, seeded.ad)
    admin = await _unlock(http, access, PASSKEY)
    assert (await http.get(PROBE, headers=_h(access, admin))).status_code == 200
    async with sessions() as s:
        await s.execute(update(User).where(User.id == seeded.ad.id).values(role="user"))
        await s.commit()
    r = await http.get(PROBE, headers=_h(access, admin))
    assert r.status_code == 403
    assert _err(r) == SESSION_REQUIRED


async def test_access_token_still_required(http: httpx.AsyncClient, seeded: _Seed) -> None:
    admin = _admin_token(seeded.ad)
    r = await http.get(PROBE, headers=_h(None, admin))
    assert r.status_code == 401
    assert _err(r) == LOGIN_REQUIRED
    r = await http.get(PROBE, headers=_h(_expired(seeded.ad), admin))
    assert r.status_code == 401
    assert _err(r) == LOGIN_REQUIRED
    r = await http.get(PROBE, headers=_h(admin, admin))
    assert r.status_code == 401
    assert _err(r) == LOGIN_REQUIRED


async def test_session_check_runs_before_body_validation(
    http: httpx.AsyncClient, seeded: _Seed
) -> None:
    access = await _login(http, seeded.ad)
    r = await http.post(PROBE, json={}, headers=_h(access))
    assert r.status_code == 403
    assert _err(r) == SESSION_REQUIRED
    r = await http.post(PROBE, json={}, headers=_h(access, _admin_token(seeded.ad)))
    assert r.status_code == 422
    error = r.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"]["fields"][0]["field"] == "body.name"


async def test_role_only_routes_need_no_admin_token(http: httpx.AsyncClient, seeded: _Seed) -> None:
    bd_access = await _login(http, seeded.bd)
    r = await http.post(PASSKEY_URL, json={"passkey": PASSKEY}, headers=_h(bd_access))
    assert r.status_code == 201
    ad_access = await _login(http, seeded.ad)
    r = await http.post(UNLOCK, json={"passkey": PASSKEY}, headers=_h(ad_access))
    assert r.status_code == 200
    assert r.json()["admin_token"]


async def test_cross_org_admin_tokens_rejected(http: httpx.AsyncClient, seeded: _Seed) -> None:
    bd_access = await _login(http, seeded.bd)
    r = await http.post(PASSKEY_URL, json={"passkey": PASSKEY}, headers=_h(bd_access))
    assert r.status_code == 201
    bd_admin = await _unlock(http, bd_access, PASSKEY)
    r = await http.get(WHOAMI, headers=_h(bd_access, bd_admin))
    assert r.status_code == 200
    assert r.json()["organization_id"] == str(seeded.org_b.id)
    ad_access = await _login(http, seeded.ad)
    ad_admin = await _unlock(http, ad_access, PASSKEY)
    r = await http.get(WHOAMI, headers=_h(ad_access, bd_admin))
    assert r.status_code == 403
    assert _err(r) == SESSION_REQUIRED
    r = await http.get(WHOAMI, headers=_h(bd_access, ad_admin))
    assert r.status_code == 403
    assert _err(r) == SESSION_REQUIRED


async def test_nfr_1_5_02_admin_token_never_logged(
    http: httpx.AsyncClient, seeded: _Seed, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    access = await _login(http, seeded.ad)
    access2 = await _login(http, seeded.ad2)
    tok = await _unlock(http, access, PASSKEY)
    tok2 = await _unlock(http, access2, PASSKEY2)
    expired = _expired_admin(seeded.ad)
    expired_access = _expired(seeded.ad)
    secrets_used = [
        tok,
        tok2,
        expired,
        expired_access,
        access,
        access2,
        "garbage",
        PASSKEY,
        PASSKEY2,
    ]
    assert (await http.get(PROBE, headers=_h(access, tok))).status_code == 200
    for variant in (None, expired, tok2, "garbage"):
        r = await http.get(PROBE, headers=_h(access, variant))
        assert r.status_code == 403
    assert (await http.get(PROBE, headers=_h(expired_access, tok))).status_code == 401
    for rec in caplog.records:
        text = rec.getMessage() + str(rec.__dict__)
        for secret in secrets_used:
            assert secret not in text
    assert [
        r
        for r in caplog.records
        if r.name == "app.errors" and getattr(r, "code", None) == "admin_session_required"
    ]


async def test_admin_session_check_writes_nothing(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    access = await _login(http, seeded.ad)
    admin = await _unlock(http, access, PASSKEY)

    async def snap() -> tuple[Any, ...]:
        row = await _row(sessions, seeded.ad.id)
        return (
            row.passkey_failed_attempts,
            row.passkey_locked_until,
            row.admin_passkey_hash,
            await _count(sessions, RefreshToken),
            await _count(sessions, AuditLog),
        )

    before = await snap()
    assert before[4] == 1
    assert (await http.get(PROBE, headers=_h(access, admin))).status_code == 200
    for variant in (None, "", _expired_admin(seeded.ad), "garbage"):
        assert (await http.get(PROBE, headers=_h(access, variant))).status_code == 403
    assert await snap() == before
