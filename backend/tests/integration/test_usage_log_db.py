"""Usage log repository tests for 2.1.2 (docker compose up -d db)."""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from google.genai import types
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.logging import request_id_var
from app.core.scope import Scope
from app.core.usage import UsageEvent
from app.models import Base, Organization, User
from app.models.enums import UsageKind, UserRole
from app.models.usage_log import UsageLog
from app.providers.gemini_embeddings import GeminiEmbeddingProvider
from app.repositories.usage_log import UsageLogRepository

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


@dataclass
class _Orgs:
    org_a: Organization
    org_b: Organization
    a1: User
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


@pytest.fixture
async def orgs(sessions: Sessions) -> _Orgs:
    org_a = Organization(id=uuid.uuid4(), name="Org A")
    org_b = Organization(id=uuid.uuid4(), name="Org B")
    a1 = User(
        id=uuid.uuid4(),
        organization_id=org_a.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash="not-a-real-hash",  # pragma: allowlist secret
    )
    b1 = User(
        id=uuid.uuid4(),
        organization_id=org_b.id,
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash="not-a-real-hash",  # pragma: allowlist secret
    )
    async with sessions() as s:
        for obj in (org_a, org_b, a1, b1):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Orgs(
        org_a=org_a,
        org_b=org_b,
        a1=a1,
        scope_a=Scope(organization_id=org_a.id, user_id=a1.id, role=UserRole.USER),
        scope_b=Scope(organization_id=org_b.id, user_id=b1.id, role=UserRole.USER),
    )


# 30
async def test_usage_log_repository_records_row_from_scope_FR_2_1_04(
    sessions: Sessions, orgs: _Orgs
) -> None:
    event = UsageEvent(UsageKind.EMBED_DOC, "gemini-embedding-2", 120, 0, 85)
    token = request_id_var.set("req-usage-1")
    try:
        async with sessions() as s:
            repo = UsageLogRepository(s)
            await repo.recorder(orgs.scope_a).record(event)
            await repo.record(orgs.scope_a, event, request_id="r" * 100)
            await s.commit()
    finally:
        request_id_var.reset(token)

    async with sessions() as s:
        repo = UsageLogRepository(s)
        rows = await repo.list_all(orgs.scope_a)
        other = await repo.list_all(orgs.scope_b)

    assert len(rows) == 2
    for row in rows:
        assert row.organization_id == orgs.org_a.id
        assert row.user_id == orgs.a1.id
        assert row.kind == "embed_doc"
        assert row.model == "gemini-embedding-2"
        assert row.input_tokens == 120
        assert row.output_tokens == 0
        assert row.latency_ms == 85
    assert {r.request_id for r in rows} == {"req-usage-1", "r" * 64}
    assert other == []


# 31
async def test_gemini_provider_with_mocked_client_writes_usage_rows_FR_2_1_04(
    sessions: Sessions, orgs: _Orgs
) -> None:
    def respond(count: int) -> types.EmbedContentResponse:
        return types.EmbedContentResponse(
            embeddings=[types.ContentEmbedding(values=[0.1] * 8) for _ in range(count)]
        )

    client = MagicMock()
    client.aio.models.embed_content = AsyncMock(side_effect=[respond(2), respond(1), respond(1)])
    provider = GeminiEmbeddingProvider(
        client,
        model="gemini-embedding-2",
        dimension=8,
        doc_instruction="title: none | text: {text}",
        query_instruction="task: search result | query: {text}",
        batch_size=2,
        timeout_s=5,
    )

    async with sessions() as s:
        recorder = UsageLogRepository(s).recorder(orgs.scope_a)
        await provider.embed_documents(["a", "b", "c"], usage=recorder)
        await provider.embed_query("q", usage=recorder)
        await s.commit()

    async with sessions() as s:
        rows: list[Any] = list((await s.scalars(select(UsageLog))).all())

    assert len(rows) == 3
    assert {r.organization_id for r in rows} == {orgs.org_a.id}
    assert sorted(r.kind for r in rows) == ["embed_doc", "embed_doc", "embed_query"]
    assert all(r.model == "gemini-embedding-2" for r in rows)
    assert all(r.input_tokens > 0 for r in rows)
    async with sessions() as s:
        assert await UsageLogRepository(s).list_all(orgs.scope_b) == []
