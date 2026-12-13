"""Summary / key-points caching and regenerate against a real database (spec 4.3.3).

Needs the db container (docker compose up -d db).
"""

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
from app.core.errors import DOCUMENT_NOT_READY_MESSAGE, UpstreamUnavailableError
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models import Base, Document, Organization, UsageLog, User
from app.models.enums import UserRole
from app.prompts import summary_v1
from tests.fakes import FakeLLMProvider, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
ROOT = Path(__file__).resolve().parents[2]
UPLOADS = ROOT / "eval" / "uploads"
SEED = ROOT / "seed_docs"
BRIEF = "Project_Brief_Alpha.pdf"
REPLY = "## Project Alpha\n- Final report due 30 September 2026 (p. 2)"
NOT_FOUND = "This item doesn't exist or you don't have access."
TOO_LONG = (
    "This document is too long to summarize in this version. You can still ask questions about it."
)
NOT_READY = DOCUMENT_NOT_READY_MESSAGE
DOWN = "The assistant is temporarily unavailable, please try again."
SUM_FAILED = "Couldn't generate a summary, please try again."
KP_FAILED = "Couldn't generate key points, please try again."
VALID_PTS = [
    {"point": "Final report due 30 September 2026", "page": 2, "section": None},
    {"point": "Budget INR 3,850,000", "page": 3, "section": None},
]
VALID = json.dumps({"points": VALID_PTS})
OLD_PT = {"point": "Old", "page": 1, "section": None}
OLD_KP = {"prompt_version": "keypoints-v1", "points": [OLD_PT]}


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    u: User
    v: User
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
        self, user: User, path: Path, form: dict[str, str] | None = None, name: str | None = None
    ) -> uuid.UUID:
        r = await self.http.post(
            "/api/v1/documents",
            headers=self.h(user),
            files={"file": (name or path.name, path.read_bytes(), "application/octet-stream")},
            data=form or {},
        )
        assert r.status_code == 202, r.text
        doc_id = uuid.UUID(r.json()["id"])
        assert (await self.row(doc_id)).status == "ready"
        return doc_id

    async def _post(
        self, route: str, user: User, doc_id: uuid.UUID | str, json_body: Any
    ) -> httpx.Response:
        kw: dict[str, Any] = {} if json_body is None else {"json": json_body}
        return await self.http.post(
            f"/api/v1/documents/{doc_id}/{route}", headers=self.h(user), **kw
        )

    async def summary(
        self, user: User, doc_id: uuid.UUID | str, json: Any = None
    ) -> httpx.Response:
        return await self._post("summary", user, doc_id, json)

    async def kp(self, user: User, doc_id: uuid.UUID | str, json: Any = None) -> httpx.Response:
        return await self._post("key-points", user, doc_id, json)

    async def row(self, doc_id: uuid.UUID) -> Document:
        async with self.sessions() as s:
            return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()

    async def usage(self, kind: str | None = None) -> list[UsageLog]:
        async with self.sessions() as s:
            q = select(UsageLog)
            if kind is not None:
                q = q.where(UsageLog.kind == kind)
            return list((await s.execute(q)).scalars())

    async def preset(self, doc_id: uuid.UUID, **values: Any) -> None:
        async with self.sessions() as s:
            await s.execute(update(Document).where(Document.id == doc_id).values(**values))
            await s.commit()

    async def preset_cache(self, doc_id: uuid.UUID, summary: str = "old") -> None:
        await self.preset(
            doc_id,
            summary=summary,
            summary_prompt_version="summary-v1",
            key_points=OLD_KP,
            key_points_prompt_version="keypoints-v1",
        )

    async def add_doc(
        self, user: User, *, status: str, kb: bool = False, token_count: int = 10
    ) -> uuid.UUID:
        doc_id = uuid.uuid4()
        async with self.sessions() as s:
            s.add(
                Document(
                    id=doc_id,
                    organization_id=user.organization_id,
                    scope="kb" if kb else "personal",
                    owner_user_id=None if kb else user.id,
                    uploaded_by=user.id,
                    filename=f"{doc_id}.txt",
                    mime_type="text/plain",
                    size_bytes=10,
                    content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                    version=1,
                    version_group_id=uuid.uuid4(),
                    status=status,
                    namespace="ns",
                    raw_path="raw",
                    text_path="t",
                    token_count=token_count,
                )
            )
            await s.commit()
        await self.preset_cache(doc_id)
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

    def mk(org: Organization) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role="user",
        )

    u, v, w = mk(org_a), mk(org_a), mk(org_b)
    async with sessions() as s:
        for obj in (org_a, org_b, u, v, w):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, u, v, w)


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
    llm = app.state.llm_provider
    assert isinstance(llm, FakeLLMProvider)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(client, app, sessions, seeded, llm)
    finally:
        await app.state.db_engine.dispose()


