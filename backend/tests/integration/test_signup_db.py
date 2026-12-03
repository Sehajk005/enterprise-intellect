"""POST /auth/signup against a real database for 1.6.2 (docker compose up -d db)."""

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
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_clock
from app.core.scope import Scope
from app.core.security import (
    generate_invite_code,
    hash_invite_code,
    hash_password,
    verify_password,
)
from app.main import create_app
from app.models import Base, Invite, Organization, User
from app.models.enums import UserRole
from app.repositories.invites import InviteRepository
from app.repositories.users import UserRepository

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
SHORT = "short-9-x"  # pragma: allowlist secret
SIGNUP = "/api/v1/auth/signup"
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"
T = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
DAY = timedelta(days=1)
INVALID = {
    "code": "invite_invalid",
    "message": "This invite code is invalid or has expired",
    "details": {},
}
TAKEN = {
    "code": "email_taken",
    "message": "An account with this email already exists",
    "details": {},
}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    ad: User
    bd: User
    taken: User
    other: User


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

    def _mk(org: Organization, role: str, email: str | None = None) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=email or f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role=role,
        )

    ad = _mk(org_a, "admin")
    bd = _mk(org_b, "admin")
    taken = _mk(org_a, "user", "taken@example.test")
    other = _mk(org_b, "user", "shared@example.test")
    async with sessions() as s:
        for obj in (org_a, org_b, ad, bd, taken, other):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a=org_a, org_b=org_b, ad=ad, bd=bd, taken=taken, other=other)


@pytest.fixture
async def app(
    database_url: str, monkeypatch: pytest.MonkeyPatch, seeded: _Seed
) -> AsyncIterator[FastAPI]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    application = create_app()
    application.dependency_overrides[get_clock] = lambda: lambda: T
    try:
        yield application
    finally:
        await application.state.db_engine.dispose()


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _err(resp: httpx.Response) -> dict[str, Any]:
    error: dict[str, Any] = resp.json()["error"]
    return {k: v for k, v in error.items() if k != "request_id"}


async def _invite(
    sessions: async_sessionmaker[AsyncSession],
    seeded: _Seed,
    org: Organization | None = None,
    *,
    expires_at: datetime = T + 7 * DAY,
    used: bool = False,
) -> str:
    org = org or seeded.org_a
    admin = seeded.ad if org.id == seeded.org_a.id else seeded.bd
    code = generate_invite_code()
    async with sessions() as s:
        s.add(
            Invite(
                organization_id=org.id,
                code_hash=hash_invite_code(code),
                expires_at=expires_at,
                created_by=admin.id,
                used_by=admin.id if used else None,
                used_at=T if used else None,
            )
        )
        await s.commit()
    return code


def _body(code: str, email: str = "new@example.test", **over: Any) -> dict[str, Any]:
    b: dict[str, Any] = {
        "invite_code": code,
        "email": email,
        "password": PW,
        "password_confirm": PW,
    }
    b.update(over)
    return b


async def _post(http: httpx.AsyncClient, body: Any) -> httpx.Response:
    http.cookies.clear()
    return await http.post(SIGNUP, json=body)


async def _count(sessions: async_sessionmaker[AsyncSession], model: Any) -> int:
    async with sessions() as s:
        return int((await s.execute(select(func.count()).select_from(model))).scalar_one())


async def _invite_row(sessions: async_sessionmaker[AsyncSession], code: str) -> Invite:
    async with sessions() as s:
        return (
            await s.execute(select(Invite).where(Invite.code_hash == hash_invite_code(code)))
        ).scalar_one()


async def _user_row(sessions: async_sessionmaker[AsyncSession], uid: Any) -> User:
    async with sessions() as s:
        return (await s.execute(select(User).where(User.id == uuid.UUID(str(uid))))).scalar_one()


