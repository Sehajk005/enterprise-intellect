"""POST /admin/documents/{id}/retry against a real database and the fakes (spec 2.4.7, H1-H13).

Fixtures and helpers follow test_admin_delete_db.py (copied, not imported). A failed document is
made by setting ``fail_with`` on the app's fake embedding provider before the upload; "fixing the
fake" sets it back to None. The BackgroundTasks job runs inside the HTTP call.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.deps import get_file_storage_dep
from app.core.errors import UpstreamUnavailableError
from app.core.scope import Scope
from app.core.security import create_access_token, create_admin_token, hash_password
from app.main import create_app
from app.models import Base, Document, Organization, User
from app.models.enums import DocScope, UserRole
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_vectors import InMemoryVectorIndex
from app.repositories.documents import DocumentRepository
from tests.fakes import TempDirFileStorage

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]
SEED = BACKEND / "seed_docs"
PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/admin/documents"
NOT_FOUND_MSG = "This item doesn't exist or you don't have access."
NOT_FAILED_MSG = "Only failed documents can be retried."
IN_FLIGHT_MSG = "A new version of this file is still processing."
UPSTREAM_FAILED_MSG = (
    "This document failed to process. The AI service was temporarily unavailable. "
    "Retry to try again."
)
SCANNED_MSG = "This PDF has no readable text. Scanned PDFs aren't supported yet."
MARKER = "Zebra quartz policy marker 7731."
MARKER_NAME = "Secret_Name_Marker.txt"
REMOTE = "Remote_Work_Guidelines.txt"
POLICY = "Policy.pdf"
V1 = (SEED / "HR_Leave_Policy_v1.pdf").read_bytes()
V2 = (SEED / "HR_Leave_Policy_v2.pdf").read_bytes()


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    admin: User
    user: User
    admin_b: User

    @property
    def scope_admin(self) -> Scope:
        return Scope(self.org_a.id, self.admin.id, UserRole.ADMIN)

    @property
    def scope_user(self) -> Scope:
        return Scope(self.org_a.id, self.user.id, UserRole.USER)


@dataclass
class _Env:
    http: httpx.AsyncClient
    app: FastAPI
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed
    settings: Settings
    storage: TempDirFileStorage
    index: InMemoryVectorIndex
    root: Path
    headers_a: dict[str, str]
    headers_b: dict[str, str]

    @property
    def kb_ns(self) -> str:
        return self.seed.org_a.active_kb_namespace

    @property
    def embeddings(self) -> FakeEmbeddingProvider:
        return cast(FakeEmbeddingProvider, self.app.state.embedding_provider)

    def break_fake(self) -> None:
        self.embeddings.fail_with = UpstreamUnavailableError()

    def fix_fake(self) -> None:
        self.embeddings.fail_with = None

    def stored_files(self) -> set[str]:
        return {p.name for p in self.root.glob("*") if not p.name.endswith(".tmp")}


def _token_headers(settings: Settings, user: User, role: UserRole) -> dict[str, str]:
    access = create_access_token(
        settings, user_id=user.id, organization_id=user.organization_id, role=role
    )
    admin = create_admin_token(settings, user_id=user.id, organization_id=user.organization_id)
    return {"Authorization": f"Bearer {access}", "X-Admin-Token": admin}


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

    def _mk(org: Organization, role: str) -> User:
        return User(
            id=uuid.uuid4(),
            organization_id=org.id,
            email=f"{uuid.uuid4().hex}@example.test",
            password_hash=hash_password(PW),
            role=role,
        )

    admin, user, admin_b = _mk(org_a, "admin"), _mk(org_a, "user"), _mk(org_b, "admin")
    async with sessions() as s:
        for obj in (org_a, org_b, admin, user, admin_b):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, admin, user, admin_b)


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
    settings = get_settings()
    app = create_app()
    root = tmp_path / "store"
    storage = TempDirFileStorage(root)
    index = InMemoryVectorIndex.from_settings(settings)
    app.state.vector_index = index
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(
                http=client,
                app=app,
                sessions=sessions,
                seed=seeded,
                settings=settings,
                storage=storage,
                index=index,
                root=root,
                headers_a=_token_headers(settings, seeded.admin, UserRole.ADMIN),
                headers_b=_token_headers(settings, seeded.admin_b, UserRole.ADMIN),
            )
    finally:
        await app.state.db_engine.dispose()


# -- helpers ---------------------------------------------------------------------------------------
async def upload(
    env: _Env,
    name: str,
    data: bytes | None = None,
    *,
    headers: dict[str, str] | None = None,
    expect: int = 202,
    **form: str,
) -> uuid.UUID:
    payload = data if data is not None else (SEED / name).read_bytes()
    r = await env.http.post(
        URL,
        headers=headers or env.headers_a,
        files={"file": (name, payload, "application/octet-stream")},
        data={"category": "HR", **form},
    )
    assert r.status_code == expect, r.text
    return uuid.UUID(r.json()["id"]) if expect == 202 else uuid.UUID(int=0)


async def read_row(env: _Env, doc_id: uuid.UUID) -> Document | None:
    async with env.sessions() as s:
        return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one_or_none()


async def need_row(env: _Env, doc_id: uuid.UUID) -> Document:
    row = await read_row(env, doc_id)
    assert row is not None
    return row


async def set_status(env: _Env, doc_id: uuid.UUID, status: str) -> None:
    async with env.sessions() as s:
        await s.execute(update(Document).where(Document.id == doc_id).values(status=status))
        await s.commit()


async def retry(
    env: _Env, doc_id: uuid.UUID | str, headers: dict[str, str] | None = None
) -> httpx.Response:
    return await env.http.post(f"{URL}/{doc_id}/retry", headers=headers or env.headers_a)


def records_of(index: InMemoryVectorIndex, namespace: str, doc_id: uuid.UUID) -> dict[str, Any]:
    prefix = f"{doc_id}#"
    return {
        rid: rec
        for rid, rec in index.namespaces.get(namespace, {}).items()
        if rid.startswith(prefix)
    }


def assert_error(r: httpx.Response, status: int, code: str, message: str) -> None:
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert err["code"] == code
    assert err["message"] == message
    assert err["request_id"] == r.headers["X-Request-ID"]


async def failed_doc(env: _Env, name: str = REMOTE, data: bytes | None = None) -> Document:
    """Upload with the fake broken; leaves the fake broken. Asserts the row is failed, no vectors."""
    env.break_fake()
    doc_id = await upload(env, name, data)
    row = await need_row(env, doc_id)
    assert row.status == "failed"
    assert row.error_message == UPSTREAM_FAILED_MSG
    assert records_of(env.index, row.namespace, row.id) == {}
    return row


async def ready_doc(env: _Env, name: str = REMOTE, data: bytes | None = None) -> Document:
    env.fix_fake()
    row = await need_row(env, await upload(env, name, data))
    assert row.status == "ready"
    return row


def embed_total(env: _Env) -> int:
    return sum(c.count for c in env.embeddings.calls)


# -- H1 --------------------------------------------------------------------------------------------
async def test_AC_2_4_07_failed_document_retries_to_ready(env: _Env) -> None:
    row = await failed_doc(env)
    env.fix_fake()
    r = await retry(env, row.id)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["id"] == str(row.id)
    assert body["status"] == "pending"
    assert body["error_message"] is None
    assert body["filename"] == REMOTE
    after = await need_row(env, row.id)
    assert after.status == "ready"
    assert after.error_message is None
    assert after.chunk_count and after.chunk_count > 0
    recs = records_of(env.index, env.kb_ns, row.id)
    assert len(recs) == after.chunk_count
    for rec in recs.values():
        assert rec.metadata["filename"] == REMOTE
        assert rec.metadata["doc_version"] == after.version
        assert rec.metadata["text"]
    assert after.chunker_version and after.embedding_model


# -- H2 / H3 ---------------------------------------------------------------------------------------
async def test_AC_2_4_07_retry_on_ready_document_is_409(env: _Env) -> None:
    row = await ready_doc(env)
    snap = {
        k: (list(v.values), dict(v.metadata))
        for k, v in records_of(env.index, env.kb_ns, row.id).items()
    }
    calls = len(env.embeddings.calls)
    r = await retry(env, row.id)
    assert_error(r, 409, "conflict", NOT_FAILED_MSG)
    after = await need_row(env, row.id)
    assert after.status == "ready" and after.updated_at == row.updated_at
    now = {
        k: (list(v.values), dict(v.metadata))
        for k, v in records_of(env.index, env.kb_ns, row.id).items()
    }
    assert now == snap
    assert len(env.embeddings.calls) == calls


@pytest.mark.parametrize("status", ["pending", "processing", "superseded", "deleting"])
async def test_retry_on_other_non_failed_statuses_is_409(env: _Env, status: str) -> None:
    row = await ready_doc(env)
    await set_status(env, row.id, status)
    calls = len(env.embeddings.calls)
    r = await retry(env, row.id)
    assert_error(r, 409, "conflict", NOT_FAILED_MSG)
    assert (await need_row(env, row.id)).status == status
    assert len(env.embeddings.calls) == calls


# -- H4 --------------------------------------------------------------------------------------------
async def test_FR_2_4_09_retry_reparses_raw_file_and_drops_old_text(env: _Env) -> None:
    row = await failed_doc(env)
    assert row.text_path is not None
    t1 = row.text_path
    assert (env.root / t1).exists()
    env.fix_fake()
    assert (await retry(env, row.id)).status_code == 202
    after = await need_row(env, row.id)
    assert after.status == "ready"
    assert after.text_path is not None and after.text_path != t1
    assert not (env.root / t1).exists()
    assert env.stored_files() == {after.raw_path, after.text_path}
    assert after.page_count is not None or after.token_count is not None
    assert after.token_count


# -- H5 --------------------------------------------------------------------------------------------
async def test_retry_that_fails_again_leaves_failed_without_vectors(env: _Env) -> None:
    row = await failed_doc(env)
    r = await retry(env, row.id)
    assert r.status_code == 202, r.text
    again = await need_row(env, row.id)
    assert again.status == "failed"
    assert again.error_message == UPSTREAM_FAILED_MSG
    assert records_of(env.index, env.kb_ns, row.id) == {}
    env.fix_fake()
    r2 = await retry(env, row.id)
    assert r2.status_code == 202, r2.text
    final = await need_row(env, row.id)
    assert final.status == "ready"
    assert len(records_of(env.index, env.kb_ns, row.id)) == final.chunk_count


# -- H6 / H7 ---------------------------------------------------------------------------------------
async def test_retry_refused_while_newer_version_in_flight(env: _Env) -> None:
    v1 = await ready_doc(env, POLICY, V1)
    env.break_fake()
    v2_id = await upload(env, POLICY, V2, on_conflict="replace")
    v2 = await need_row(env, v2_id)
    assert (v2.status, v2.version) == ("failed", 2)
    async with env.sessions() as s:
        await DocumentRepository(s).create_pending(
            env.seed.scope_admin,
            doc_scope=DocScope.KB,
            filename=POLICY,
            mime_type="application/pdf",
            size_bytes=5,
            content_hash="f" * 64,
            raw_path="x-raw",
            category="HR",
            effective_date=None,
            version_group_id=v1.version_group_id,
            version=3,
        )
        await s.commit()
    env.fix_fake()
    calls = len(env.embeddings.calls)
    r = await retry(env, v2.id)
    assert_error(r, 409, "conflict", IN_FLIGHT_MSG)
    assert (await need_row(env, v2.id)).status == "failed"
    assert (await need_row(env, v1.id)).status == "ready"
    assert len(env.embeddings.calls) == calls


async def test_retried_new_version_swaps_on_ready(env: _Env) -> None:
    v1 = await ready_doc(env, POLICY, V1)
    assert records_of(env.index, env.kb_ns, v1.id)
    env.break_fake()
    v2_id = await upload(env, POLICY, V2, on_conflict="replace")
    v2 = await need_row(env, v2_id)
    assert v2.status == "failed"
    assert (await need_row(env, v1.id)).status == "ready"
    assert len(records_of(env.index, env.kb_ns, v1.id)) == v1.chunk_count
    env.fix_fake()
    assert (await retry(env, v2.id)).status_code == 202
    v2_after, v1_after = await need_row(env, v2.id), await need_row(env, v1.id)
    assert v2_after.status == "ready"
    assert v1_after.status == "superseded" and v1_after.superseded_by == v2.id
    assert records_of(env.index, env.kb_ns, v1.id) == {}
    assert len(records_of(env.index, env.kb_ns, v2.id)) == v2_after.chunk_count


# -- H8 --------------------------------------------------------------------------------------------
async def test_retry_out_of_scope_is_404(env: _Env) -> None:
    row = await failed_doc(env)
    async with env.sessions() as s:
        mine = await DocumentRepository(s).create_pending(
            env.seed.scope_user,
            doc_scope=DocScope.PERSONAL,
            filename="Mine.txt",
            mime_type="text/plain",
            size_bytes=5,
            content_hash="e" * 64,
            raw_path="mine-raw",
            category=None,
            effective_date=None,
        )
        await s.commit()
    await set_status(env, mine.id, "failed")
    env.fix_fake()
    calls = len(env.embeddings.calls)

    assert_error(await retry(env, row.id, env.headers_b), 404, "not_found", NOT_FOUND_MSG)
    assert (await need_row(env, row.id)).status == "failed"
    assert_error(await retry(env, mine.id), 404, "not_found", NOT_FOUND_MSG)
    assert (await need_row(env, mine.id)).status == "failed"
    assert_error(await retry(env, uuid.uuid4()), 404, "not_found", NOT_FOUND_MSG)
    r = await retry(env, "not-a-uuid")
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert "path.doc_id" in repr(err["details"])
    assert len(env.embeddings.calls) == calls


# -- H9 --------------------------------------------------------------------------------------------
async def test_retry_requires_admin_session(env: _Env) -> None:
    row = await failed_doc(env)
    env.fix_fake()
    calls = len(env.embeddings.calls)
    r = await env.http.post(f"{URL}/{row.id}/retry")
    assert r.status_code == 401
    bearer_only = {"Authorization": env.headers_a["Authorization"]}
    assert_error(
        await retry(env, row.id, bearer_only),
        403,
        "admin_session_required",
        "Unlock Admin Mode to continue.",
    )
    user_access = create_access_token(
        env.settings,
        user_id=env.seed.user.id,
        organization_id=env.seed.org_a.id,
        role=UserRole.USER,
    )
    user_headers = {
        "Authorization": f"Bearer {user_access}",
        "X-Admin-Token": env.headers_a["X-Admin-Token"],
    }
    assert_error(
        await retry(env, row.id, user_headers),
        403,
        "admin_session_required",
        "Unlock Admin Mode to continue.",
    )
    assert (await need_row(env, row.id)).status == "failed"
    assert len(env.embeddings.calls) == calls


# -- H10 -------------------------------------------------------------------------------------------
async def test_concurrent_retries_one_wins(env: _Env) -> None:
    row = await failed_doc(env)
    env.fix_fake()
    before = embed_total(env)
    results = await asyncio.gather(retry(env, row.id), retry(env, row.id))
    assert sorted(r.status_code for r in results) == [202, 409]
    after = await need_row(env, row.id)
    assert after.status == "ready"
    assert embed_total(env) - before == after.chunk_count


# -- H11 -------------------------------------------------------------------------------------------
async def test_retry_logs_carry_no_filename_or_text(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    paragraphs = [
        f"Paragraph {i} describes policy item number {i} with distinct words zeta{i} alpha{i} "
        f"beta{i} gamma{i} delta{i} covering the topic in plain detail for all staff members."
        for i in range(30)
    ]
    data = "\n\n".join([*paragraphs, MARKER]).encode()
    row = await failed_doc(env, MARKER_NAME, data)
    env.fix_fake()
    caplog.set_level(logging.INFO)
    caplog.clear()
    assert (await retry(env, row.id)).status_code == 202
    accepted = [r for r in caplog.records if r.getMessage() == "retry accepted"]
    assert len(accepted) == 1 and accepted[0].__dict__["doc_id"] == str(row.id)
    for r in caplog.records:
        hay = logging.Formatter().format(r) + repr(vars(r))
        assert MARKER not in hay and "Zebra quartz" not in hay and "Secret_Name_Marker" not in hay


# -- H12 -------------------------------------------------------------------------------------------
async def test_retry_of_scanned_pdf_fails_again_with_scanned_message(env: _Env) -> None:
    env.fix_fake()
    row = await need_row(env, await upload(env, "Scanned_Notice.pdf"))
    assert (row.status, row.error_message) == ("failed", SCANNED_MSG)
    r = await retry(env, row.id)
    assert r.status_code == 202, r.text
    after = await need_row(env, row.id)
    assert (after.status, after.error_message) == ("failed", SCANNED_MSG)
    assert records_of(env.index, env.kb_ns, row.id) == {}


# -- H13 -------------------------------------------------------------------------------------------
async def test_identical_reupload_of_failed_doc_is_duplicate_and_retry_resolves_it(
    env: _Env,
) -> None:
    row = await failed_doc(env)

    async def reupload() -> httpx.Response:
        return await env.http.post(
            URL,
            headers=env.headers_a,
            files={"file": (REMOTE, (SEED / REMOTE).read_bytes(), "application/octet-stream")},
            data={"category": "HR"},
        )

    r = await reupload()
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "duplicate_identical"
    assert r.json()["error"]["details"]["existing"]["id"] == str(row.id)
    env.fix_fake()
    assert (await retry(env, row.id)).status_code == 202
    assert (await need_row(env, row.id)).status == "ready"
    r2 = await reupload()
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "duplicate_identical"
    async with env.sessions() as s:
        rows = (
            (await s.execute(select(Document).where(Document.content_hash == row.content_hash)))
            .scalars()
            .all()
        )
    assert len(rows) == 1
