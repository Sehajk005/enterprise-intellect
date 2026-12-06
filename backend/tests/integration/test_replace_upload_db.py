"""Replace upload over HTTP against a real database (spec 2.4.5, H1-H8 and EV-06 concurrent).

Fixtures follow test_duplicate_check_db.py (copied, not imported).
"""

import asyncio
import hashlib
import logging
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_file_storage_dep, provide_job_runner
from app.core.security import create_access_token, create_admin_token, hash_password
from app.main import create_app
from app.models import Base, Document, Organization, User
from app.models.enums import UserRole
from app.schemas.documents import DocumentOut, DuplicateConflict
from app.services.ingestion import IN_FLIGHT_MESSAGE
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/admin/documents"
IDENT_MSG = "This exact file is already uploaded."
NAME_MSG = "A file with this name already exists."
NO_NAME_MSG = "No file with this name exists any more. Upload it again."
KEEP_CANCEL = ["keep_both", "cancel"]


def _txt(n: int) -> bytes:
    return f"Distinct policy text number {n}.\n".encode()


@dataclass
class _Seed:
    org_a: Organization
    org_b: Organization
    u: User
    ad: User
    bd: User


class _SlowStorage(TempDirFileStorage):
    async def save(self, data: bytes) -> str:
        await asyncio.sleep(0.2)
        return await super().save(data)


@dataclass
class _Env:
    http: httpx.AsyncClient
    recorder: RecordingJobRunner
    root: Path
    sessions: async_sessionmaker[AsyncSession]
    seed: _Seed

    def headers(self, user: User | None = None) -> dict[str, str]:
        user = user or self.seed.ad
        s = get_settings()
        access = create_access_token(
            s, user_id=user.id, organization_id=user.organization_id, role=UserRole(user.role)
        )
        admin = create_admin_token(s, user_id=user.id, organization_id=user.organization_id)
        return {"Authorization": f"Bearer {access}", "X-Admin-Token": admin}

    async def rows(self) -> list[Document]:
        async with self.sessions() as s:
            return list((await s.execute(select(Document).order_by(Document.created_at))).scalars())

    async def row(self, doc_id: uuid.UUID) -> Document:
        async with self.sessions() as s:
            return (await s.execute(select(Document).where(Document.id == doc_id))).scalar_one()

    def stored(self) -> list[Path]:
        return list(self.root.glob("*")) if self.root.exists() else []

    async def snapshot(self) -> tuple[int, int, int]:
        return len(await self.rows()), len(self.stored()), len(self.recorder.calls)

    async def assert_version_invariants(self) -> None:
        """Row part of the eval helper: at most one ready row per version group."""
        ready: dict[uuid.UUID, int] = defaultdict(int)
        for row in await self.rows():
            if row.status == "ready":
                ready[row.version_group_id] += 1
        assert all(n <= 1 for n in ready.values()), ready

    async def post(
        self, data: bytes, filename: str, *, user: User | None = None, **form: str
    ) -> httpx.Response:
        return await self.http.post(
            URL,
            headers=self.headers(user),
            files={"file": (filename, data, "application/octet-stream")},
            data={"category": "HR", **form},
        )

    async def insert(
        self,
        user: User,
        filename: str,
        data: bytes,
        *,
        status: str = "ready",
        scope: str = "kb",
        **over: Any,
    ) -> Document:
        row = Document(
            organization_id=user.organization_id,
            scope=scope,
            owner_user_id=None if scope == "kb" else user.id,
            uploaded_by=user.id,
            filename=filename,
            mime_type="text/plain",
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
            version=over.pop("version", 1),
            status=status,
            namespace="ns",
            raw_path=uuid.uuid4().hex,
            **over,
        )
        async with self.sessions() as s:
            s.add(row)
            await s.commit()
        return row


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


async def _make_env(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    storage_cls: type[TempDirFileStorage],
) -> AsyncIterator[_Env]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    app = create_app()
    recorder = RecordingJobRunner()
    root = tmp_path / "store"
    storage = storage_cls(root)
    app.dependency_overrides[provide_job_runner] = lambda: recorder
    app.dependency_overrides[get_file_storage_dep] = lambda: storage
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield _Env(client, recorder, root, sessions, seeded)
    finally:
        await app.state.db_engine.dispose()


