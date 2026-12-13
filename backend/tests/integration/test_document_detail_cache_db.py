"""GET /documents/{id} returns the caller's cached results (spec 4.4.3, docker compose up -d db)."""

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_file_storage_dep
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import Base, Document, Organization, UsageLog, User
from app.models.enums import UserRole
from tests.fakes import FakeLLMProvider, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
ROOT = Path(__file__).resolve().parents[2]
UPLOADS = ROOT / "eval" / "uploads"
SEED = ROOT / "seed_docs"
BRIEF = "Project_Brief_Alpha.pdf"
REPLY = "## Project Alpha\n- Final report due 30 September 2026 (p. 2)"
NOT_FOUND = "This item doesn't exist or you don't have access."
VALID_PTS = [
    {"point": "Final report due 30 September 2026", "page": 2, "section": None},
    {"point": "Budget INR 3,850,000", "page": 3, "section": None},
]
VALID = json.dumps({"points": VALID_PTS})
DOC_KEYS = {
    "id",
    "filename",
    "scope",
    "status",
    "error_message",
    "category",
    "effective_date",
    "version",
    "page_count",
    "uploaded_by_email",
    "chat_id",
    "created_at",
}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    u: User
    v: User
    ad: User
    w: User


@dataclass
class _Env:
    http: httpx.AsyncClient
    app: FastAPI
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed
    llm: FakeLLMProvider

    def h(self, user: User) -> dict[str, str]:
        token = create_access_token(
            get_settings(),
            user_id=user.id,
            organization_id=user.organization_id,
            role=UserRole(user.role),
        )
        return {"Authorization": f"Bearer {token}"}

    async def upload(
        self,
        user: User,
        form: dict[str, str] | None = None,
        path: Path = UPLOADS / BRIEF,
        name: str = BRIEF,
    ) -> uuid.UUID:
        r = await self.http.post(
            "/api/v1/documents",
            headers=self.h(user),
            files={"file": (name, path.read_bytes(), "application/octet-stream")},
            data=form or {},
        )
        assert r.status_code == 202, r.text
        doc_id = uuid.UUID(r.json()["id"])
        assert (await self.row(doc_id)).status == "ready"
        return doc_id

    async def post(
        self, route: str, user: User, doc_id: uuid.UUID, body: Any = None
    ) -> httpx.Response:
        kw: dict[str, Any] = {} if body is None else {"json": body}
        return await self.http.post(
            f"/api/v1/documents/{doc_id}/{route}", headers=self.h(user), **kw
        )

    async def get(self, user: User, doc_id: uuid.UUID | str, query: str = "") -> httpx.Response:
        return await self.http.get(f"/api/v1/documents/{doc_id}{query}", headers=self.h(user))

    async def row(self, doc_id: uuid.UUID) -> Document:
        async with self.sessions() as s:
            return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()

    async def usage_count(self) -> int:
        async with self.sessions() as s:
            return len(list((await s.execute(select(UsageLog))).scalars()))

    async def preset(self, doc_id: uuid.UUID, **values: Any) -> None:
        async with self.sessions() as s:
            await s.execute(update(Document).where(Document.id == doc_id).values(**values))
            await s.commit()

    def counters(self) -> tuple[int, int, int]:
        return (
            len(self.llm.calls),
            len(self.app.state.embedding_provider.calls),
            len(self.app.state.vector_index.calls),
        )

    async def cache(self, user: User) -> uuid.UUID:
        """Upload the brief and generate both results through the real routes."""
        doc_id = await self.upload(user)
        self.llm.script(REPLY, VALID)
        assert (await self.post("summary", user, doc_id)).status_code == 200
        assert (await self.post("key-points", user, doc_id)).status_code == 200
        return doc_id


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

    def mk(org: Organization, role: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role=role,
        )

    u, v, ad, w = mk(org_a, "user"), mk(org_a, "user"), mk(org_a, "admin"), mk(org_b, "user")
    async with sessions() as s:
        for obj in (org_a, org_b, u, v, ad, w):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, u, v, ad, w)


