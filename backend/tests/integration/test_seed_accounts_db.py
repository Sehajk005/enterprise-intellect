"""Seed accounts against the throwaway Postgres DB (docker compose up -d db)."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core import config
from app.core.security import hash_password, verify_password
from app.models import Base, Organization, User
from app.models.enums import UserRole
from scripts import seed
from scripts.seed import SeedError, SeedInput, SeedResult, normalize_seed_input, seed_accounts

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
PW1 = "first-password-123"  # pragma: allowlist secret
PW2 = "second-password-456"  # pragma: allowlist secret
ORG = "Acme Test"
EMAIL = "admin@example.com"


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
def sessions(db_engine: AsyncEngine, schema: None) -> Sessions:
    return async_sessionmaker(db_engine, expire_on_commit=False)


def _data(email: str = EMAIL, password: str = PW1, org: str = ORG) -> SeedInput:
    return normalize_seed_input(org, email, password)


async def seed_once(sessions: Sessions, data: SeedInput) -> SeedResult:
    async with sessions() as session, session.begin():
        return await seed_accounts(session, data)


async def _count(sessions: Sessions, model: type[Organization] | type[User]) -> int:
    async with sessions() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def _users(sessions: Sessions) -> list[User]:
    async with sessions() as session:
        return list((await session.scalars(select(User).order_by(User.created_at))).all())


async def test_first_run_creates_org_and_admin(sessions: Sessions) -> None:
    result = await seed_once(sessions, _data(email="Admin@Example.com"))
    async with sessions() as session:
        orgs = list((await session.scalars(select(Organization))).all())
    assert len(orgs) == 1
    assert orgs[0].name == ORG
    assert orgs[0].active_kb_namespace == f"org_{orgs[0].id}_kb"
    users = await _users(sessions)
    assert len(users) == 1
    user = users[0]
    assert user.organization_id == orgs[0].id
    assert user.role == "admin"
    assert user.email == EMAIL
    assert user.admin_passkey_hash is None
    assert user.passkey_failed_attempts == 0
    assert user.passkey_locked_until is None
    assert user.must_change_password is False
    assert result.organization_created and result.admin_created


async def test_concurrent_seed_runs_create_one_org_and_one_admin(sessions: Sessions) -> None:
    await asyncio.gather(seed_once(sessions, _data()), seed_once(sessions, _data()))
    assert await _count(sessions, Organization) == 1
    assert await _count(sessions, User) == 1


async def test_running_twice_creates_exactly_one_org_and_one_admin(sessions: Sessions) -> None:
    first = await seed_once(sessions, _data())
    second = await seed_once(sessions, _data())
    assert await _count(sessions, Organization) == 1
    assert await _count(sessions, User) == 1
    assert not second.organization_created
    assert not second.admin_created
    assert second.organization_id == first.organization_id
    assert second.admin_id == first.admin_id


async def test_admin_password_hash_verifies(sessions: Sessions) -> None:
    await seed_once(sessions, _data())
    stored = (await _users(sessions))[0].password_hash
    assert stored != PW1
    assert stored.startswith("$argon2id$")
    assert verify_password(stored, PW1) is True
    assert verify_password(stored, "wrong-password-123") is False


async def test_rerun_with_new_password_does_not_change_existing_admin(sessions: Sessions) -> None:
    await seed_once(sessions, _data(password=PW1))
    before = (await _users(sessions))[0].password_hash
    await seed_once(sessions, _data(password=PW2))
    after = (await _users(sessions))[0].password_hash
    assert after == before
    assert verify_password(after, PW1)
    assert not verify_password(after, PW2)


async def test_email_case_and_spaces_do_not_create_a_second_admin(sessions: Sessions) -> None:
    await seed_once(sessions, _data(email="admin@example.com"))
    await seed_once(sessions, _data(email="  ADMIN@Example.com "))
    assert await _count(sessions, User) == 1


async def test_existing_plain_user_is_not_promoted(sessions: Sessions) -> None:
    original = hash_password(PW1)
    async with sessions() as session, session.begin():
        org = Organization(name=ORG)
        session.add(org)
        await session.flush()
        session.add(
            User(
                organization_id=org.id,
                email=EMAIL,
                password_hash=original,
                role=UserRole.USER.value,
            )
        )
    result = await seed_once(sessions, _data(password=PW2))
    assert await _count(sessions, Organization) == 1
    assert await _count(sessions, User) == 1
    user = (await _users(sessions))[0]
    assert user.role == "user"
    assert user.password_hash == original
    assert result.admin_created is False
    assert result.admin_role == UserRole.USER


async def test_other_org_with_same_email_is_untouched(sessions: Sessions) -> None:
    original = hash_password(PW1)
    async with sessions() as session, session.begin():
        other = Organization(name="Other Org")
        session.add(other)
        await session.flush()
        session.add(
            User(
                organization_id=other.id,
                email=EMAIL,
                password_hash=original,
                role=UserRole.USER.value,
            )
        )
    result = await seed_once(sessions, _data(password=PW2))
    assert result.admin_created
    assert await _count(sessions, Organization) == 2
    users = await _users(sessions)
    assert len(users) == 2
    other_user = next(u for u in users if u.organization_id != result.organization_id)
    assert other_user.role == "user"
    assert other_user.password_hash == original
    assert other_user.id != result.admin_id


@pytest.fixture
def seed_env(database_url: str, monkeypatch: pytest.MonkeyPatch) -> config.Settings:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SEED_ORG_NAME", ORG)
    monkeypatch.setenv("SEED_ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", PW1)
    config.get_settings.cache_clear()
    return config.load_settings()


async def test_run_commits_and_is_idempotent_end_to_end(
    sessions: Sessions, seed_env: config.Settings
) -> None:
    first = await seed.run(seed_env)
    second = await seed.run(seed_env)
    assert await _count(sessions, Organization) == 1
    users = await _users(sessions)
    assert len(users) == 1
    assert users[0].role == "admin"
    assert first.admin_created
    assert not second.admin_created
    assert not second.organization_created


async def test_failure_after_org_insert_rolls_back_everything(
    sessions: Sessions, seed_env: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(password: str) -> str:
        raise RuntimeError("hash failed")

    monkeypatch.setattr(seed, "hash_password", boom)
    with pytest.raises(RuntimeError):
        await seed.run(seed_env)
    assert await _count(sessions, Organization) == 0
    assert await _count(sessions, User) == 0

    monkeypatch.setenv("SEED_ADMIN_PASSWORD", "short-9ch")
    config.get_settings.cache_clear()
    with pytest.raises(SeedError):
        await seed.run(config.load_settings())
    assert await _count(sessions, Organization) == 0
