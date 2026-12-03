"""Two-organization isolation tests for 1.2.3 (docker compose up -d db)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.errors import NotFoundError
from app.core.scope import Scope
from app.models import Base, Chat, Organization, User
from app.models.enums import UserRole
from app.repositories.base import BaseRepository, ScopeMismatchError

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


class _UserRepo(BaseRepository[User]):
    model = User


class _ChatRepo(BaseRepository[Chat]):
    model = Chat

    async def list_for_user(self, scope: Scope, user_id: uuid.UUID) -> list[Chat]:
        statement = self._select(scope).where(Chat.user_id == user_id)
        return list((await self._session.scalars(statement)).all())


@dataclass
class _TwoOrgs:
    org_a: Organization
    org_b: Organization
    a1: User
    a2: User
    b1: User
    chats_a: list[Chat]
    chats_b: list[Chat]
    scope_a: Scope
    scope_b: Scope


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


def _user(org: Organization) -> User:
    return User(
        id=uuid.uuid4(),
        organization_id=org.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash="not-a-real-hash",  # pragma: allowlist secret
    )


def _chat(user: User) -> Chat:
    return Chat(id=uuid.uuid4(), organization_id=user.organization_id, user_id=user.id, mode="kb")


@pytest.fixture
async def two_orgs(sessions: Sessions) -> _TwoOrgs:
    org_a = Organization(id=uuid.uuid4(), name="Org A")
    org_b = Organization(id=uuid.uuid4(), name="Org B")
    a1, a2, b1 = _user(org_a), _user(org_a), _user(org_b)
    chats_a = [_chat(a1), _chat(a1)]
    chats_b = [_chat(b1), _chat(b1)]
    async with sessions() as s:
        # No relationships on the models, so insert parents first.
        for obj in (org_a, org_b, a1, a2, b1, *chats_a, *chats_b):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _TwoOrgs(
        org_a=org_a,
        org_b=org_b,
        a1=a1,
        a2=a2,
        b1=b1,
        chats_a=chats_a,
        chats_b=chats_b,
        scope_a=Scope(organization_id=org_a.id, user_id=a1.id, role=UserRole.USER),
        scope_b=Scope(organization_id=org_b.id, user_id=b1.id, role=UserRole.USER),
    )


# I1
async def test_list_all_returns_only_own_org_rows(sessions: Sessions, two_orgs: _TwoOrgs) -> None:
    async with sessions() as s:
        users_a = await _UserRepo(s).list_all(two_orgs.scope_a)
        users_b = await _UserRepo(s).list_all(two_orgs.scope_b)
        chats_a = await _ChatRepo(s).list_all(two_orgs.scope_a)
        chats_b = await _ChatRepo(s).list_all(two_orgs.scope_b)

    assert {u.id for u in users_a} == {two_orgs.a1.id, two_orgs.a2.id}
    assert {u.id for u in users_b} == {two_orgs.b1.id}
    assert {c.id for c in chats_a} == {c.id for c in two_orgs.chats_a}
    assert {c.id for c in chats_b} == {c.id for c in two_orgs.chats_b}


# I2
async def test_get_other_org_row_returns_none(sessions: Sessions, two_orgs: _TwoOrgs) -> None:
    async with sessions() as s:
        repo = _UserRepo(s)
        other_org = await repo.get(two_orgs.scope_a, two_orgs.b1.id)
        same_org = await repo.get(two_orgs.scope_a, two_orgs.a2.id)

    assert other_org is None
    # Same organization, other user: the base repository does not filter by user.
    assert same_org is not None
    assert same_org.id == two_orgs.a2.id


# I3
async def test_get_ignores_identity_map(sessions: Sessions, two_orgs: _TwoOrgs) -> None:
    async with sessions() as s:
        repo = _UserRepo(s)
        # Held in a variable so the row stays in the session's (weak) identity map.
        loaded = await repo.get(two_orgs.scope_b, two_orgs.b1.id)
        assert loaded is not None

        assert await repo.get(two_orgs.scope_a, two_orgs.b1.id) is None


# I4
async def test_get_or_raise_hides_other_org_rows(sessions: Sessions, two_orgs: _TwoOrgs) -> None:
    async with sessions() as s:
        repo = _UserRepo(s)
        with pytest.raises(NotFoundError) as other_org:
            await repo.get_or_raise(two_orgs.scope_a, two_orgs.b1.id)
        with pytest.raises(NotFoundError) as missing:
            await repo.get_or_raise(two_orgs.scope_a, uuid.uuid4())

    for error in (other_org.value, missing.value):
        assert error.code == "not_found"
        assert error.status_code == 404
    assert other_org.value.message == missing.value.message
    assert other_org.value.details == missing.value.details


# I5
async def test_delete_cannot_touch_other_org(sessions: Sessions, two_orgs: _TwoOrgs) -> None:
    chat_id = two_orgs.chats_a[0].id
    async with sessions() as s:
        assert await _UserRepo(s).delete(two_orgs.scope_a, two_orgs.b1.id) is False
        await s.commit()
    async with sessions() as s:
        assert await _UserRepo(s).get(two_orgs.scope_b, two_orgs.b1.id) is not None

    async with sessions() as s:
        assert await _ChatRepo(s).delete(two_orgs.scope_a, chat_id) is True
        await s.commit()
    async with sessions() as s:
        assert await _ChatRepo(s).get(two_orgs.scope_a, chat_id) is None


# I6
async def test_add_stamps_scope_org_and_rejects_mismatch(
    sessions: Sessions, two_orgs: _TwoOrgs
) -> None:
    stamped = User(email="stamped@example.test", password_hash="not-a-real-hash")
    async with sessions() as s:
        returned = await _UserRepo(s).add(two_orgs.scope_a, stamped)
        await s.commit()
    assert returned is stamped
    async with sessions() as s:
        stored = await s.scalar(select(User).where(User.email == "stamped@example.test"))
    assert stored is not None
    assert stored.organization_id == two_orgs.org_a.id

    foreign = User(
        organization_id=two_orgs.org_b.id,
        email="foreign@example.test",
        password_hash="not-a-real-hash",  # pragma: allowlist secret
    )
    async with sessions() as s:
        with pytest.raises(ScopeMismatchError):
            await _UserRepo(s).add(two_orgs.scope_a, foreign)
        assert foreign not in s
        await s.commit()
    async with sessions() as s:
        rows = await s.scalars(select(User).where(User.email == "foreign@example.test"))
        assert rows.all() == []


async def test_add_rejects_loaded_row_repointed_to_own_org(
    sessions: Sessions, two_orgs: _TwoOrgs
) -> None:
    async with sessions() as s:
        repo = _UserRepo(s)
        loaded = await repo.get(two_orgs.scope_b, two_orgs.b1.id)
        assert loaded is not None
        loaded.organization_id = two_orgs.org_a.id

        with pytest.raises(ScopeMismatchError):
            await repo.add(two_orgs.scope_a, loaded)
        await s.rollback()
    async with sessions() as s:
        assert await _UserRepo(s).get(two_orgs.scope_b, two_orgs.b1.id) is not None
        assert await _UserRepo(s).get(two_orgs.scope_a, two_orgs.b1.id) is None


# I7
async def test_subclass_query_built_on_select_keeps_org_filter(
    sessions: Sessions, two_orgs: _TwoOrgs
) -> None:
    async with sessions() as s:
        repo = _ChatRepo(s)
        leaked = await repo.list_for_user(two_orgs.scope_a, two_orgs.b1.id)
        own = await repo.list_for_user(two_orgs.scope_b, two_orgs.b1.id)

    assert leaked == []
    assert {c.id for c in own} == {c.id for c in two_orgs.chats_b}
