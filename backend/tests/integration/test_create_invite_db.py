"""POST /admin/invites against a real database for 1.6.1 (docker compose up -d db)."""

import logging
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_clock, require_admin_session
from app.core.security import (
    create_access_token,
    create_admin_token,
    hash_invite_code,
    hash_password,
)
from app.main import create_app
from app.models import AuditLog, Base, Invite, Organization, User
from app.models.enums import AuditAction, UserRole
from app.repositories.audit_log import AuditLogRepository

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
PASSKEY = "first-admin-passkey"  # pragma: allowlist secret
PASSKEY2 = "second-admin-passkey"  # pragma: allowlist secret
PASSKEY_B = "org-b-admin-passkey"  # pragma: allowlist secret
LOGIN = "/api/v1/auth/login"
UNLOCK = "/api/v1/admin/unlock"
PASSKEY_URL = "/api/v1/admin/passkey"
INVITES = "/api/v1/admin/invites"
T = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
DAY = timedelta(days=1)
CODE_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{4}(-[0-9A-HJKMNP-TV-Z]{4}){5}-[0-9A-HJKMNP-TV-Z]{2}$")
LOGIN_REQUIRED = {"code": "unauthorized", "message": "Please log in to continue.", "details": {}}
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
async def app(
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


async def _count(sessions: async_sessionmaker[AsyncSession], model: Any) -> int:
    async with sessions() as s:
        return int((await s.execute(select(func.count()).select_from(model))).scalar_one())


async def _invites(sessions: async_sessionmaker[AsyncSession]) -> list[Invite]:
    async with sessions() as s:
        return list((await s.execute(select(Invite).order_by(Invite.created_at))).scalars())


async def _audits(sessions: async_sessionmaker[AsyncSession], action: str) -> list[AuditLog]:
    async with sessions() as s:
        stmt = select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.created_at)
        return list((await s.execute(stmt)).scalars())


async def _admin(http: httpx.AsyncClient, user: User, passkey: str = PASSKEY) -> dict[str, str]:
    access = await _login(http, user)
    admin = await _unlock(http, access, passkey)
    return _h(access, admin)


async def _post(
    http: httpx.AsyncClient, headers: dict[str, str], body: Any = None
) -> httpx.Response:
    http.cookies.clear()
    return await http.post(INVITES, json={} if body is None else body, headers=headers)


def _variants(code: str, code_hash: str) -> list[str]:
    norm = code.replace("-", "")
    return [code, norm, code.lower(), norm.lower(), code_hash]


async def test_ac_1_6_01_admin_creates_invite_db_holds_only_hash(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    headers = await _admin(http, seeded.ad)
    r = await _post(http, headers)
    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body) == {"code", "expires_at"}
    assert CODE_RE.match(body["code"])
    rows = await _invites(sessions)
    assert len(rows) == 1
    row = rows[0]
    assert row.code_hash == hash_invite_code(body["code"])
    assert row.organization_id == seeded.org_a.id
    assert row.created_by == seeded.ad.id
    assert row.used_by is None
    assert row.used_at is None
    async with sessions() as s:
        text_row = (await s.execute(text("SELECT i::text FROM invites i"))).scalar_one()
    for variant in _variants(body["code"], "")[:4]:
        assert variant not in text_row


