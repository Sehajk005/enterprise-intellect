"""POST /admin/documents against a real database (spec 2.4.1, docker compose up -d db)."""

import hashlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_file_storage_dep, provide_job_runner
from app.core.jobs import ingest_document
from app.core.security import create_access_token, create_admin_token, hash_password
from app.main import create_app
from app.models import Base, Document, Organization, User
from app.models.enums import UserRole
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/admin/documents"
SEED = Path(__file__).resolve().parents[2] / "seed_docs"
UNSUPPORTED = "Only PDF, DOCX and TXT files up to 10 MB are supported."
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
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
    ad: User
    bd: User


@dataclass
class _Env:
    http: httpx.AsyncClient
    app: FastAPI
    recorder: RecordingJobRunner
    storage: TempDirFileStorage
    root: Path
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed

    def admin_headers(self, user: User | None = None) -> dict[str, str]:
        user = user or self.seed.ad
        return _headers(_access(user, UserRole.ADMIN), _admin(user))

    async def rows(self) -> list[Document]:
        async with self.sessions() as s:
            return list((await s.execute(select(Document).order_by(Document.created_at))).scalars())

    def stored(self) -> list[Path]:
        return list(self.root.glob("*")) if self.root.exists() else []

    async def assert_nothing_stored(self) -> None:
        assert await self.rows() == []
        assert self.stored() == []
        assert self.recorder.calls == []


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

    u, ad, bd = _mk(org_a, "user"), _mk(org_a, "admin"), _mk(org_b, "admin")
    async with sessions() as s:
        for obj in (org_a, org_b, u, ad, bd):
            s.add(obj)
            await s.flush()
        await s.commit()
    return _Seed(org_a, org_b, u, ad, bd)


def _access(user: User, role: UserRole | None = None) -> str:
    return create_access_token(
        get_settings(),
        user_id=user.id,
        organization_id=user.organization_id,
        role=role or UserRole(user.role),
    )


def _admin(user: User) -> str:
    return create_admin_token(get_settings(), user_id=user.id, organization_id=user.organization_id)


def _headers(access: str | None, admin: str | None = None) -> dict[str, str]:
    h: dict[str, str] = {}
    if access is not None:
        h["Authorization"] = f"Bearer {access}"
    if admin is not None:
        h["X-Admin-Token"] = admin
    return h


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
    recorder = RecordingJobRunner()
    root = tmp_path / "store"
    storage = TempDirFileStorage(root)
    app.dependency_overrides[provide_job_runner] = lambda: recorder
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(client, app, recorder, storage, root, sessions, seeded)
    finally:
        await app.state.db_engine.dispose()


async def _post(
    env: _Env,
    headers: dict[str, str],
    *,
    data: bytes,
    filename: str,
    form: dict[str, str] | None = None,
) -> httpx.Response:
    return await env.http.post(
        URL,
        headers=headers,
        files={"file": (filename, data, "application/octet-stream")},
        data={"category": "HR", "effective_date": "2026-01-15"} if form is None else form,
    )