def _err(r: httpx.Response) -> dict[str, Any]:
    err: dict[str, Any] = r.json()["error"]
    return err


def _fresh(env: _Env) -> FakeLLMProvider:
    env.app.state.llm_provider = llm = FakeLLMProvider(temperature=0.9)
    return llm


# CI1 (EV-03)
async def test_ac_4_3_03_summary_second_call_cached(env: _Env) -> None:
    u = env.seed.u
    doc_id = await env.upload(u, UPLOADS / BRIEF)
    llm = _fresh(env)
    llm.script(REPLY)
    embeds = len(env.app.state.embedding_provider.calls)
    vectors = len(env.app.state.vector_index.calls)
    first = await env.summary(u, doc_id)
    assert first.status_code == 200 and first.json()["cached"] is False
    second = await env.summary(u, doc_id)
    assert second.status_code == 200, second.text
    assert second.json() == {"summary": REPLY, "cached": True, "prompt_version": "summary-v1"}
    assert len(llm.calls) == 1
    assert len(await env.usage("summary")) == 1
    row = await env.row(doc_id)
    assert (row.summary, row.summary_prompt_version) == (REPLY, "summary-v1")
    assert len(env.app.state.embedding_provider.calls) == embeds
    assert len(env.app.state.vector_index.calls) == vectors


# CI2 (EV-04)
async def test_ac_4_3_03_key_points_second_call_cached(env: _Env) -> None:
    u = env.seed.u
    doc_id = await env.upload(u, UPLOADS / BRIEF)
    llm = _fresh(env)
    llm.script(VALID)
    assert (await env.kp(u, doc_id)).json()["cached"] is False
    want = {"points": VALID_PTS, "cached": True, "prompt_version": "keypoints-v1"}
    second = await env.kp(u, doc_id)
    assert second.status_code == 200 and second.json() == want
    third = await env.kp(u, doc_id, json={"regenerate": False})
    assert third.status_code == 200 and third.json() == want
    assert len(llm.calls) == 1
    assert len(await env.usage("key_points")) == 1


# CI3 (EV-07)
async def test_ac_4_3_03_summary_regenerate_true_calls_llm(env: _Env) -> None:
    u = env.seed.u
    doc_id = await env.upload(u, UPLOADS / BRIEF)
    llm = _fresh(env)
    llm.script(REPLY, "## New")
    assert (await env.summary(u, doc_id)).status_code == 200
    r2 = await env.summary(u, doc_id, json={"regenerate": True})
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"summary": "## New", "cached": False, "prompt_version": "summary-v1"}
    assert len(llm.calls) == 2
    assert len(await env.usage("summary")) == 2
    assert (await env.row(doc_id)).summary == "## New"
    r3 = await env.summary(u, doc_id)
    assert r3.json() == {"summary": "## New", "cached": True, "prompt_version": "summary-v1"}
    assert len(llm.calls) == 2


# CI4 (EV-08)
async def test_ac_4_3_03_key_points_regenerate_true_calls_llm(env: _Env) -> None:
    u = env.seed.u
    doc_id = await env.upload(u, UPLOADS / BRIEF)
    llm = _fresh(env)
    new = {"point": "New", "page": 1, "section": None}
    llm.script(VALID, json.dumps({"points": [new]}))
    assert (await env.kp(u, doc_id)).status_code == 200
    r2 = await env.kp(u, doc_id, json={"regenerate": True})
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"points": [new], "cached": False, "prompt_version": "keypoints-v1"}
    assert len(llm.calls) == 2
    assert len(await env.usage("key_points")) == 2
    assert (await env.row(doc_id)).key_points == {"prompt_version": "keypoints-v1", "points": [new]}
    r3 = await env.kp(u, doc_id)
    assert r3.json() == {"points": [new], "cached": True, "prompt_version": "keypoints-v1"}
    assert len(llm.calls) == 2