@pytest.fixture
async def env(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[_Env]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    app = create_app()
    storage = TempDirFileStorage(tmp_path / "store")
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    app.state.llm_provider = llm = FakeLLMProvider(temperature=0.9)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(client, app, sessions, seeded, llm)
    finally:
        await app.state.db_engine.dispose()


# BI1 / EV-02
async def test_ac_4_4_03_reopen_returns_cached_results_without_llm(env: _Env) -> None:
    u = env.seed.u
    doc_id = await env.cache(u)
    counters = env.counters()
    usage = await env.usage_count()
    r = await env.get(u, doc_id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"] == {"summary": REPLY, "cached": True, "prompt_version": "summary-v1"}
    assert body["key_points"] == {
        "points": VALID_PTS,
        "cached": True,
        "prompt_version": "keypoints-v1",
    }
    assert env.counters() == counters
    assert await env.usage_count() == usage
    # identical to the following plain POST bodies
    ps = await env.post("summary", u, doc_id)
    pk = await env.post("key-points", u, doc_id)
    assert ps.json() == body["summary"]
    assert pk.json() == body["key_points"]
    assert env.counters() == counters
    assert await env.usage_count() == usage


# BI2 / EV-03
async def test_ready_uncached_document_has_null_results(env: _Env) -> None:
    doc_id = await env.upload(env.seed.u)
    r = await env.get(env.seed.u, doc_id)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == DOC_KEYS | {"summary", "key_points"}
    assert body["summary"] is None and body["key_points"] is None


# BI3 / EV-10
async def test_scope_isolation_cached_results_not_leaked(env: _Env) -> None:
    u = env.seed.u
    doc_id = await env.cache(u)
    calls = len(env.llm.calls)
    for intruder in (env.seed.v, env.seed.w, env.seed.ad):
        r = await env.get(intruder, doc_id)
        assert r.status_code == 404, r.text
        assert r.json()["error"]["code"] == "not_found"
        assert r.json()["error"]["message"] == NOT_FOUND
        assert REPLY not in r.text and "Budget INR" not in r.text and BRIEF not in r.text
    assert len(env.llm.calls) == calls
    again = await env.get(u, doc_id)
    assert again.json()["summary"]["summary"] == REPLY
    assert again.json()["key_points"]["points"] == VALID_PTS


# EV-11
async def test_query_string_ids_cannot_select_another_users_cache(env: _Env) -> None:
    u, v = env.seed.u, env.seed.v
    u_id = await env.upload(u)
    await env.preset(u_id, summary="U-SECRET-SUMMARY", summary_prompt_version="summary-v1")
    v_id = await env.upload(v)
    q = f"?user_id={u.id}&organization_id={env.seed.org_a.id}&doc_id={u_id}"
    r = await env.get(v, v_id, q)
    assert r.status_code == 200, r.text
    assert r.json()["id"] == str(v_id)
    assert r.json()["summary"] is None and r.json()["key_points"] is None
    assert "U-SECRET-SUMMARY" not in r.text


# BI4 / EV-08
async def test_get_hides_cache_when_too_long_or_stale(env: _Env) -> None:
    u = env.seed.u
    doc_id = await env.cache(u)
    await env.preset(doc_id, token_count=get_settings().summary_max_tokens + 1)
    r = await env.get(u, doc_id)
    assert r.json()["summary"] is None and r.json()["key_points"] is None
    await env.preset(doc_id, token_count=10, summary_prompt_version="summary-v0")
    r2 = await env.get(u, doc_id)
    assert r2.json()["summary"] is None
    assert r2.json()["key_points"]["points"] == VALID_PTS


# EV-09
async def test_replace_never_shows_old_cache(env: _Env) -> None:
    u = env.seed.u
    old_id = await env.upload(u, path=SEED / "HR_Leave_Policy_v1.pdf", name="Leave.pdf")
    env.llm.script(REPLY)
    assert (await env.post("summary", u, old_id)).status_code == 200
    calls = len(env.llm.calls)
    new_id = await env.upload(
        u, form={"on_conflict": "replace"}, path=SEED / "HR_Leave_Policy_v2.pdf", name="Leave.pdf"
    )
    assert new_id != old_id
    old = await env.get(u, old_id)
    assert old.status_code == 404, old.text
    assert old.json()["error"]["code"] == "not_found"
    assert REPLY not in old.text
    new = await env.get(u, new_id)
    assert new.status_code == 200
    assert new.json()["summary"] is None and new.json()["key_points"] is None
    assert len(env.llm.calls) == calls
