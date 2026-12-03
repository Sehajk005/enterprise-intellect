"""get_current_user against a real database for 1.4.2 (docker compose up -d db)."""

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
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import CurrentUserDep
from app.core.scope import Scope
from app.core.security import create_access_token
from app.models import Base, Organization, User
from app.models.enums import UserRole

pytestmark = pytest.mark.integration

OTHER_SECRET = "another-secret-that-is-at-least-32-chars-long"  # pragma: allowlist secret
STANDARD = {"code": "unauthorized", "message": "Please log in to continue.", "details": {}}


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
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash="not-a-real-hash",  # pragma: allowlist secret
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
        return {
            "user_id": str(current.scope.user_id),
            "organization_id": str(current.scope.organization_id),
            "role": current.scope.role.value,
            "is_scope": isinstance(current.scope, Scope),
            "email": current.user.email,
        }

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


async def _whoami(http: httpx.AsyncClient, headers: dict[str, str] | None = None) -> Any:
    return await http.get("/api/v1/_t/whoami", headers=headers or {})


def _assert_standard_401(resp: httpx.Response) -> None:
    assert resp.status_code == 401
    error = resp.json()["error"]
    assert error["request_id"]
    assert {k: v for k, v in error.items() if k != "request_id"} == STANDARD


async def test_valid_token_resolves_user_and_scope(http: httpx.AsyncClient, seeded: _Seed) -> None:
    resp = await _whoami(http, _bearer(_token(seeded.user)))
    assert resp.status_code == 200
    body = resp.json()
    assert body["user_id"] == str(seeded.user.id)
    assert body["organization_id"] == str(seeded.org_a.id)
    assert body["role"] == "user"
    assert body["is_scope"] is True
    assert body["email"] == seeded.user.email


async def test_missing_token_returns_401(http: httpx.AsyncClient) -> None:
    resp = await _whoami(http)
    _assert_standard_401(resp)
    assert resp.headers["X-Request-ID"]


@pytest.mark.parametrize("header", ["Basic abc", "Bearer ", "Token xyz", "Bearer not-a-jwt"])
async def test_malformed_authorization_header_returns_401(
    http: httpx.AsyncClient, header: str
) -> None:
    _assert_standard_401(await _whoami(http, {"Authorization": header}))


async def test_expired_token_returns_401(http: httpx.AsyncClient, seeded: _Seed) -> None:
    _assert_standard_401(await _whoami(http, _bearer(_expired(seeded.user))))


async def test_tampered_token_returns_401(http: httpx.AsyncClient, seeded: _Seed) -> None:
    _assert_standard_401(await _whoami(http, _bearer(_tampered(seeded.user))))


async def test_deleted_user_token_returns_401(
    http: httpx.AsyncClient, seeded: _Seed, sessions: async_sessionmaker[AsyncSession]
) -> None:
    headers = _bearer(_token(seeded.user))
    assert (await _whoami(http, headers)).status_code == 200
    async with sessions() as s:
        await s.execute(delete(User).where(User.id == seeded.user.id))
        await s.commit()
    _assert_standard_401(await _whoami(http, headers))


async def test_token_org_must_match_user_org(http: httpx.AsyncClient, seeded: _Seed) -> None:
    token = _token(seeded.user, org_id=seeded.org_b.id)
    _assert_standard_401(await _whoami(http, _bearer(token)))


async def test_scope_role_comes_from_database(http: httpx.AsyncClient, seeded: _Seed) -> None:
    resp = await _whoami(http, _bearer(_token(seeded.user, role=UserRole.ADMIN)))
    assert resp.status_code == 200
    assert resp.json()["role"] == "user"


async def test_401_bodies_identical_and_token_never_logged(
    http: httpx.AsyncClient,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    deleted = User(
        id=uuid.uuid4(),
        organization_id=seeded.org_a.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash="not-a-real-hash",  # pragma: allowlist secret
    )
    async with sessions() as s:
        s.add(deleted)
        await s.commit()
    tokens = [_expired(seeded.user), _tampered(seeded.user), _token(deleted)]
    async with sessions() as s:
        await s.execute(delete(User).where(User.id == deleted.id))
        await s.commit()

    responses = [await _whoami(http)]
    responses += [await _whoami(http, _bearer(t)) for t in tokens]
    bodies = []
    for resp in responses:
        assert resp.status_code == 401
        error = resp.json()["error"]
        bodies.append({k: v for k, v in error.items() if k != "request_id"})
        assert not any(t in resp.text for t in tokens)
    assert all(b == bodies[0] for b in bodies)
    for record in caplog.records:
        text = record.getMessage() + str(record.__dict__)
        assert not any(t in text for t in tokens)
