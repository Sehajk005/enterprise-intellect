"""Passkey lockout and unlock rate limit against a real database for 1.5.3 (docker compose up -d db)."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.clock import Clock
from app.core.config import get_settings
from app.core.deps import get_clock
from app.core.scope import Scope
from app.core.security import create_access_token, hash_password
from app.models import AuditLog, Base, Organization, User
from app.models.enums import UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.users import PasskeyFailure, UserRepository

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
PASSKEY = "first-admin-passkey"  # pragma: allowlist secret
PASSKEY2 = "second-admin-passkey"  # pragma: allowlist secret
URL = "/api/v1/admin/unlock"
SET_URL = "/api/v1/admin/passkey"
T0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
LOCKED = {"code": "admin_locked", "message": "Admin Mode is locked for 15 minutes.", "details": {}}
RATE_LIMITED = {
    "code": "rate_limited",
    "message": "Too many attempts, try again shortly.",
    "details": {},
}
LOGIN_REQUIRED = {"code": "unauthorized", "message": "Please log in to continue.", "details": {}}
FORBIDDEN = {"code": "forbidden", "message": "You don't have permission to do that.", "details": {}}


def _wrong(n: int) -> dict[str, Any]:
    return {
        "code": "invalid_credentials",
        "message": f"Incorrect passkey ({n} attempts left)",
        "details": {"attempts_left": n},
    }


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    u: User
    ad: User
    ad2: User
    ad3: User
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
    ad3 = _mk(org_a, "admin")
    bd = _mk(org_b, "admin", PASSKEY2)
    async with sessions() as s:
        for obj in (org_a, org_b, u, ad, ad2, ad3, bd):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a=org_a, org_b=org_b, u=u, ad=ad, ad2=ad2, ad3=ad3, bd=bd)


@pytest.fixture
def clock() -> _Clock:
    return _Clock(T0)


@pytest.fixture
def app(db_app: FastAPI, seeded: _Seed, clock: _Clock) -> FastAPI:
    fake: Clock = clock
    db_app.dependency_overrides[get_clock] = lambda: fake
    return db_app


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _token(user: User, role: UserRole = UserRole.USER) -> str:
    return create_access_token(
        get_settings(), user_id=user.id, organization_id=user.organization_id, role=role
    )


def _admin(user: User) -> str:
    return _token(user, UserRole.ADMIN)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _err(resp: httpx.Response) -> dict[str, Any]:
    error: dict[str, Any] = resp.json()["error"]
    return {k: v for k, v in error.items() if k != "request_id"}


async def _unlock(
    http: httpx.AsyncClient, token: str | None, passkey: str = PASSKEY
) -> httpx.Response:
    http.cookies.clear()
    hdrs = _bearer(token) if token else {}
    return await http.post(URL, json={"passkey": passkey}, headers=hdrs)


async def _row(sessions: async_sessionmaker[AsyncSession], user_id: uuid.UUID) -> User:
    async with sessions() as s:
        return (await s.execute(select(User).where(User.id == user_id))).scalar_one()


async def _audits(
    sessions: async_sessionmaker[AsyncSession], action: str | None = None
) -> list[AuditLog]:
    async with sessions() as s:
        stmt = select(AuditLog).order_by(AuditLog.created_at)
        if action:
            stmt = stmt.where(AuditLog.action == action)
        return list((await s.execute(stmt)).scalars().all())


async def _wrongs(http: httpx.AsyncClient, token: str, n: int) -> list[httpx.Response]:
    return [await _unlock(http, token, PASSKEY2) for _ in range(n)]


async def test_ac_1_5_03_five_wrong_then_locked_until_lock_time(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    clock: _Clock,
) -> None:
    token = _admin(seeded.ad)
    for left in (4, 3, 2, 1):
        resp = await _unlock(http, token, PASSKEY2)
        assert resp.status_code == 401
        assert _err(resp) == _wrong(left)
    assert (await _row(sessions, seeded.ad.id)).passkey_failed_attempts == 4
    resp = await _unlock(http, token, PASSKEY2)
    assert resp.status_code == 423
    assert _err(resp) == LOCKED
    row = await _row(sessions, seeded.ad.id)
    assert row.passkey_failed_attempts == 0
    assert row.passkey_locked_until == T0 + timedelta(minutes=15)
    clock.now = T0 + timedelta(minutes=1)
    resp = await _unlock(http, token)
    assert resp.status_code == 423
    assert _err(resp) == LOCKED
    assert "admin_token" not in resp.text
    clock.now = T0 + timedelta(minutes=15) - timedelta(seconds=1)
    assert (await _unlock(http, token)).status_code == 423
    clock.now = T0 + timedelta(minutes=15)
    resp = await _unlock(http, token)
    assert resp.status_code == 200
    assert resp.json()["admin_token"]
    row = await _row(sessions, seeded.ad.id)
    assert row.passkey_failed_attempts == 0
    assert row.passkey_locked_until is None
    assert len(await _audits(sessions, "admin.unlock")) == 1


async def test_fr_1_5_03_every_failure_writes_unlock_failed(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _admin(seeded.ad)
    resp = await _unlock(http, token, PASSKEY2)
    assert resp.status_code == 401
    rows = await _audits(sessions, "admin.unlock_failed")
    assert len(rows) == 1
    row = rows[0]
    assert row.organization_id == seeded.org_a.id
    assert row.actor_user_id == seeded.ad.id
    assert row.detail == {"reason": "wrong_passkey"}
    assert row.request_id == resp.headers["X-Request-ID"]
    assert row.target_document_id is None
    assert row.target_user_id is None
    assert PASSKEY not in str(row.detail)
    assert PASSKEY2 not in str(row.detail)
    last = (await _wrongs(http, token, 4))[-1]
    assert last.status_code == 423
    rows = await _audits(sessions, "admin.unlock_failed")
    assert [r.detail for r in rows] == [{"reason": "wrong_passkey"}] * 5
    assert (await _unlock(http, token)).status_code == 423
    rows = await _audits(sessions, "admin.unlock_failed")
    assert len(rows) == 6
    assert rows[-1].detail == {"reason": "locked"}
    assert await _audits(sessions, "admin.unlock") == []


async def test_fr_1_5_04_success_resets_counter(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _admin(seeded.ad)
    await _wrongs(http, token, 3)
    assert (await _row(sessions, seeded.ad.id)).passkey_failed_attempts == 3
    assert (await _unlock(http, token)).status_code == 200
    assert (await _row(sessions, seeded.ad.id)).passkey_failed_attempts == 0
    for left in (4, 3, 2, 1):
        resp = await _unlock(http, token, PASSKEY2)
        assert resp.status_code == 401
        assert _err(resp) == _wrong(left)
    assert (await _row(sessions, seeded.ad.id)).passkey_locked_until is None


async def test_counter_restarts_after_lock_ends(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    clock: _Clock,
) -> None:
    token = _admin(seeded.ad)
    await _wrongs(http, token, 5)
    assert (await _row(sessions, seeded.ad.id)).passkey_locked_until is not None
    clock.now = T0 + timedelta(minutes=16)
    resp = await _unlock(http, token, PASSKEY2)
    assert resp.status_code == 401
    assert _err(resp) == _wrong(4)
    row = await _row(sessions, seeded.ad.id)
    assert row.passkey_failed_attempts == 1
    assert row.passkey_locked_until is None


async def test_lock_count_and_time_from_env(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PASSKEY_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("PASSKEY_LOCK_MIN", "2")
    get_settings.cache_clear()
    token = _admin(seeded.ad)
    for left in (2, 1):
        resp = await _unlock(http, token, PASSKEY2)
        assert _err(resp) == _wrong(left)
    resp = await _unlock(http, token, PASSKEY2)
    assert resp.status_code == 423
    assert resp.json()["error"]["message"] == "Admin Mode is locked for 2 minutes."
    assert (await _row(sessions, seeded.ad.id)).passkey_locked_until == T0 + timedelta(minutes=2)
    clock.now = T0 + timedelta(minutes=2)
    assert (await _unlock(http, token)).status_code == 200


async def test_parallel_wrong_attempts_lock_exactly_once(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _admin(seeded.ad)
    http.cookies.clear()
    resps = await asyncio.gather(
        *[http.post(URL, json={"passkey": PASSKEY2}, headers=_bearer(token)) for _ in range(5)]
    )
    statuses = sorted(r.status_code for r in resps)
    assert statuses == [401, 401, 401, 401, 423]
    left = {r.json()["error"]["details"]["attempts_left"] for r in resps if r.status_code == 401}
    assert left == {4, 3, 2, 1}
    row = await _row(sessions, seeded.ad.id)
    assert row.passkey_failed_attempts == 0
    assert row.passkey_locked_until == T0 + timedelta(minutes=15)
    rows = await _audits(sessions, "admin.unlock_failed")
    assert len(rows) == 5
    assert all(r.detail == {"reason": "wrong_passkey"} for r in rows)


async def test_fr_1_5_04_per_ip_rate_limit_returns_429(
    http: httpx.AsyncClient,
    app: FastAPI,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    t_ad = _admin(seeded.ad)
    for _ in range(10):
        assert (await _unlock(http, t_ad, "seven77")).status_code == 422
    resp = await _unlock(http, t_ad)
    assert resp.status_code == 429
    assert _err(resp) == RATE_LIMITED
    assert "admin_token" not in resp.text
    assert await _audits(sessions) == []
    row = await _row(sessions, seeded.ad.id)
    assert row.passkey_failed_attempts == 0
    assert row.passkey_locked_until is None
    resp = await _unlock(http, _admin(seeded.bd), PASSKEY2)
    assert resp.status_code == 429
    transport = httpx.ASGITransport(app=app, client=("10.0.0.2", 123))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as other:
        assert (await _unlock(other, t_ad)).status_code == 200
    http.cookies.clear()
    resp = await http.post(SET_URL, json={"passkey": PASSKEY}, headers=_bearer(_admin(seeded.ad3)))
    assert resp.status_code == 201


async def test_rate_limit_runs_after_auth_and_role(app: FastAPI, seeded: _Seed) -> None:
    transport = httpx.ASGITransport(app=app, client=("10.0.0.3", 123))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        t_u = _token(seeded.u)
        for _ in range(12):
            resp = await _unlock(c, t_u)
            assert resp.status_code == 403
            assert _err(resp) == FORBIDDEN
        for _ in range(2):
            resp = await _unlock(c, None)
            assert resp.status_code == 401
            assert _err(resp) == LOGIN_REQUIRED
        t_ad = _admin(seeded.ad)
        assert (await _unlock(c, t_ad)).status_code == 200
        for _ in range(9):
            assert (await _unlock(c, t_ad, "seven77")).status_code == 422
        assert (await _unlock(c, t_u)).status_code == 403
        resp = await _unlock(c, t_ad)
        assert resp.status_code == 429
        assert _err(resp) == RATE_LIMITED


async def test_nfr_1_5_01_short_passkey_does_not_count(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    token = _admin(seeded.ad)
    for _ in range(3):
        assert (await _unlock(http, token, "seven77")).status_code == 422
    assert (await _row(sessions, seeded.ad.id)).passkey_failed_attempts == 0
    assert await _audits(sessions) == []
    resp = await _unlock(http, token, PASSKEY2)
    assert _err(resp) == _wrong(4)


async def test_lockout_is_per_account_and_org(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    await _wrongs(http, _admin(seeded.ad), 5)
    assert (await _unlock(http, _admin(seeded.ad2), PASSKEY2)).status_code == 200
    assert (await _unlock(http, _admin(seeded.bd), PASSKEY2)).status_code == 200
    for other in (seeded.ad2, seeded.bd):
        row = await _row(sessions, other.id)
        assert row.passkey_failed_attempts == 0
        assert row.passkey_locked_until is None
    failed = await _audits(sessions, "admin.unlock_failed")
    assert len(failed) == 5
    assert all(r.actor_user_id == seeded.ad.id for r in failed)
    assert all(r.organization_id == seeded.org_a.id for r in failed)
    async with sessions() as s:
        scope_b = Scope(seeded.org_b.id, seeded.bd.id, UserRole.ADMIN)
        rows = await AuditLogRepository(s).list_all(scope_b)
    assert [(r.action, r.actor_user_id) for r in rows] == [("admin.unlock", seeded.bd.id)]


async def test_record_passkey_failure_repository_db(
    seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    scope = Scope(seeded.org_a.id, seeded.ad.id, UserRole.ADMIN)
    lock_until = T0 + timedelta(minutes=2)

    async def record(sc: Scope, now: datetime) -> PasskeyFailure | None:
        async with sessions() as s:
            result = await UserRepository(s).record_passkey_failure(
                sc, now=now, max_attempts=3, lock_until=lock_until
            )
            await s.commit()
            return result

    assert await record(scope, T0) == PasskeyFailure(1, None)
    assert await record(scope, T0) == PasskeyFailure(2, None)
    assert await record(scope, T0) == PasskeyFailure(0, lock_until)
    before = await _row(sessions, seeded.ad.id)
    assert await record(scope, T0) is None
    after = await _row(sessions, seeded.ad.id)
    assert (after.passkey_failed_attempts, after.passkey_locked_until) == (
        before.passkey_failed_attempts,
        before.passkey_locked_until,
    )
    assert await record(scope, lock_until) == PasskeyFailure(1, None)
    row = await _row(sessions, seeded.ad.id)
    assert row.passkey_locked_until is None
    foreign = Scope(seeded.org_b.id, seeded.ad.id, UserRole.ADMIN)
    assert await record(foreign, T0) is None
    assert (await _row(sessions, seeded.ad.id)).passkey_failed_attempts == 1
    for other in (seeded.ad2, seeded.bd, seeded.u):
        row = await _row(sessions, other.id)
        assert row.passkey_failed_attempts == 0
        assert row.passkey_locked_until is None


async def test_reset_passkey_failures_repository_db(
    seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    scope = Scope(seeded.org_a.id, seeded.ad.id, UserRole.ADMIN)

    async def set_state(count: int, locked: datetime | None) -> None:
        async with sessions() as s:
            await s.execute(
                update(User)
                .where(User.id == seeded.ad.id)
                .values(passkey_failed_attempts=count, passkey_locked_until=locked)
            )
            await s.commit()

    async def reset(now: datetime) -> bool:
        async with sessions() as s:
            result = await UserRepository(s).reset_passkey_failures(scope, now=now)
            await s.commit()
            return result

    await set_state(3, None)
    assert await reset(T0) is True
    assert (await _row(sessions, seeded.ad.id)).passkey_failed_attempts == 0
    lock = T0 + timedelta(minutes=10)
    await set_state(2, lock)
    assert await reset(T0) is False
    row = await _row(sessions, seeded.ad.id)
    assert (row.passkey_failed_attempts, row.passkey_locked_until) == (2, lock)
    assert await reset(lock) is True
    row = await _row(sessions, seeded.ad.id)
    assert row.passkey_failed_attempts == 0
    assert row.passkey_locked_until is None


async def test_nfr_1_5_02_no_secrets_logged_on_lockout_paths(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    token = _admin(seeded.ad)
    await _wrongs(http, token, 5)
    assert (await _unlock(http, token)).status_code == 423
    for _ in range(4):
        assert (await _unlock(http, token, "seven77")).status_code == 422
    assert (await _unlock(http, token)).status_code == 429
    stored = (await _row(sessions, seeded.ad.id)).admin_passkey_hash
    secrets = [PASSKEY, PASSKEY2, "seven77", token, stored]
    for record in caplog.records:
        text = record.getMessage() + str(record.__dict__)
        assert not any(s and s in text for s in secrets)
