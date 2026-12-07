"""Spec 2.6.1 tests 26-27 (FR-2.6-03; eval cases EV-11, EV-12): ``--reset`` deletes namespaces."""

# Fixtures are imported from another test module and used by name (pytest fixture pattern).
# ruff: noqa: F811

import uuid
from collections.abc import Sequence
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import UpstreamUnavailableError
from app.models import Document, Organization, User
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.vectors import IndexRecord
from scripts import seed
from tests.integration.test_seed_demo_reset_db import (  # noqa: F401  (fixtures used by name)
    GLOBEX,
    ORG,
    schema,
    seed_env,
    sessions,
)
from tests.integration.test_seed_documents_db import Env, _make_env, _subset

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
TXT = "Remote_Work_Guidelines.txt"


def _record(n: int = 1) -> list[IndexRecord]:
    return [IndexRecord(id=f"x#{i}", values=[0.1] * 3072, metadata={"k": i}) for i in range(n)]


class HookedIndex(InMemoryVectorIndex):
    """Records, at every namespace delete, how many seeded organizations still exist."""

    def __init__(self, dimension: int, sessions: Sessions) -> None:
        super().__init__(dimension)
        self._sessions = sessions
        self.orgs_seen: list[int] = []

    async def delete_namespace(self, namespace: str) -> bool:
        async with self._sessions() as s:
            count = await s.scalar(
                select(func.count())
                .select_from(Organization)
                .where(Organization.name.in_([ORG, GLOBEX]))
            )
        self.orgs_seen.append(int(count or 0))
        return await super().delete_namespace(namespace)


async def _populate(
    seed_env: Settings, sessions: Sessions, tmp_path: Path, index: InMemoryVectorIndex
) -> tuple[Env, uuid.UUID, uuid.UUID]:
    """Seed with demo users and the txt, add stray records, and an unrelated organization."""
    env = await _make_env(seed_env, sessions, tmp_path, index, demo_users=True)
    folder, manifest = _subset(tmp_path, [TXT])
    await env.run(manifest, folder)
    async with sessions() as s:
        globex = await s.scalar(select(Organization).where(Organization.name == GLOBEX))
        user_a = await s.scalar(select(User).where(User.email == "user_a@example.com"))
        assert globex is not None and user_a is not None
        await index.upsert(f"org_{env.accounts.organization_id}_user_{user_a.id}", _record())
        await index.upsert(globex.active_kb_namespace, _record())
        ltd = Organization(name="Acme Test Ltd")
        s.add(ltd)
        await s.flush()
        s.add(User(organization_id=ltd.id, email="ltd@example.com", password_hash="x", role="user"))
        await s.commit()
        await index.upsert(ltd.active_kb_namespace, _record())
        return env, globex.id, ltd.id


def _namespaces_of(index: InMemoryVectorIndex, org_ids: Sequence[uuid.UUID]) -> list[str]:
    return [ns for ns in index.namespaces if any(f"org_{o}_" in ns for o in org_ids)]


# 26 (+ EV-11)
async def test_FR_2_6_03_reset_deletes_the_seeded_orgs_namespaces(
    seed_env: Settings, sessions: Sessions, tmp_path: Path
) -> None:
    index = HookedIndex(seed_env.embedding_dim, sessions)
    env, globex_id, ltd_id = await _populate(seed_env, sessions, tmp_path, index)
    seed_org = env.accounts.organization_id
    before = set(index.namespaces)
    assert len(_namespaces_of(index, [seed_org, globex_id])) == 3
    ltd_ns = next(ns for ns in before if f"org_{ltd_id}_" in ns)

    result = await seed.run(seed_env, reset=True, demo_users=True, vector_index=index)

    assert _namespaces_of(index, [seed_org, globex_id]) == []
    assert ltd_ns in index.namespaces
    assert set(result.reset_namespaces) == before - {ltd_ns}
    assert result.reset is not None and result.reset.organizations_deleted == 2
    assert index.orgs_seen and all(n == 2 for n in index.orgs_seen)
    # the old organizations' rows are gone (new ids were created by the re-seed)
    async with sessions() as s:
        old = await s.scalar(select(Organization).where(Organization.id == seed_org))
        docs = await s.scalar(select(func.count()).select_from(Document))
    assert old is None
    assert docs == 0


# 27 (+ EV-12)
async def test_reset_namespace_failure_keeps_rows_and_rerun_resumes(
    seed_env: Settings, sessions: Sessions, tmp_path: Path
) -> None:
    index = InMemoryVectorIndex(seed_env.embedding_dim)
    env, globex_id, _ = await _populate(seed_env, sessions, tmp_path, index)
    seed_org = env.accounts.organization_id

    async def counts() -> tuple[int, int, int]:
        async with sessions() as s:
            return (
                int(await s.scalar(select(func.count()).select_from(Organization)) or 0),
                int(await s.scalar(select(func.count()).select_from(User)) or 0),
                int(await s.scalar(select(func.count()).select_from(Document)) or 0),
            )

    before = await counts()
    index.fail_with = UpstreamUnavailableError()
    with pytest.raises(UpstreamUnavailableError):
        await seed.run(seed_env, reset=True, demo_users=True, vector_index=index)
    assert await counts() == before

    index.fail_with = None
    result = await seed.run(seed_env, reset=True, demo_users=True, vector_index=index)
    assert _namespaces_of(index, [seed_org, globex_id]) == []
    assert result.reset is not None and result.reset.organizations_deleted == 2
    async with sessions() as s:
        assert await s.scalar(select(Organization).where(Organization.id == seed_org)) is None
