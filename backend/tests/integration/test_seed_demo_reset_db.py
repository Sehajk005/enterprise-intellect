"""Seed --demo-users and --reset against the throwaway Postgres DB (docker compose up -d db)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core import config
from app.core.security import hash_password, verify_password
from app.models import (
    AuditLog,
    Base,
    Chat,
    Document,
    Invite,
    Message,
    Organization,
    RefreshToken,
    UsageLog,
    User,
)
from app.models.enums import UserRole
from scripts import seed
from scripts.seed import ResetResult, SeedError

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
PW = "first-password-123"  # pragma: allowlist secret
ORG = "Acme Test"
EMAIL = "admin@example.com"
GLOBEX = "Globex Corp"
DEMO_EMAILS = {"user_a@example.com", "user_b@example.com", "user_c@example.com"}

EXPECTED_DEMO_STATE = sorted(
    [
        (GLOBEX, "user_c@example.com", "user"),
        (ORG, EMAIL, "admin"),
        (ORG, "user_a@example.com", "user"),
        (ORG, "user_b@example.com", "user"),
    ]
)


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


@pytest.fixture
def seed_env(database_url: str, monkeypatch: pytest.MonkeyPatch) -> config.Settings:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SEED_ORG_NAME", ORG)
    monkeypatch.setenv("SEED_ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", PW)
    config.get_settings.cache_clear()
    return config.load_settings()


def _hash() -> str:
    return uuid.uuid4().hex + uuid.uuid4().hex


def _soon() -> datetime:
    return datetime.now(UTC) + timedelta(days=1)


async def _add(sessions: Sessions, *objects: Base) -> None:
    async with sessions() as s:
        for obj in objects:
            s.add(obj)
            await s.flush()
        await s.commit()


async def _orgs(sessions: Sessions) -> list[Organization]:
    async with sessions() as s:
        return list((await s.scalars(select(Organization).order_by(Organization.name))).all())


async def _users(sessions: Sessions) -> list[tuple[str, str, str]]:
    """(org name, email, role) of every user, sorted."""
    async with sessions() as s:
        rows = await s.execute(
            select(Organization.name, User.email, User.role).join(
                Organization, Organization.id == User.organization_id
            )
        )
        return sorted((r[0], r[1], r[2]) for r in rows)


async def _count(sessions: Sessions, model: Any) -> int:
    async with sessions() as s:
        return int(await s.scalar(select(func.count()).select_from(model)) or 0)


async def _org_with_user(
    sessions: Sessions, name: str, email: str = EMAIL
) -> tuple[Organization, User]:
    org = Organization(name=name)
    await _add(sessions, org)
    user = User(organization_id=org.id, email=email, password_hash=_hash(), role="user")
    await _add(sessions, user)
    return org, user


async def _doc_chat_message(sessions: Sessions, org: Organization, user: User) -> None:
    chat = Chat(id=uuid.uuid4(), organization_id=org.id, user_id=user.id, mode="kb")
    await _add(
        sessions,
        Document(
            organization_id=org.id,
            uploaded_by=user.id,
            scope="kb",
            filename="keep.pdf",
            mime_type="application/pdf",
            size_bytes=5,
            content_hash=_hash(),
            namespace=org.active_kb_namespace,
            raw_path="raw/keep",
        ),
        chat,
        Message(id=uuid.uuid4(), chat_id=chat.id, organization_id=org.id, role="user", content="x"),
    )


async def _fill_every_table(sessions: Sessions, org: Organization, user: User) -> None:
    await _doc_chat_message(sessions, org, user)
    await _add(
        sessions,
        Invite(
            organization_id=org.id, code_hash=_hash()[:64], expires_at=_soon(), created_by=user.id
        ),
        RefreshToken(id=uuid.uuid4(), user_id=user.id, token_hash=_hash(), expires_at=_soon()),
        AuditLog(organization_id=org.id, actor_user_id=user.id, action="doc.upload"),
        UsageLog(id=uuid.uuid4(), organization_id=org.id, kind="answer", model="m"),
    )


async def test_demo_users_creates_expected_accounts(
    sessions: Sessions, seed_env: config.Settings
) -> None:
    result = await seed.run(seed_env, demo_users=True)
    orgs = await _orgs(sessions)
    assert sorted(o.name for o in orgs) == [ORG, GLOBEX]
    for o in orgs:
        assert o.active_kb_namespace == f"org_{o.id}_kb"
    assert await _users(sessions) == EXPECTED_DEMO_STATE
    async with sessions() as s:
        demo = list((await s.scalars(select(User).where(User.email.in_(DEMO_EMAILS)))).all())
    assert len(demo) == 3
    for u in demo:
        assert u.admin_passkey_hash is None
        assert u.must_change_password is False
        assert u.password_hash.startswith("$argon2id$")
        assert verify_password(u.password_hash, PW)
    assert len(result.demo_users) == 3
    assert all(d.created for d in result.demo_users)
    assert result.reset is None


async def test_demo_users_is_idempotent(sessions: Sessions, seed_env: config.Settings) -> None:
    first = await seed.run(seed_env, demo_users=True)
    second = await seed.run(seed_env, demo_users=True)
    assert len(await _orgs(sessions)) == 2
    assert await _count(sessions, User) == 4
    assert all(not d.created for d in second.demo_users)
    assert [(d.organization_id, d.user_id) for d in second.demo_users] == [
        (d.organization_id, d.user_id) for d in first.demo_users
    ]


async def test_reset_demo_users_yields_exactly_the_expected_state(
    sessions: Sessions, seed_env: config.Settings
) -> None:
    first = await seed.run(seed_env, demo_users=True)
    old_orgs = await _orgs(sessions)
    old_ids = {o.id for o in old_orgs}
    old_namespaces = {o.active_kb_namespace for o in old_orgs}
    primary = next(o for o in old_orgs if o.name == ORG)
    globex = next(o for o in old_orgs if o.name == GLOBEX)
    admin = User(id=first.admin_id, organization_id=primary.id, email=EMAIL, password_hash="x")
    user_c = User(
        id=first.demo_users[2].user_id,
        organization_id=globex.id,
        email="user_c@example.com",
        password_hash="x",
    )
    await _add(
        sessions,
        User(organization_id=primary.id, email="extra@example.com", password_hash=_hash()),
    )
    await _fill_every_table(sessions, primary, admin)
    await _fill_every_table(sessions, globex, user_c)
    dup_org, _dup_user = await _org_with_user(sessions, ORG, "dup@example.com")
    ltd_org, ltd_user = await _org_with_user(sessions, "Acme Test Ltd", EMAIL)
    await _doc_chat_message(sessions, ltd_org, ltd_user)
    old_ids.add(dup_org.id)

    result = await seed.run(seed_env, reset=True, demo_users=True)

    orgs = await _orgs(sessions)
    assert sorted(o.name for o in orgs) == sorted(["Acme Test Ltd", GLOBEX, ORG])
    assert not ({o.id for o in orgs} & old_ids)
    new_namespaces = {o.active_kb_namespace for o in orgs if o.name != "Acme Test Ltd"}
    assert not (new_namespaces & old_namespaces)
    assert await _users(sessions) == sorted(
        [*EXPECTED_DEMO_STATE, ("Acme Test Ltd", EMAIL, "user")]
    )
    async with sessions() as s:
        for model in (Document, Chat, Message):
            owners = set((await s.scalars(select(model.organization_id))).all())
            assert owners == {ltd_org.id}
    empty_models: tuple[Any, ...] = (Invite, RefreshToken, AuditLog, UsageLog)
    for model in empty_models:
        assert await _count(sessions, model) == 0
    assert result.reset == ResetResult(organizations_deleted=3, users_deleted=6)


async def test_reset_leaves_other_orgs_untouched(
    sessions: Sessions, seed_env: config.Settings
) -> None:
    await seed.run(seed_env, demo_users=True)
    ltd, ltd_user = await _org_with_user(sessions, "Acme Test Ltd")
    other, other_user = await _org_with_user(sessions, "Other", "o@example.com")
    for org, user in ((ltd, ltd_user), (other, other_user)):
        await _doc_chat_message(sessions, org, user)
    org_ids = [ltd.id, other.id]

    async def snapshot() -> list[str]:
        async with sessions() as s:
            rows: list[Any] = []
            for stmt in (
                select(User.id, User.password_hash, User.role).where(
                    User.organization_id.in_(org_ids)
                ),
                select(Document.id, Document.filename, Document.content_hash).where(
                    Document.organization_id.in_(org_ids)
                ),
                select(Chat.id).where(Chat.organization_id.in_(org_ids)),
                select(Message.id).where(Message.organization_id.in_(org_ids)),
            ):
                rows.extend(tuple(r) for r in await s.execute(stmt))
            return sorted(str(r) for r in rows)

    before = await snapshot()
    assert len(before) == 8
    await seed.run(seed_env, reset=True, demo_users=True)
    assert await snapshot() == before


async def test_reset_without_demo_users_keeps_only_org_and_admin(
    sessions: Sessions, seed_env: config.Settings
) -> None:
    await seed.run(seed_env, demo_users=True)
    result = await seed.run(seed_env, reset=True)
    assert [o.name for o in await _orgs(sessions)] == [ORG]
    assert await _users(sessions) == [(ORG, EMAIL, "admin")]
    assert result.demo_users == ()


async def test_reset_on_empty_db(sessions: Sessions, seed_env: config.Settings) -> None:
    result = await seed.run(seed_env, reset=True, demo_users=True)
    assert result.reset == ResetResult(0, 0)
    assert await _users(sessions) == EXPECTED_DEMO_STATE


async def test_failure_during_reset_run_rolls_back_the_deletes(
    sessions: Sessions, seed_env: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed.run(seed_env, demo_users=True)
    org_ids = {o.id for o in await _orgs(sessions)}
    async with sessions() as s:
        user_ids = set((await s.scalars(select(User.id))).all())

    def boom(password: str) -> str:
        raise RuntimeError("hash failed")

    monkeypatch.setattr(seed, "hash_password", boom)
    with pytest.raises(RuntimeError):
        await seed.run(seed_env, reset=True, demo_users=True)
    assert {o.id for o in await _orgs(sessions)} == org_ids
    async with sessions() as s:
        assert set((await s.scalars(select(User.id))).all()) == user_ids


async def test_existing_demo_user_is_not_changed(
    sessions: Sessions, seed_env: config.Settings
) -> None:
    original = hash_password("some-other-password-1")  # pragma: allowlist secret
    org = Organization(name=ORG)
    await _add(sessions, org)
    await _add(
        sessions,
        User(
            organization_id=org.id,
            email="user_a@example.com",
            password_hash=original,
            role=UserRole.ADMIN.value,
        ),
    )
    result = await seed.run(seed_env, demo_users=True)
    by_key = {d.key: d for d in result.demo_users}
    assert by_key["user_a"].created is False
    assert by_key["user_a"].role == UserRole.ADMIN
    assert by_key["user_b"].created and by_key["user_c"].created
    async with sessions() as s:
        row = await s.scalar(select(User).where(User.email == "user_a@example.com"))
    assert row is not None
    assert row.role == "admin"
    assert row.password_hash == original


@pytest.mark.parametrize(
    ("org_name", "admin_email"),
    [(GLOBEX, EMAIL), (ORG, "user_c@example.com")],
)
async def test_bad_options_write_nothing(
    sessions: Sessions,
    seed_env: config.Settings,
    monkeypatch: pytest.MonkeyPatch,
    org_name: str,
    admin_email: str,
) -> None:
    monkeypatch.setenv("SEED_ORG_NAME", org_name)
    monkeypatch.setenv("SEED_ADMIN_EMAIL", admin_email)
    config.get_settings.cache_clear()
    with pytest.raises(SeedError):
        await seed.run(config.load_settings(), demo_users=True)
    assert await _count(sessions, Organization) == 0
    assert await _count(sessions, User) == 0


async def test_concurrent_reset_demo_runs_end_in_the_expected_state(
    sessions: Sessions, seed_env: config.Settings
) -> None:
    await seed.run(seed_env, demo_users=True)
    await asyncio.gather(
        seed.run(seed_env, reset=True, demo_users=True),
        seed.run(seed_env, reset=True, demo_users=True),
    )
    assert len(await _orgs(sessions)) == 2
    assert await _users(sessions) == EXPECTED_DEMO_STATE