@pytest.fixture
async def env(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[_Env]:
    async for e in _make_env(
        database_url, monkeypatch, seeded, sessions, tmp_path, TempDirFileStorage
    ):
        yield e


@pytest.fixture
async def slow_env(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    seeded: _Seed,
    sessions: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[_Env]:
    async for e in _make_env(database_url, monkeypatch, seeded, sessions, tmp_path, _SlowStorage):
        yield e


def _conflict(r: httpx.Response, status: int, code: str, message: str) -> dict[str, Any]:
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert err["code"] == code
    assert err["message"] == message
    assert err["request_id"] == r.headers["X-Request-ID"]
    return dict(err["details"])


def _dup(r: httpx.Response, code: str, message: str) -> DuplicateConflict:
    details = _conflict(r, 409, code, message)
    parsed = DuplicateConflict.model_validate(details)
    assert set(details["existing"]) == set(DocumentOut.model_fields)
    assert parsed.kind == code
    return parsed


# -- H1 ----------------------------------------------------------------------------------------
async def test_AC_2_4_05_FR_2_4_07_replace_inserts_version_plus_one_same_group_202(
    env: _Env,
) -> None:  # EV-08 (202 body)
    v1 = await env.insert(env.seed.ad, "Policy.pdf", _txt(1))
    before = await env.row(v1.id)
    started = time.perf_counter()
    r = await env.post(_txt(2), "Policy.pdf", on_conflict="replace")
    assert time.perf_counter() - started < 1.0
    assert r.status_code == 202, r.text
    body = r.json()
    assert (body["version"], body["filename"], body["status"]) == (2, "Policy.pdf", "pending")
    new = await env.row(uuid.UUID(body["id"]))
    assert new.version_group_id == v1.version_group_id
    assert new.namespace == env.seed.org_a.active_kb_namespace
    assert new.content_hash == hashlib.sha256(_txt(2)).hexdigest()
    assert new.category == "HR"
    after = await env.row(v1.id)
    assert (after.status, after.version, after.superseded_by) == ("ready", 1, None)
    assert after.updated_at == before.updated_at
    assert len(env.stored()) == 1
    assert [ids for _, ids in env.recorder.calls] == [(new.id,)]
    await env.assert_version_invariants()


# -- H2 / H3 -----------------------------------------------------------------------------------
async def test_FR_2_4_07_next_version_is_group_max_plus_one(env: _Env) -> None:
    v1 = await env.insert(env.seed.ad, "Policy.pdf", _txt(1))
    await env.insert(
        env.seed.ad, "Policy.pdf", _txt(2), status="failed", version=2,
        version_group_id=v1.version_group_id,
    )  # fmt: skip
    r = await env.post(_txt(3), "Policy.pdf", on_conflict="replace")
    assert r.status_code == 202, r.text
    assert r.json()["version"] == 3
    await env.assert_version_invariants()

    a = await env.insert(env.seed.ad, "Other.pdf", _txt(10), status="superseded")
    g = a.version_group_id
    await env.insert(env.seed.ad, "Other.pdf", _txt(11), version=2, version_group_id=g)
    await env.insert(
        env.seed.ad, "Other.pdf", _txt(12), status="deleting", version=3, version_group_id=g
    )
    r = await env.post(_txt(13), "Other.pdf", on_conflict="replace")
    assert r.status_code == 202, r.text
    assert r.json()["version"] == 4
    await env.assert_version_invariants()


async def test_FR_2_4_07_replace_of_failed_only_document_202(env: _Env) -> None:
    v1 = await env.insert(env.seed.ad, "Policy.pdf", _txt(1), status="failed", error_message="x")
    r = await env.post(_txt(2), "Policy.pdf", on_conflict="replace")
    assert r.status_code == 202, r.text
    assert r.json()["version"] == 2
    new = await env.row(uuid.UUID(r.json()["id"]))
    assert new.version_group_id == v1.version_group_id
    assert (await env.row(v1.id)).status == "failed"


# -- H4 / H5 -----------------------------------------------------------------------------------
@pytest.mark.parametrize("status", ["pending", "processing"])
async def test_edge_replace_while_newer_version_in_flight_409(
    env: _Env, status: str, caplog: pytest.LogCaptureFixture
) -> None:  # EV-06, EV-10
    v1 = await env.insert(env.seed.ad, "Policy.pdf", _txt(1))
    v2 = await env.insert(
        env.seed.ad, "Policy.pdf", _txt(2), status=status, version=2,
        version_group_id=v1.version_group_id,
    )  # fmt: skip
    before = await env.snapshot()
    caplog.set_level(logging.INFO)
    r = await env.post(_txt(3), "Policy.pdf", on_conflict="replace")
    d = _dup(r, "duplicate_name", IN_FLIGHT_MESSAGE)
    assert IN_FLIGHT_MESSAGE == "A new version of this file is still processing."
    assert d.existing.id == v2.id and d.existing.version == 2
    assert d.allowed_actions == KEEP_CANCEL
    assert d.suggested_filename == "Policy (2).pdf"
    assert await env.snapshot() == before
    r = await env.post(_txt(2), "Policy.pdf", on_conflict="replace")
    _dup(r, "duplicate_identical", IDENT_MSG)  # identical wins
    assert await env.snapshot() == before
    refused = [x for x in caplog.records if x.getMessage() == "duplicate upload refused"]
    assert refused
    for x in refused:
        assert x.kind and x.existing_doc_id  # type: ignore[attr-defined]
    for x in caplog.records:
        assert "Policy.pdf" not in x.getMessage() + repr(x.__dict__)
    await env.assert_version_invariants()


@pytest.mark.parametrize("status", ["pending", "processing"])
async def test_edge_replace_while_original_itself_in_flight_409(env: _Env, status: str) -> None:
    v1 = await env.insert(env.seed.ad, "Policy.pdf", _txt(1), status=status)
    before = await env.snapshot()
    r = await env.post(_txt(2), "Policy.pdf", on_conflict="replace")
    d = _dup(r, "duplicate_name", IN_FLIGHT_MESSAGE)
    assert d.existing.id == v1.id
    assert d.allowed_actions == KEEP_CANCEL
    assert await env.snapshot() == before
    await env.assert_version_invariants()


# -- H6 / H7 -----------------------------------------------------------------------------------
async def test_name_conflict_while_group_in_flight_offers_keep_both_and_cancel(env: _Env) -> None:
    v1 = await env.insert(env.seed.ad, "Policy.pdf", _txt(1))
    v2 = await env.insert(
        env.seed.ad, "Policy.pdf", _txt(2), status="pending", version=2,
        version_group_id=v1.version_group_id,
    )  # fmt: skip
    before = await env.snapshot()
    r = await env.post(_txt(3), "Policy.pdf")
    d = _dup(r, "duplicate_name", NAME_MSG)
    assert d.existing.id == v2.id
    assert d.allowed_actions == KEEP_CANCEL
    assert await env.snapshot() == before

    await env.insert(env.seed.ad, "Calm.pdf", _txt(20))  # control: only a ready row
    r = await env.post(_txt(21), "Calm.pdf")
    d = _dup(r, "duplicate_name", NAME_MSG)
    assert d.allowed_actions == ["replace", "keep_both", "cancel"]
    await env.assert_version_invariants()


async def test_keep_both_name_taken_offers_keep_both_and_cancel(env: _Env) -> None:
    await env.insert(env.seed.ad, "Policy.pdf", _txt(1))
    await env.insert(env.seed.ad, "Policy (2).pdf", _txt(2))
    before = await env.snapshot()
    r = await env.post(
        _txt(3), "Policy.pdf", on_conflict="keep_both", new_filename="Policy (2).pdf"
    )
    d = _dup(r, "duplicate_name", NAME_MSG)
    assert d.existing.filename == "Policy (2).pdf"
    assert d.allowed_actions == KEEP_CANCEL
    assert d.suggested_filename == "Policy (3).pdf"
    assert await env.snapshot() == before


# -- H8 ----------------------------------------------------------------------------------------
async def test_replace_is_scope_isolated(env: _Env) -> None:  # EV-05
    b = await env.insert(env.seed.bd, "Policy.pdf", _txt(1))
    p = await env.insert(env.seed.u, "Policy.pdf", _txt(2), scope="personal")

    async def unchanged() -> None:
        for row in (b, p):
            now = await env.row(row.id)
            assert (now.status, now.version, now.superseded_by) == ("ready", 1, None)

    r = await env.post(_txt(3), "Policy.pdf", on_conflict="replace")
    assert _conflict(r, 409, "conflict", NO_NAME_MSG) == {}
    assert await env.snapshot() == (2, 0, 0)
    await unchanged()

    a = await env.insert(env.seed.ad, "Policy.pdf", _txt(4))
    r = await env.post(_txt(5), "Policy.pdf", on_conflict="replace")
    assert r.status_code == 202, r.text
    new = await env.row(uuid.UUID(r.json()["id"]))
    assert new.version == 2 and new.version_group_id == a.version_group_id
    assert new.organization_id == env.seed.org_a.id and new.scope == "kb"
    await unchanged()
    await env.assert_version_invariants()


# -- EV-06 concurrent --------------------------------------------------------------------------
async def test_concurrent_replaces_give_one_202_and_one_in_flight_409(slow_env: _Env) -> None:
    env = slow_env
    await env.insert(env.seed.ad, "Policy.pdf", _txt(1))
    rs = await asyncio.gather(
        env.post(_txt(2), "Policy.pdf", on_conflict="replace"),
        env.post(_txt(3), "Policy.pdf", on_conflict="replace"),
    )
    assert sorted(r.status_code for r in rs) == [202, 409]
    loser = next(r for r in rs if r.status_code == 409)
    d = _dup(loser, "duplicate_name", IN_FLIGHT_MESSAGE)
    assert d.allowed_actions == KEEP_CANCEL
    rows = await env.rows()
    assert [r.version for r in rows if r.filename == "Policy.pdf"].count(2) == 1
    assert len(rows) == 2
    assert len(env.stored()) == 1
    assert len(env.recorder.calls) == 1
    await env.assert_version_invariants()