async def _login(http: httpx.AsyncClient, email: str, password: str = PW) -> str:
    http.cookies.clear()
    r = await http.post(LOGIN, json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    http.cookies.clear()
    token: str = r.json()["access_token"]
    return token


async def test_ac_1_6_02_valid_code_creates_user_and_spends_invite(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    c = await _invite(sessions, seeded)
    r = await _post(http, _body(c, "New@Example.test"))
    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body) == {"id", "email", "role"}
    assert body["email"] == "new@example.test"
    assert body["role"] == "user"
    assert "set-cookie" not in r.headers
    u = await _user_row(sessions, body["id"])
    assert u.organization_id == seeded.org_a.id
    assert u.role == "user"
    assert u.must_change_password is False
    assert u.admin_passkey_hash is None
    assert u.password_hash.startswith("$argon2id$")
    assert verify_password(u.password_hash, PW)
    inv = await _invite_row(sessions, c)
    assert str(inv.used_by) == body["id"]
    assert inv.used_at == T
    token = await _login(http, "new@example.test")
    me = await http.get(ME, headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["role"] == "user"
    assert me.json()["organization_id"] == str(seeded.org_a.id)


async def test_ac_1_6_03_iso_09_reused_code_invite_invalid(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    c = await _invite(sessions, seeded)
    first = await _post(http, _body(c))
    assert first.status_code == 201
    before = await _count(sessions, User)
    r = await _post(http, _body(c, "second@example.test"))
    assert r.status_code == 400
    assert _err(r) == INVALID
    assert await _count(sessions, User) == before
    assert str((await _invite_row(sessions, c)).used_by) == first.json()["id"]


async def test_ac_1_6_03_iso_09_expired_code_invite_invalid(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    before = await _count(sessions, User)
    for exp in (T - timedelta(seconds=1), T):
        c = await _invite(sessions, seeded, expires_at=exp)
        r = await _post(http, _body(c))
        assert r.status_code == 400
        assert _err(r) == INVALID
        assert (await _invite_row(sessions, c)).used_at is None
    assert await _count(sessions, User) == before


async def test_ac_1_6_03_iso_09_unknown_and_malformed_code_invite_invalid(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    before = await _count(sessions, User)
    for code in (generate_invite_code(), "", "not-a-code", "A" * 27, "O" + "A" * 25):
        r = await _post(http, _body(code))
        assert r.status_code == 400, code
        assert _err(r) == INVALID
    http.cookies.clear()
    raw = (
        '{"invite_code": "' + "\\ud800" * 26 + '", "email": "n@example.test",'
        f' "password": "{PW}", "password_confirm": "{PW}"}}'
    )
    r = await http.post(SIGNUP, content=raw, headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert _err(r) == INVALID
    assert await _count(sessions, User) == before


async def test_ac_1_6_04_iso_08_role_admin_in_body_creates_user(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    c = await _invite(sessions, seeded)
    r = await _post(
        http,
        _body(c, role="admin", organization_id=str(seeded.org_b.id), must_change_password=True),
    )
    assert r.status_code == 201, r.text
    assert r.json()["role"] == "user"
    u = await _user_row(sessions, r.json()["id"])
    assert u.role == "user"
    assert u.organization_id == seeded.org_a.id
    assert u.must_change_password is False
    token = await _login(http, "new@example.test")
    h = {"Authorization": f"Bearer {token}"}
    me = await http.get(ME, headers=h)
    assert me.json()["role"] == "user"
    pk = await http.post("/api/v1/admin/passkey", json={"passkey": "whatever-123"}, headers=h)
    assert pk.status_code == 403
    assert pk.json()["error"]["code"] == "forbidden"


async def test_ac_1_6_05_duplicate_email_409_invite_unused(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    c = await _invite(sessions, seeded)
    before = await _count(sessions, User)
    r = await _post(http, _body(c, " TAKEN@Example.test "))
    assert r.status_code == 409
    assert _err(r) == TAKEN
    inv = await _invite_row(sessions, c)
    assert inv.used_at is None
    assert inv.used_by is None
    assert await _count(sessions, User) == before
    t = await _user_row(sessions, seeded.taken.id)
    assert t.password_hash == seeded.taken.password_hash
    ok = await _post(http, _body(c, "fresh@example.test"))
    assert ok.status_code == 201


async def test_edge_same_email_in_other_org_allowed(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    c = await _invite(sessions, seeded)
    r = await _post(http, _body(c, "shared@example.test"))
    assert r.status_code == 201, r.text
    async with sessions() as s:
        rows = list(
            (await s.execute(select(User).where(User.email == "shared@example.test"))).scalars()
        )
    assert {u.organization_id for u in rows} == {seeded.org_a.id, seeded.org_b.id}
    assert len(rows) == 2
    b_row = next(u for u in rows if u.organization_id == seeded.org_b.id)
    assert b_row.password_hash == seeded.other.password_hash


async def test_edge_code_variants_accepted(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    codes = [await _invite(sessions, seeded) for _ in range(3)]
    variants = [
        codes[0].lower(),
        "  " + codes[1].replace("-", " ") + "  ",
        codes[2].replace("-", ""),
    ]
    for i, v in enumerate(variants):
        r = await _post(http, _body(v, f"v{i}@example.test"))
        assert r.status_code == 201, r.text
    for c in codes:
        assert (await _invite_row(sessions, c)).used_at is not None


async def test_err_password_and_field_rules_422(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    c = await _invite(sessions, seeded)
    before = await _count(sessions, User)
    missing = _body(c)
    del missing["invite_code"]
    cases = [
        (_body(c, password=SHORT, password_confirm=SHORT), "body.password", None),
        (_body(c, password_confirm=PW + "x"), "body.password_confirm", "Passwords do not match"),
        (missing, "body.invite_code", None),
        (_body(c, email="not-an-email"), "body.email", None),
    ]
    for body, field, msg in cases:
        r = await _post(http, body)
        assert r.status_code == 422
        err = r.json()["error"]
        assert err["code"] == "validation_error"
        assert err["message"] == "Some fields are missing or invalid."
        assert err["details"]["fields"][0]["field"] == field
        if msg:
            assert err["details"]["fields"][0]["message"] == msg
        assert PW not in r.text
        assert SHORT not in r.text
        assert c not in r.text
    assert await _count(sessions, User) == before
    assert (await _invite_row(sessions, c)).used_at is None


def _slow_mark_used(monkeypatch: pytest.MonkeyPatch) -> None:
    orig = InviteRepository.mark_used

    async def slow(
        self: InviteRepository, scope: Scope, invite_id: uuid.UUID, *, at: datetime
    ) -> bool:
        await asyncio.sleep(0.3)
        return await orig(self, scope, invite_id, at=at)

    monkeypatch.setattr(InviteRepository, "mark_used", slow)


async def test_nfr_1_6_03_concurrent_signups_one_code_one_wins(
    app: FastAPI,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = await _invite(sessions, seeded)
    _slow_mark_used(monkeypatch)
    before = await _count(sessions, User)
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as c1,
        httpx.AsyncClient(transport=transport, base_url="http://test") as c2,
    ):
        r1, r2 = await asyncio.gather(
            c1.post(SIGNUP, json=_body(c, "c1@example.test")),
            c2.post(SIGNUP, json=_body(c, "c2@example.test")),
        )
    assert {r1.status_code, r2.status_code} == {201, 400}
    loser = r1 if r1.status_code == 400 else r2
    winner = r2 if loser is r1 else r1
    assert _err(loser) == INVALID
    assert await _count(sessions, User) == before + 1
    assert str((await _invite_row(sessions, c)).used_by) == winner.json()["id"]


async def test_concurrent_same_new_email_two_invites_one_409(
    app: FastAPI,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c1c = await _invite(sessions, seeded)
    c2c = await _invite(sessions, seeded)
    _slow_mark_used(monkeypatch)
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as c1,
        httpx.AsyncClient(transport=transport, base_url="http://test") as c2,
    ):
        r1, r2 = await asyncio.gather(
            c1.post(SIGNUP, json=_body(c1c, "same@example.test")),
            c2.post(SIGNUP, json=_body(c2c, "same@example.test")),
        )
    assert {r1.status_code, r2.status_code} == {201, 409}
    loser = r1 if r1.status_code == 409 else r2
    assert _err(loser) == TAKEN
    async with sessions() as s:
        n = (
            await s.execute(
                select(func.count()).select_from(User).where(User.email == "same@example.test")
            )
        ).scalar_one()
    assert n == 1
    spent = [(await _invite_row(sessions, c)).used_at is not None for c in (c1c, c2c)]
    assert sorted(spent) == [False, True]


async def test_nfr_1_6_02_code_and_password_never_logged(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    ok_code = await _invite(sessions, seeded)
    taken_code = await _invite(sessions, seeded)
    unknown = generate_invite_code()
    await _post(http, _body(ok_code))
    await _post(http, _body(unknown, "u@example.test"))
    await _post(http, _body(ok_code, "s@example.test", password=SHORT, password_confirm=SHORT))
    await _post(http, _body(taken_code, "taken@example.test"))
    secrets_ = [PW, SHORT]
    for code in (ok_code, taken_code, unknown):
        norm = code.replace("-", "")
        secrets_ += [code, norm, code.lower(), norm.lower(), hash_invite_code(code)]
    for rec in caplog.records:
        blob = rec.getMessage() + str(rec.__dict__)
        for s in secrets_:
            assert s not in blob


async def test_fr_1_6_03_user_and_invite_roll_back_together(
    app: FastAPI,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = await _invite(sessions, seeded)

    async def boom(*_a: Any, **_k: Any) -> bool:
        raise RuntimeError("boom")

    monkeypatch.setattr(InviteRepository, "mark_used", boom)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post(SIGNUP, json=_body(c, "rb@example.test"))
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error"
    async with sessions() as s:
        found = (
            await s.execute(select(User).where(User.email == "rb@example.test"))
        ).scalar_one_or_none()
    assert found is None
    assert (await _invite_row(sessions, c)).used_at is None


async def test_repo_create_user_duplicate_returns_none_and_session_usable(
    sessions: async_sessionmaker[AsyncSession], seeded: _Seed
) -> None:
    h = hash_password(PW)
    async with sessions() as s:
        repo = UserRepository(s)
        dup = await repo.create_user(
            Scope(seeded.org_a.id, uuid.uuid4(), UserRole.USER),
            email="taken@example.test",
            password_hash=h,
        )
        assert dup is None
        scope = Scope(seeded.org_a.id, uuid.uuid4(), UserRole.USER)
        ok = await repo.create_user(scope, email="ok@example.test", password_hash=h)
        assert ok is not None
        assert ok.role == "user"
        assert ok.organization_id == seeded.org_a.id
        assert ok.id == scope.user_id
        await s.commit()
    row = await _user_row(sessions, scope.user_id)
    assert row.email == "ok@example.test"