# CI5 (EV-13)
async def test_ac_4_3_03_new_prompt_version_invalidates_cache(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    u = env.seed.u
    doc_id = await env.upload(u, UPLOADS / BRIEF)
    await env.preset(
        doc_id,
        summary="old",
        summary_prompt_version="summary-v0",
        key_points={"prompt_version": "keypoints-v0", "points": [OLD_PT]},
        key_points_prompt_version="keypoints-v0",
    )
    llm = _fresh(env)
    llm.script(REPLY, VALID)
    rs = await env.summary(u, doc_id)
    rk = await env.kp(u, doc_id)
    assert rs.json()["cached"] is False and rk.json()["cached"] is False
    assert len(llm.calls) == 2
    row = await env.row(doc_id)
    assert (row.summary, row.summary_prompt_version) == (REPLY, "summary-v1")
    assert row.key_points == {"prompt_version": "keypoints-v1", "points": VALID_PTS}
    assert row.key_points_prompt_version == "keypoints-v1"

    monkeypatch.setattr(summary_v1, "VERSION", "summary-v2")
    llm.script("v2")
    r = await env.summary(u, doc_id)
    assert r.json() == {"summary": "v2", "cached": False, "prompt_version": "summary-v2"}
    assert (await env.row(doc_id)).summary_prompt_version == "summary-v2"
    assert (await env.summary(u, doc_id)).json()["cached"] is True


# CI6 (EV-25)
async def test_regenerate_false_forms_all_use_cache(env: _Env) -> None:
    u = env.seed.u
    doc_id = await env.upload(u, UPLOADS / BRIEF)
    llm = _fresh(env)
    llm.script(REPLY)
    await env.summary(u, doc_id)
    for body in (None, {}, {"regenerate": False}):
        r = await env.summary(u, doc_id, json=body)
        assert r.status_code == 200 and r.json()["cached"] is True
    assert len(llm.calls) == 1


# CI7 (EV-26)
@pytest.mark.parametrize("route", ["summary", "kp"])
@pytest.mark.parametrize(
    "body", [{"regenerate": "maybe"}, {"regenerate": None}, {"regenerate": [True]}, []]
)
async def test_invalid_generate_body_422(env: _Env, route: str, body: Any) -> None:
    u = env.seed.u
    doc_id = await env.upload(u, UPLOADS / BRIEF)
    await env.preset_cache(doc_id)
    llm = _fresh(env)
    r = await getattr(env, route)(u, doc_id, json=body)
    assert r.status_code == 422, r.text
    assert _err(r)["code"] == "validation_error"
    assert llm.calls == []
    row = await env.row(doc_id)
    assert (row.summary, row.key_points) == ("old", OLD_KP)


# CI8 (EV-15)
async def test_scope_isolation_cached_result_not_leaked(env: _Env) -> None:
    u, v, w = env.seed.u, env.seed.v, env.seed.w
    doc_id = await env.upload(u, UPLOADS / BRIEF)
    llm = _fresh(env)
    llm.script(REPLY, VALID)
    await env.summary(u, doc_id)
    await env.kp(u, doc_id)
    before = await env.row(doc_id)
    usage_before = len(await env.usage())
    for intruder in (v, w):
        for body in (None, {"regenerate": True}):
            for route in ("summary", "kp"):
                r = await getattr(env, route)(intruder, doc_id, json=body)
                assert r.status_code == 404, r.text
                assert (_err(r)["code"], _err(r)["message"]) == ("not_found", NOT_FOUND)
                assert REPLY not in r.text and "Budget INR" not in r.text
    assert len(llm.calls) == 2
    usage = await env.usage()
    assert len(usage) == usage_before
    assert not any(x.user_id in (v.id, w.id) for x in usage)
    after = await env.row(doc_id)
    assert (after.summary, after.key_points) == (before.summary, before.key_points)
    assert (await env.summary(u, doc_id)).json()["cached"] is True
    assert (await env.kp(u, doc_id)).json()["cached"] is True


# CI9 (EV-22)
@pytest.mark.parametrize(
    ("route", "script", "status", "code", "message", "usage_kind", "usage_n"),
    [
        ("summary", [""], 502, "generation_failed", SUM_FAILED, "summary", 1),
        ("kp", ["not json", "nope"], 502, "generation_failed", KP_FAILED, "key_points", 2),
        ("summary", [UpstreamUnavailableError()], 503, "upstream_unavailable", DOWN, "summary", 0),
    ],
)
async def test_regenerate_failure_keeps_previous_cache(
    env: _Env,
    route: str,
    script: list[Any],
    status: int,
    code: str,
    message: str,
    usage_kind: str,
    usage_n: int,
) -> None:
    u = env.seed.u
    doc_id = await env.upload(u, UPLOADS / BRIEF)
    await env.preset_cache(doc_id)
    llm = _fresh(env)
    llm.script(*script)
    r = await getattr(env, route)(u, doc_id, json={"regenerate": True})
    assert r.status_code == status, r.text
    assert (_err(r)["code"], _err(r)["message"]) == (code, message)
    assert len(await env.usage(usage_kind)) == usage_n
    row = await env.row(doc_id)
    assert (row.summary, row.summary_prompt_version) == ("old", "summary-v1")
    assert (row.key_points, row.key_points_prompt_version) == (OLD_KP, "keypoints-v1")
    calls = len(llm.calls)
    plain = await getattr(env, route)(u, doc_id)
    assert plain.status_code == 200 and plain.json()["cached"] is True
    assert len(llm.calls) == calls


# CI10 (EV-20)
async def test_cache_never_bypasses_ready_and_length_checks(env: _Env) -> None:
    u = env.seed.u
    llm = _fresh(env)
    processing = await env.add_doc(u, status="processing")
    superseded = await env.add_doc(u, status="superseded")
    long_ = await env.add_doc(u, status="ready", token_count=30001)
    kb = await env.add_doc(u, status="ready", kb=True)
    cases: list[tuple[uuid.UUID, int, str, str, list[Any]]] = [
        (processing, 409, "document_not_ready", NOT_READY, [None]),
        (superseded, 409, "document_not_ready", NOT_READY, [None]),
        (long_, 422, "document_too_long", TOO_LONG, [None, {"regenerate": True}]),
        (kb, 404, "not_found", NOT_FOUND, [None]),
    ]
    for doc_id, status, code, message, bodies in cases:
        for body in bodies:
            for route in ("summary", "kp"):
                r = await getattr(env, route)(u, doc_id, json=body)
                assert r.status_code == status, r.text
                assert (_err(r)["code"], _err(r)["message"]) == (code, message)
    assert llm.calls == []


# EV-14
async def test_edge_replaced_document_never_serves_old_cache(env: _Env) -> None:
    u = env.seed.u
    old_id = await env.upload(u, SEED / "HR_Leave_Policy_v1.pdf", name="Leave.pdf")
    llm = _fresh(env)
    llm.script(REPLY)
    assert (await env.summary(u, old_id)).json()["cached"] is False
    new_id = await env.upload(
        u, SEED / "HR_Leave_Policy_v2.pdf", form={"on_conflict": "replace"}, name="Leave.pdf"
    )
    assert new_id != old_id
    llm.script("## v2 summary")
    r = await env.summary(u, new_id)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "summary": "## v2 summary",
        "cached": False,
        "prompt_version": "summary-v1",
    }
    assert len(llm.calls) == 2
    stale = await env.summary(u, old_id)
    assert stale.status_code == 409
    assert _err(stale)["code"] == "document_not_ready"
    assert REPLY not in stale.text
    assert len(llm.calls) == 2


