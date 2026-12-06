"""Duplicate check over HTTP against a real database (spec 2.4.4, docker compose up -d db)."""

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.deps import get_file_storage_dep, provide_job_runner
from app.core.security import create_access_token, create_admin_token, hash_password
from app.main import create_app
from app.models import Base, Document, Organization, User
from app.models.enums import UserRole
from app.schemas.documents import DocumentOut, DuplicateConflict
from tests.fakes import RecordingJobRunner, TempDirFileStorage

pytestmark = pytest.mark.integration

PW = "correct-horse-battery"  # pragma: allowlist secret
URL = "/api/v1/admin/documents"
SEED = Path(__file__).resolve().parents[2] / "seed_docs"
VALIDATION = "Some fields are missing or invalid."
IDENT_MSG = "This exact file is already uploaded."
NAME_MSG = "A file with this name already exists."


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

    def stored(self) -> list[Path]:
        return list(self.root.glob("*")) if self.root.exists() else []

    async def snapshot(self) -> tuple[int, int, int]:
        return len(await self.rows()), len(self.stored()), len(self.recorder.calls)

    async def post(
        self,
        data: bytes,
        filename: str,
        *,
        user: User | None = None,
        **form: str,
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
            version=1,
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


async def test_ac_2_4_04_case_no_match_202(env: _Env) -> None:
    r1 = await env.post(_txt(1), "A.txt")
    r2 = await env.post(_txt(2), "B.txt")
    assert (r1.status_code, r2.status_code) == (202, 202)
    assert len(await env.rows()) == 2
    assert len(env.recorder.calls) == 2


async def test_ac_2_4_04_case_identical_content_409_duplicate_identical(env: _Env) -> None:
    first = await env.post(_txt(1), "A.txt")
    assert first.status_code == 202
    before = await env.snapshot()
    r = await env.post(_txt(1), "Other.txt")
    d = _dup(r, "duplicate_identical", IDENT_MSG)
    assert d.allowed_actions == ["cancel"]
    assert d.suggested_filename is None
    assert str(d.existing.id) == first.json()["id"]
    assert d.existing.filename == "A.txt"
    assert await env.snapshot() == before
    r = await env.post(_txt(1), "A.txt")  # same file, same name: identical wins
    _dup(r, "duplicate_identical", IDENT_MSG)
    assert await env.snapshot() == before


async def test_ac_2_4_04_case_same_name_different_content_409_duplicate_name(env: _Env) -> None:
    v1 = (SEED / "HR_Leave_Policy_v1.pdf").read_bytes()
    v2 = (SEED / "HR_Leave_Policy_v2.pdf").read_bytes()
    first = await env.post(v1, "Policy.pdf")
    assert first.status_code == 202
    async with env.sessions() as s:  # spec 2.4.5: a pending row would offer only keep_both/cancel
        await s.execute(update(Document).where(Document.status == "pending").values(status="ready"))
        await s.commit()
    before = await env.snapshot()
    r = await env.post(v2, "Policy.pdf")
    d = _dup(r, "duplicate_name", NAME_MSG)
    assert d.allowed_actions == ["replace", "keep_both", "cancel"]
    assert d.suggested_filename == "Policy (2).pdf"
    assert str(d.existing.id) == first.json()["id"]
    assert await env.snapshot() == before


async def test_ac_2_4_04_replace_on_identical_file_refused(env: _Env) -> None:
    assert (await env.post(_txt(1), "A.txt")).status_code == 202
    before = await env.snapshot()
    for name in ("A.txt", "Z.txt"):
        r = await env.post(_txt(1), name, on_conflict="replace")
        d = _dup(r, "duplicate_identical", IDENT_MSG)
        assert d.allowed_actions == ["cancel"]
    assert await env.snapshot() == before


async def test_ac_2_4_04_keep_both_with_existing_name_409_new_suggestion(env: _Env) -> None:
    await env.insert(env.seed.ad, "Policy.pdf", _txt(10))
    await env.insert(env.seed.ad, "Policy (2).pdf", _txt(11))
    before = await env.snapshot()
    r = await env.post(
        _txt(3), "Policy.pdf", on_conflict="keep_both", new_filename="Policy (2).pdf"
    )
    d = _dup(r, "duplicate_name", NAME_MSG)
    assert d.existing.filename == "Policy (2).pdf"
    assert d.suggested_filename == "Policy (3).pdf"
    r = await env.post(_txt(3), "Policy.pdf", on_conflict="keep_both", new_filename="Policy.pdf")
    d = _dup(r, "duplicate_name", NAME_MSG)
    assert d.existing.filename == "Policy.pdf"
    assert d.suggested_filename == "Policy (3).pdf"
    assert await env.snapshot() == before


async def test_fr_2_4_06_keep_both_with_free_name_202(env: _Env) -> None:
    await env.insert(env.seed.ad, "Policy.pdf", _txt(1))
    r = await env.post(
        _txt(2), "Policy.pdf", on_conflict="keep_both", new_filename="Policy (2).pdf"
    )
    assert r.status_code == 202, r.text
    assert r.json()["filename"] == "Policy (2).pdf"
    assert r.json()["version"] == 1
    rows = {row.filename: row for row in await env.rows()}
    new = rows["Policy (2).pdf"]
    assert new.version_group_id == new.id
    assert new.content_hash == hashlib.sha256(_txt(2)).hexdigest()
    assert len(env.recorder.calls) == 1
    r = await env.post(
        _txt(3), "Policy.pdf", on_conflict="keep_both", new_filename="../x/Policy v2.pdf"
    )
    assert r.status_code == 202, r.text
    assert r.json()["filename"] == "Policy v2.pdf"


async def test_fr_2_4_06_keep_both_on_identical_refused(env: _Env) -> None:
    assert (await env.post(_txt(1), "A.txt")).status_code == 202
    before = await env.snapshot()
    r = await env.post(_txt(1), "A.txt", on_conflict="keep_both", new_filename="A2.txt")
    _dup(r, "duplicate_identical", IDENT_MSG)
    assert await env.snapshot() == before


@pytest.mark.parametrize("status", ["failed", "pending", "processing"])
async def test_identical_matches_failed_pending_processing_document(env: _Env, status: str) -> None:
    extra: dict[str, Any] = {"error_message": "Could not read"} if status == "failed" else {}
    row = await env.insert(env.seed.ad, "A.txt", _txt(1), status=status, **extra)
    r = await env.post(_txt(1), "Other.txt")
    d = _dup(r, "duplicate_identical", IDENT_MSG)
    assert d.existing.id == row.id
    assert d.existing.status == status
    assert d.existing.error_message == extra.get("error_message")


@pytest.mark.parametrize("status", ["superseded", "deleting"])
async def test_superseded_and_deleting_rows_ignored(env: _Env, status: str) -> None:
    await env.insert(env.seed.ad, "A.txt", _txt(1), status=status)
    r = await env.post(_txt(1), "A.txt")
    assert r.status_code == 202, r.text


async def test_duplicate_check_is_scope_isolated(env: _Env) -> None:
    rb = await env.post(_txt(1), "A.txt", user=env.seed.bd)
    assert rb.status_code == 202
    await env.insert(env.seed.u, "A.txt", _txt(1), scope="personal")
    r = await env.post(_txt(1), "A.txt")
    assert r.status_code == 202, r.text
    r = await env.post(_txt(1), "A.txt", user=env.seed.bd)
    d = _dup(r, "duplicate_identical", IDENT_MSG)
    assert str(d.existing.id) == rb.json()["id"]


async def test_fr_2_4_06_action_without_a_conflict_refused(env: _Env) -> None:
    msg = "No file with this name exists any more. Upload it again."
    forms: list[dict[str, Any]] = [
        {"on_conflict": "replace"},
        {"on_conflict": "keep_both", "new_filename": "New2.txt"},
    ]
    for form in forms:
        r = await env.post(_txt(1), "New.txt", **form)
        assert _conflict(r, 409, "conflict", msg) == {}
    assert await env.snapshot() == (0, 0, 0)


async def test_on_conflict_and_new_filename_validation_422(env: _Env) -> None:
    await env.insert(env.seed.ad, "Policy.pdf", _txt(1))
    r = await env.post(_txt(2), "Policy.pdf", on_conflict="cancel")
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert any("on_conflict" in f["field"] for f in err["details"]["fields"])
    extras: list[dict[str, Any]] = [{}, {"new_filename": "   "}, {"new_filename": "x" * 256}]
    for extra in extras:
        r = await env.post(_txt(2), "Policy.pdf", on_conflict="keep_both", **extra)
        assert r.status_code == 422, r.text
        err = r.json()["error"]
        assert (err["code"], err["message"]) == ("validation_error", VALIDATION)
        assert err["details"]["fields"][0]["field"] == "new_filename"
    assert await env.snapshot() == (1, 0, 0)


async def test_concurrent_identical_uploads_one_202_one_409(slow_env: _Env) -> None:
    env = slow_env
    rs = await asyncio.gather(env.post(_txt(1), "A.txt"), env.post(_txt(1), "A.txt"))
    assert sorted(r.status_code for r in rs) == [202, 409]
    loser = next(r for r in rs if r.status_code == 409)
    assert loser.json()["error"]["code"] == "duplicate_identical"
    assert len(await env.rows()) == 1
    assert len(env.stored()) == 1


async def test_same_name_nfc_and_nfd_is_a_name_conflict(env: _Env) -> None:
    assert (await env.post(_txt(1), "Café.pdf")).status_code == 202
    r = await env.post(_txt(2), "Café.pdf")
    d = _dup(r, "duplicate_name", NAME_MSG)
    assert d.existing.filename == "Café.pdf"


async def test_name_match_is_case_sensitive(env: _Env) -> None:
    assert (await env.post(_txt(1), "Policy.pdf")).status_code == 202
    assert (await env.post(_txt(2), "policy.pdf")).status_code == 202
    assert len(await env.rows()) == 2


async def test_duplicate_refusal_logs_no_filename_or_text(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    secret_name = "Secret-Policy-Name.txt"
    body = b"Zebra-quartz-body-that-must-not-be-logged\n"
    await env.post(body, secret_name)
    caplog.set_level(logging.INFO)
    r1 = await env.post(body, "Another-Name.txt")  # identical
    r2 = await env.post(b"Different body.\n", secret_name)  # same name
    assert (r1.status_code, r2.status_code) == (409, 409)
    records = [x for x in caplog.records if x.getMessage() == "duplicate upload refused"]
    assert {x.kind for x in records} == {"duplicate_identical", "duplicate_name"}  # type: ignore[attr-defined]
    for x in records:
        assert x.existing_doc_id  # type: ignore[attr-defined]
    for x in caplog.records:
        blob = x.getMessage() + repr(x.__dict__)
        for forbidden in (secret_name, "Another-Name", "Zebra-quartz"):
            assert forbidden not in blob
