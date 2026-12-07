"""Spec 2.6.1 tests 28-29 (eval cases EV-10, EV-11): the two repository methods the seed adds."""

# Fixtures are imported from another test module and used by name (pytest fixture pattern).
# ruff: noqa: F811

import uuid
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.scope import Scope
from app.models import Document, Organization, User
from app.models.enums import UserRole
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.vectors import IndexRecord
from app.repositories.base import ScopeMismatchError
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import VectorRepository, personal_namespace_for
from tests.integration.test_seed_demo_reset_db import (  # noqa: F401  (fixtures used by name)
    schema,
    sessions,
)

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
H = "a" * 64
D = "d" * 64
P = "9" * 64


async def _org(sessions: Sessions, name: str, *, users: int = 1) -> tuple[Organization, list[User]]:
    org = Organization(name=name)
    made = [
        User(
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash="x",  # pragma: allowlist secret
            role="admin" if i == 0 else "user",
        )
        for i in range(users)
    ]
    async with sessions() as s:
        s.add(org)
        await s.flush()
        for u in made:
            s.add(u)
        await s.commit()
    return org, made


async def _doc(
    sessions: Sessions,
    org: Organization,
    user: User,
    *,
    content_hash: str = H,
    status: str = "ready",
    version: int = 1,
    scope: str = "kb",
    group: uuid.UUID | None = None,
    namespace: str | None = None,
) -> Document:
    row = Document(
        organization_id=org.id,
        scope=scope,
        owner_user_id=None if scope == "kb" else user.id,
        uploaded_by=user.id,
        filename=f"{uuid.uuid4().hex}.txt",
        mime_type="text/plain",
        size_bytes=3,
        content_hash=content_hash,
        version=version,
        version_group_id=group,
        status=status,
        namespace=namespace or org.active_kb_namespace,
        raw_path=uuid.uuid4().hex,
    )
    async with sessions() as s:
        s.add(row)
        await s.commit()
    return row


def _scope(org: Organization, user: User) -> Scope:
    return Scope(org.id, user.id, UserRole(user.role))


async def _find(sessions: Sessions, scope: Any, content_hash: str) -> Document | None:
    async with sessions() as s:
        return await DocumentRepository(s).find_kb_by_content_hash(scope, content_hash)


# 28 (+ EV-10)
async def test_find_kb_by_content_hash_is_scoped_and_sees_superseded(sessions: Sessions) -> None:
    org_a, users_a = await _org(sessions, "Org A")
    org_b, users_b = await _org(sessions, "Org B")
    a, b = users_a[0], users_b[0]
    v1 = await _doc(sessions, org_a, a, status="superseded", version=1)
    v2 = await _doc(sessions, org_a, a, status="ready", version=2, group=v1.version_group_id)
    await _doc(sessions, org_a, a, content_hash=D, status="deleting")
    await _doc(
        sessions,
        org_a,
        a,
        content_hash=P,
        scope="personal",
        namespace=personal_namespace_for(org_a.id, a.id),
    )
    row_b = await _doc(sessions, org_b, b)

    got = await _find(sessions, _scope(org_a, a), H)
    assert got is not None and got.id == v2.id

    async with sessions() as s:
        await s.execute(update(Document).where(Document.id == v2.id).values(status="deleting"))
        await s.commit()
    got = await _find(sessions, _scope(org_a, a), H)
    assert got is not None and got.id == v1.id

    assert await _find(sessions, _scope(org_a, a), D) is None
    assert await _find(sessions, _scope(org_a, a), P) is None

    got_b = await _find(sessions, _scope(org_b, b), H)
    assert got_b is not None and got_b.id == row_b.id

    with pytest.raises(TypeError):
        await _find(sessions, "not a scope", H)


def _rec() -> list[IndexRecord]:
    return [IndexRecord(id="x#0", values=[0.1, 0.2, 0.3], metadata={"k": 1})]


# 29 (+ EV-11)
async def test_delete_organization_namespaces_is_org_bounded(sessions: Sessions) -> None:
    org_a, (u1, u2) = await _org(sessions, "Org A", users=2)
    org_b, _ = await _org(sessions, "Org B")
    a_kb = org_a.active_kb_namespace
    a_u1 = personal_namespace_for(org_a.id, u1.id)
    a_u2 = personal_namespace_for(org_a.id, u2.id)
    b_kb = org_b.active_kb_namespace
    doc = await _doc(sessions, org_a, u1)
    index = InMemoryVectorIndex(dimension=3)
    for ns in (a_kb, a_u1, b_kb):
        await index.upsert(ns, _rec())

    async with sessions() as s:
        deleted = await VectorRepository(s, index, dimension=3).delete_organization_namespaces(
            _scope(org_a, u1)
        )
    assert sorted(deleted) == sorted([a_kb, a_u1])
    attempted = [c.namespace for c in index.calls_of("delete_namespace")]
    assert a_u2 in attempted
    assert b_kb not in attempted
    assert index.ids(b_kb) == {"x#0"}
    assert a_kb not in index.namespaces and a_u1 not in index.namespaces

    async with sessions() as s:
        await s.execute(update(Document).where(Document.id == doc.id).values(namespace=b_kb))
        await s.commit()
    calls_before = len(index.calls_of("delete_namespace"))
    async with sessions() as s:
        with pytest.raises(ScopeMismatchError):
            await VectorRepository(s, index, dimension=3).delete_organization_namespaces(
                _scope(org_a, u1)
            )
    assert len(index.calls_of("delete_namespace")) == calls_before
    assert index.ids(b_kb) == {"x#0"}