# EV-16
async def test_foreign_cached_long_report_is_404(env: _Env) -> None:
    u, v = env.seed.u, env.seed.v
    doc_id = await env.upload(u, UPLOADS / "Long_Report.pdf")
    await env.preset_cache(doc_id, summary="U-LONG-SECRET")
    llm = _fresh(env)
    for body in (None, {"regenerate": True}):
        for route in ("summary", "kp"):
            r = await getattr(env, route)(v, doc_id, json=body)
            assert r.status_code == 404, r.text
            assert _err(r)["code"] == "not_found"
            assert "U-LONG-SECRET" not in r.text and "Old" not in r.text
    assert llm.calls == []


# EV-17
async def test_body_fields_cannot_select_another_users_cache(env: _Env) -> None:
    u, v = env.seed.u, env.seed.v
    u_id = await env.upload(u, UPLOADS / BRIEF)
    await env.preset_cache(u_id, summary="U-SECRET-SUMMARY")
    v_id = await env.upload(v, UPLOADS / BRIEF)
    llm = _fresh(env)
    llm.script("V-SUMMARY")
    r = await env.summary(
        v,
        v_id,
        json={
            "regenerate": False,
            "doc_id": str(u_id),
            "user_id": str(u.id),
            "organization_id": str(env.seed.org_a.id),
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["summary"] == "V-SUMMARY" and r.json()["cached"] is False
    assert "U-SECRET-SUMMARY" not in r.text
    assert len(llm.calls) == 1
    usage = await env.usage("summary")
    assert [x.user_id for x in usage] == [v.id]
    row = await env.row(u_id)
    assert (row.summary, row.summary_prompt_version) == ("U-SECRET-SUMMARY", "summary-v1")