async def test_ac_1_6_01_expiry_defaults_to_7_days(
    app: FastAPI,
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    app.dependency_overrides[get_clock] = lambda: lambda: T
    headers = await _admin(http, seeded.ad)
    for body in ({}, {"expires_in_days": None}):
        r = await _post(http, headers, body)
        assert r.status_code == 201
        assert datetime.fromisoformat(r.json()["expires_at"]) == T + 7 * DAY
    assert [i.expires_at for i in await _invites(sessions)] == [T + 7 * DAY] * 2


async def test_ac_1_6_01_expiry_accepts_1_to_30(
    app: FastAPI,
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    app.dependency_overrides[get_clock] = lambda: lambda: T
    headers = await _admin(http, seeded.ad)
    for days in (1, 30):
        r = await _post(http, headers, {"expires_in_days": days})
        assert r.status_code == 201
        assert datetime.fromisoformat(r.json()["expires_at"]) == T + days * DAY
    assert sorted(i.expires_at for i in await _invites(sessions)) == [T + DAY, T + 30 * DAY]


async def test_edge_expiry_outside_1_to_30_returns_422(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    headers = await _admin(http, seeded.ad)
    audits_before = await _count(sessions, AuditLog)
    for v in (0, 31, -5, 7.5, "abc", True, "7", 7.0):
        r = await _post(http, headers, {"expires_in_days": v})
        assert r.status_code == 422, v
        error = r.json()["error"]
        assert error["code"] == "validation_error"
        assert error["message"] == "Some fields are missing or invalid."
        assert error["details"]["fields"][0]["field"] == "body.expires_in_days"
    assert await _count(sessions, Invite) == 0
    assert await _count(sessions, AuditLog) == audits_before


async def test_fr_1_6_02_invite_create_is_audited(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    headers = await _admin(http, seeded.ad)
    before = await _count(sessions, AuditLog)
    assert before == 1
    r = await _post(http, headers, {"expires_in_days": 3})
    assert r.status_code == 201
    assert await _count(sessions, AuditLog) == before + 1
    (audit,) = await _audits(sessions, "invite.create")
    (invite,) = await _invites(sessions)
    assert audit.actor_user_id == seeded.ad.id
    assert audit.organization_id == seeded.org_a.id
    assert audit.target_document_id is None
    assert audit.detail["invite_id"] == str(invite.id)
    assert datetime.fromisoformat(audit.detail["invite_expires_at"]) == invite.expires_at
    assert audit.request_id == r.headers["X-Request-ID"]
    flat = str(audit.detail)
    for variant in _variants(r.json()["code"], invite.code_hash):
        assert variant not in flat
    assert "code_hash" not in flat


async def test_ac_1_6_01_each_create_returns_a_new_code_once(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    headers = await _admin(http, seeded.ad)
    c1 = (await _post(http, headers)).json()["code"]
    c2 = (await _post(http, headers)).json()["code"]
    assert c1 != c2
    rows = await _invites(sessions)
    assert len({i.code_hash for i in rows}) == 2
    assert len(await _audits(sessions, "invite.create")) == 2
    http.cookies.clear()
    r = await http.get(INVITES, headers=headers)
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "method_not_allowed"


async def test_iso_06_user_cannot_create_invite(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    access = await _login(http, seeded.u)
    forged = _token(seeded.u, role=UserRole.ADMIN)
    adm = _admin_token(seeded.u)
    for headers in (_h(access), _h(access, adm), _h(forged, adm)):
        r = await _post(http, headers, {"expires_in_days": 7})
        assert r.status_code == 403
        assert _err(r) == SESSION_REQUIRED
    assert await _count(sessions, Invite) == 0
    assert await _count(sessions, AuditLog) == 0


async def test_iso_07_admin_needs_unlocked_session_for_same_user_and_org(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    access = await _login(http, seeded.ad)
    access2 = await _login(http, seeded.ad2)
    tok2 = await _unlock(http, access2, PASSKEY2)
    variants: list[str | None] = [
        None,
        "",
        _expired_admin(seeded.ad),
        tok2,
        _admin_token(seeded.bd),
    ]
    for variant in variants:
        r = await _post(http, _h(access, variant))
        assert r.status_code == 403, variant
        assert _err(r) == SESSION_REQUIRED
    r = await _post(http, {})
    assert r.status_code == 401
    assert _err(r) == LOGIN_REQUIRED
    assert await _count(sessions, Invite) == 0


async def test_scope_invite_bound_to_admin_org_body_ids_ignored(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    access = await _login(http, seeded.bd)
    http.cookies.clear()
    r = await http.post(PASSKEY_URL, json={"passkey": PASSKEY_B}, headers=_h(access))
    assert r.status_code == 201, r.text
    admin = await _unlock(http, access, PASSKEY_B)
    r = await _post(
        http,
        _h(access, admin),
        {
            "expires_in_days": 2,
            "organization_id": str(seeded.org_a.id),
            "created_by": str(seeded.ad.id),
            "role": "admin",
        },
    )
    assert r.status_code == 201, r.text
    assert set(r.json()) == {"code", "expires_at"}
    (row,) = await _invites(sessions)
    assert row.organization_id == seeded.org_b.id
    assert row.created_by == seeded.bd.id
    (audit,) = await _audits(sessions, "invite.create")
    assert audit.organization_id == seeded.org_b.id
    assert audit.actor_user_id == seeded.bd.id


async def test_nfr_1_6_02_invite_code_never_logged(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    headers = await _admin(http, seeded.ad)
    codes = [(await _post(http, headers)).json()["code"] for _ in range(2)]
    forbidden: list[str] = []
    for code in codes:
        forbidden += _variants(code, hash_invite_code(code))
    assert caplog.records
    for rec in caplog.records:
        blob = rec.getMessage() + str(rec.__dict__)
        for item in forbidden:
            assert item not in blob


async def test_invite_and_audit_roll_back_together(
    app: FastAPI,
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await _admin(http, seeded.ad)
    real = AuditLogRepository.record

    async def failing(self: AuditLogRepository, scope: Any, action: Any, **kw: Any) -> Any:
        if action == AuditAction.INVITE_CREATE:
            raise RuntimeError("boom")
        return await real(self, scope, action, **kw)

    monkeypatch.setattr(AuditLogRepository, "record", failing)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as quiet:
        r = await _post(quiet, headers)
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error"
    assert await _count(sessions, Invite) == 0
    assert await _audits(sessions, "invite.create") == []


def test_invites_route_is_on_session_guarded_admin_router(app: FastAPI) -> None:
    found = [
        r
        for r in iter_route_contexts(app.routes)
        if isinstance(r.original_route, APIRoute)
        and r.path == INVITES
        and "POST" in (r.methods or set())
    ]
    assert len(found) == 1
    route = found[0].original_route
    assert isinstance(route, APIRoute)
    deps = [d.call for d in route.dependant.dependencies]
    assert require_admin_session in deps