@pytest.mark.parametrize(
    ("name", "mime"),
    [
        ("Remote_Work_Guidelines.txt", "text/plain"),
        (
            "IT_Acceptable_Use.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        ("Code_of_Conduct.pdf", "application/pdf"),
    ],
)
async def test_ac_2_4_01_admin_upload_202_under_1s_pending_row_file_stored_job_enqueued_once(
    env: _Env, name: str, mime: str
) -> None:
    data = (SEED / name).read_bytes()
    headers = env.admin_headers()
    started = time.perf_counter()
    r = await _post(env, headers, data=data, filename=name)
    assert time.perf_counter() - started < 1.0
    assert r.status_code == 202, r.text
    body = r.json()
    assert set(body) == DOC_KEYS
    assert (body["status"], body["scope"], body["filename"]) == ("pending", "kb", name)
    assert (body["category"], body["effective_date"], body["version"]) == ("HR", "2026-01-15", 1)
    for key in ("error_message", "page_count", "chat_id", "uploaded_by_email"):
        assert body[key] is None
    rows = await env.rows()
    assert len(rows) == 1
    row = rows[0]
    assert str(row.id) == body["id"]
    assert row.status == "pending"
    assert row.namespace == env.seed.org_a.active_kb_namespace
    assert row.owner_user_id is None
    assert row.uploaded_by == env.seed.ad.id
    assert row.content_hash == hashlib.sha256(data).hexdigest()
    assert row.mime_type == mime
    assert row.size_bytes == len(data)
    assert await env.storage.open(row.raw_path) == data
    assert env.recorder.calls == [(ingest_document, (row.id,))]


async def test_kb_namespace_follows_org_pointer_over_http(env: _Env) -> None:
    async with env.sessions() as s:
        await s.execute(
            update(Organization)
            .where(Organization.id == env.seed.org_a.id)
            .values(active_kb_namespace=f"org_{env.seed.org_a.id}_kb_v2")
        )
        await s.commit()
    r = await _post(env, env.admin_headers(), data=b"Policy text.\n", filename="P.txt")
    assert r.status_code == 202, r.text
    assert (await env.rows())[0].namespace == f"org_{env.seed.org_a.id}_kb_v2"


async def test_scope_isolation_org_b_admin_upload_lands_in_org_b(env: _Env) -> None:
    data = (SEED / "Remote_Work_Guidelines.txt").read_bytes()
    r = await _post(env, env.admin_headers(env.seed.bd), data=data, filename="R.txt")
    assert r.status_code == 202, r.text
    rows = await env.rows()
    assert len(rows) == 1
    assert rows[0].organization_id == env.seed.org_b.id
    assert rows[0].namespace == f"org_{env.seed.org_b.id}_kb"
    assert rows[0].uploaded_by == env.seed.bd.id
    r2 = await _post(env, env.admin_headers(), data=data, filename="R.txt")
    assert r2.status_code == 202
    by_org = {row.organization_id: row for row in await env.rows()}
    assert set(by_org) == {env.seed.org_a.id, env.seed.org_b.id}
    assert by_org[env.seed.org_a.id].namespace == env.seed.org_a.active_kb_namespace


async def test_effective_date_optional(env: _Env) -> None:
    r = await _post(
        env, env.admin_headers(), data=b"Text.\n", filename="E.txt", form={"category": "IT"}
    )
    assert r.status_code == 202, r.text
    assert r.json()["effective_date"] is None
    assert (await env.rows())[0].effective_date is None


async def test_unsupported_type_415_trd_shape_nothing_stored(env: _Env) -> None:
    r = await _post(env, env.admin_headers(), data=PNG, filename="leave.pdf")
    assert r.status_code == 415
    assert r.json() == {
        "error": {
            "code": "unsupported_file",
            "message": UNSUPPORTED,
            "request_id": r.headers["X-Request-ID"],
            "details": {},
        }
    }
    await env.assert_nothing_stored()


async def test_oversize_413_nothing_stored(env: _Env) -> None:
    data = b"a" * (11 * 1024 * 1024)
    r = await _post(env, env.admin_headers(), data=data, filename="big.txt")
    assert r.status_code == 413
    err = r.json()["error"]
    assert (err["code"], err["message"]) == ("unsupported_file", UNSUPPORTED)
    await env.assert_nothing_stored()


async def test_unauthenticated_oversize_body_413_before_auth(env: _Env) -> None:
    data = b"a" * (12 * 1024 * 1024)
    r = await _post(env, {}, data=data, filename="big.txt")
    assert r.status_code == 413
    err = r.json()["error"]
    assert (err["code"], err["message"]) == ("unsupported_file", UNSUPPORTED)
    await env.assert_nothing_stored()


async def test_unauthenticated_chunked_oversize_body_413(env: _Env) -> None:
    async def body() -> AsyncIterator[bytes]:
        yield (
            b'--XB\r\nContent-Disposition: form-data; name="file"; filename="big.txt"\r\n'
            b"Content-Type: text/plain\r\n\r\n"
        )
        for _ in range(12):
            yield b"a" * (1024 * 1024)
        yield b"\r\n--XB--\r\n"

    r = await env.http.post(
        URL,
        content=body(),
        headers={"Content-Type": "multipart/form-data; boundary=XB"},
    )
    assert r.status_code == 413
    err = r.json()["error"]
    assert (err["code"], err["message"]) == ("unsupported_file", UNSUPPORTED)
    await env.assert_nothing_stored()


def _max_txt_bytes(n: int) -> bytes:
    unit = "Remote work policy: staff may work from home up to 3 days – café rules apply.\tSee §4.\r\n".encode()
    data = unit * (n // len(unit))
    return data + b"x" * (n - len(data))


async def test_ac_2_4_01_max_size_valid_txt_over_http_202_under_1s(env: _Env) -> None:
    n = get_settings().max_upload_bytes
    data = _max_txt_bytes(n)
    headers = env.admin_headers()
    started = time.perf_counter()
    r = await env.http.post(
        URL,
        headers=headers,
        files={"file": ("big_policy.txt", data, "text/plain")},
        data={"category": "HR"},
    )
    elapsed = time.perf_counter() - started
    assert r.status_code == 202, r.text
    assert elapsed < 1.0
    body = r.json()
    assert (body["status"], body["filename"]) == ("pending", "big_policy.txt")
    row = (await env.rows())[0]
    assert row.mime_type == "text/plain"
    assert row.size_bytes == n
    assert row.content_hash == hashlib.sha256(data).hexdigest()
    assert await env.storage.open(row.raw_path) == data
    assert env.recorder.calls == [(ingest_document, (row.id,))]


async def test_category_missing_or_invalid_422(env: _Env) -> None:
    for form in ({}, {"category": "Marketing"}):
        r = await _post(env, env.admin_headers(), data=b"Text.\n", filename="C.txt", form=form)
        assert r.status_code == 422
        err = r.json()["error"]
        assert err["code"] == "validation_error"
        assert any("category" in f["field"] for f in err["details"]["fields"])
    await env.assert_nothing_stored()


async def test_upload_requires_unlocked_admin_session(env: _Env) -> None:
    seed = env.seed
    kw: dict[str, Any] = {"data": b"Text.\n", "filename": "A.txt"}
    r = await _post(env, {}, **kw)
    assert (r.status_code, r.json()["error"]["code"]) == (401, "unauthorized")
    r = await _post(env, _headers(_access(seed.ad)), **kw)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "admin_session_required")
    r = await _post(env, _headers(_access(seed.u), _admin(seed.u)), **kw)
    assert r.status_code == 403
    r = await _post(env, _headers(_access(seed.ad), _admin(seed.bd)), **kw)
    assert r.status_code == 403
    await env.assert_nothing_stored()


async def test_missing_file_field_422(env: _Env) -> None:
    r = await env.http.post(URL, headers=env.admin_headers(), data={"category": "HR"})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert any("file" in f["field"] for f in err["details"]["fields"])
    await env.assert_nothing_stored()


async def test_two_identical_uploads_second_is_409_duplicate_identical(env: _Env) -> None:
    r = await _post(env, env.admin_headers(), data=b"Same.\n", filename="Same.txt")
    assert r.status_code == 202
    r = await _post(env, env.admin_headers(), data=b"Same.\n", filename="Same.txt")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "duplicate_identical"
    assert len(await env.rows()) == 1


async def test_real_job_runner_runs_ingest_document_after_response(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    del env.app.dependency_overrides[provide_job_runner]
    caplog.set_level(logging.INFO)
    r = await _post(env, env.admin_headers(), data=b"Text.\n", filename="J.txt")
    assert r.status_code == 202, r.text
    row = (await env.rows())[0]
    started = [x for x in caplog.records if x.getMessage() == "job started"]
    finished = [x for x in caplog.records if x.getMessage() == "job finished"]
    assert len(started) == 1 and len(finished) == 1
    assert started[0].job == "ingest_document"  # type: ignore[attr-defined]
    assert started[0].job_ids == [str(row.id)]  # type: ignore[attr-defined]
    assert row.status == "ready"
    assert datetime.now(UTC) - timedelta(minutes=1) < row.created_at
