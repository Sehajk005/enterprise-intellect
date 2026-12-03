"""Integration tests for 1.2.1 against the Compose Postgres (docker compose up -d db)."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.models import (
    AuditLog,
    Base,
    Chat,
    Document,
    Invite,
    Message,
    Organization,
    RefreshToken,
    UsageLog,
    User,
)

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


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


async def _add(sessions: Sessions, *objects: Base) -> None:
    """Insert one object at a time (no relationships, so order matters) and commit."""
    async with sessions() as s:
        for obj in objects:
            s.add(obj)
            await s.flush()
        await s.commit()


async def _expect_violation(sessions: Sessions, obj: Base, constraint: str) -> None:
    with pytest.raises(IntegrityError) as exc:
        await _add(sessions, obj)
    assert f'"{constraint}"' in str(exc.value.orig)


async def _delete(sessions: Sessions, model: Any, row_id: uuid.UUID) -> None:
    async with sessions() as s:
        await s.execute(delete(model).where(model.id == row_id))
        await s.commit()


async def _get(sessions: Sessions, model: Any, row_id: uuid.UUID) -> Any:
    async with sessions() as s:
        return await s.get(model, row_id)


def _hash() -> str:
    return uuid.uuid4().hex + uuid.uuid4().hex


def _soon() -> datetime:
    return datetime.now(UTC) + timedelta(days=1)


def _user(org: Organization, **kw: Any) -> User:
    kw.setdefault("id", uuid.uuid4())
    kw.setdefault("email", f"{uuid.uuid4().hex}@example.test")
    kw.setdefault("password_hash", "not-a-real-hash")
    return User(organization_id=org.id, **kw)


def _document(org: Organization, uploader: User, **kw: Any) -> Document:
    kw.setdefault("scope", "kb")
    kw.setdefault("filename", "a.pdf")
    kw.setdefault("mime_type", "application/pdf")
    kw.setdefault("size_bytes", 10)
    kw.setdefault("content_hash", _hash())
    kw.setdefault("namespace", org.active_kb_namespace)
    kw.setdefault("raw_path", "raw/key")
    return Document(organization_id=org.id, uploaded_by=uploader.id, **kw)


def _chat(org: Organization, user: User, **kw: Any) -> Chat:
    kw.setdefault("id", uuid.uuid4())
    kw.setdefault("mode", "kb")
    return Chat(organization_id=org.id, user_id=user.id, **kw)


def _message(chat: Chat, **kw: Any) -> Message:
    kw.setdefault("id", uuid.uuid4())
    kw.setdefault("role", "user")
    kw.setdefault("content", "hello")
    return Message(chat_id=chat.id, organization_id=chat.organization_id, **kw)


def _audit(org: Organization, actor: User, **kw: Any) -> AuditLog:
    kw.setdefault("action", "doc.upload")
    return AuditLog(organization_id=org.id, actor_user_id=actor.id, **kw)


def _usage(org: Organization, **kw: Any) -> UsageLog:
    kw.setdefault("id", uuid.uuid4())
    kw.setdefault("kind", "answer")
    kw.setdefault("model", "test-model")
    return UsageLog(organization_id=org.id, **kw)


def _token(user: User, **kw: Any) -> RefreshToken:
    kw.setdefault("id", uuid.uuid4())
    return RefreshToken(user_id=user.id, token_hash=_hash(), expires_at=_soon(), **kw)


async def _org_and_user(sessions: Sessions) -> tuple[Organization, User]:
    org = Organization(name="Acme")
    user = _user(org)
    await _add(sessions, org, user)
    return org, user


# I1
async def test_create_all_builds_nine_tables(db_engine: AsyncEngine, schema: None) -> None:
    async with db_engine.connect() as conn:
        rows = await conn.execute(
            text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
        )
        names = {r[0] for r in rows}
    assert {
        "organizations",
        "users",
        "invites",
        "refresh_tokens",
        "chats",
        "messages",
        "documents",
        "audit_log",
        "usage_log",
    } <= names


# I2 (spec test)
async def test_check_rejects_invalid_role(sessions: Sessions) -> None:
    org = Organization(name="Acme")
    await _add(sessions, org)
    await _expect_violation(sessions, _user(org, role="superuser"), "ck_users_role")
    await _add(sessions, _user(org, role="admin"))


# I3 (spec test)
async def test_check_rejects_kb_document_with_owner(sessions: Sessions) -> None:
    org, user = await _org_and_user(sessions)
    doc = _document(org, user, scope="kb", owner_user_id=user.id)
    await _expect_violation(sessions, doc, "ck_documents_scope_owner")


# I4
async def test_check_rejects_personal_document_without_owner(sessions: Sessions) -> None:
    org, user = await _org_and_user(sessions)
    doc = _document(org, user, scope="personal", owner_user_id=None)
    await _expect_violation(sessions, doc, "ck_documents_scope_owner")
    await _add(
        sessions,
        _document(org, user, scope="kb"),
        _document(org, user, scope="personal", owner_user_id=user.id),
    )


# I5
@pytest.mark.parametrize(
    ("case", "constraint"),
    [
        ("chats.mode", "ck_chats_mode"),
        ("messages.role", "ck_messages_role"),
        ("messages.status", "ck_messages_status"),
        ("documents.scope", "ck_documents_scope"),
        ("documents.status", "ck_documents_status"),
        ("audit_log.action", "ck_audit_log_action"),
        ("usage_log.kind", "ck_usage_log_kind"),
    ],
)
async def test_check_rejects_invalid_enum_values(
    db_engine: AsyncEngine, sessions: Sessions, case: str, constraint: str
) -> None:
    org, user = await _org_and_user(sessions)
    chat = _chat(org, user)
    await _add(sessions, chat)
    if case == "chats.mode":
        # A bogus mode also breaks the compound CHECK, which sorts first, so Postgres would
        # never report ck_chats_mode. Drop it to isolate the CHECK under test; the
        # function-scoped schema fixture rebuilds the table for the next test.
        async with db_engine.begin() as conn:
            await conn.execute(
                text("ALTER TABLE chats DROP CONSTRAINT ck_chats_kb_has_no_document")
            )
    bad: dict[str, Base] = {
        "chats.mode": _chat(org, user, mode="bogus"),
        "messages.role": _message(chat, role="bogus"),
        "messages.status": _message(chat, status="bogus"),
        "documents.scope": _document(org, user, scope="bogus"),
        "documents.status": _document(org, user, status="bogus"),
        "audit_log.action": _audit(org, user, action="bogus"),
        "usage_log.kind": _usage(org, kind="bogus"),
    }
    await _expect_violation(sessions, bad[case], constraint)


# I5b
async def test_invalid_chat_mode_rejected_with_full_schema(sessions: Sessions) -> None:
    org, user = await _org_and_user(sessions)
    with pytest.raises(IntegrityError) as exc:
        await _add(sessions, _chat(org, user, mode="bogus"))
    message = str(exc.value.orig)
    # Both chats CHECKs fail for a bogus mode; which one Postgres reports does not matter here.
    assert '"ck_chats_mode"' in message or '"ck_chats_kb_has_no_document"' in message


# I6
async def test_check_chat_document_rule(sessions: Sessions) -> None:
    org, user = await _org_and_user(sessions)
    doc = _document(org, user, scope="personal", owner_user_id=user.id)
    await _add(sessions, doc)
    kb_chat = _chat(org, user, mode="kb", document_id=doc.id)
    await _expect_violation(sessions, kb_chat, "ck_chats_kb_has_no_document")
    await _add(sessions, _chat(org, user, mode="upload", document_id=None))


# I7
async def test_check_numeric_bounds(sessions: Sessions) -> None:
    org, user = await _org_and_user(sessions)
    await _expect_violation(
        sessions, _document(org, user, version=0), "ck_documents_version_positive"
    )
    await _expect_violation(
        sessions,
        _user(org, passkey_failed_attempts=-1),
        "ck_users_passkey_failed_attempts_nonneg",
    )


# I8
async def test_unique_email_per_org(sessions: Sessions) -> None:
    org = Organization(name="Acme")
    other = Organization(name="Other")
    email = "same@example.test"
    await _add(sessions, org, other, _user(org, email=email))
    await _expect_violation(sessions, _user(org, email=email), "uq_users_organization_id_email")
    await _add(sessions, _user(other, email=email))


# I9
async def test_unique_version_per_group(sessions: Sessions) -> None:
    org, user = await _org_and_user(sessions)
    group = uuid.uuid4()
    await _add(sessions, _document(org, user, version_group_id=group, version=1))
    await _expect_violation(
        sessions,
        _document(org, user, version_group_id=group, version=1),
        "uq_documents_version_group_id_version",
    )


# I10
async def test_server_defaults_applied_and_loaded(sessions: Sessions) -> None:
    org = Organization(name="Acme")
    user = _user(org)
    chat = _chat(org, user)
    message = _message(chat)
    audit = _audit(org, user)
    doc = _document(org, user)
    usage = _usage(org)
    await _add(sessions, org, user, chat, message, audit, doc, usage)

    # Attributes are read from the detached objects: no refresh, no lazy load (eager_defaults).
    assert user.role == "user"
    assert user.passkey_failed_attempts == 0
    assert user.must_change_password is False
    assert user.created_at.tzinfo is not None
    assert user.updated_at.tzinfo is not None
    assert chat.title == "New chat"
    assert chat.updated_at is not None
    assert message.status == "complete"
    assert message.citations == []
    assert message.created_at is not None
    assert audit.detail == {}
    assert audit.created_at is not None
    assert doc.status == "pending"
    assert doc.version == 1
    assert doc.updated_at is not None
    assert (usage.input_tokens, usage.output_tokens, usage.latency_ms) == (0, 0, 0)
    assert org.created_at is not None

    stored = await _get(sessions, Organization, org.id)
    assert stored.active_kb_namespace == f"org_{org.id}_kb"
    stored_doc = await _get(sessions, Document, doc.id)
    assert stored_doc.version_group_id == doc.id


# I11
async def test_on_delete_set_null_and_cascade(sessions: Sessions) -> None:
    org, user = await _org_and_user(sessions)
    linked = _document(org, user, scope="personal", owner_user_id=user.id)
    kept = _document(org, user, scope="personal", owner_user_id=user.id, filename="b.pdf")
    chat = _chat(org, user, mode="upload", document_id=linked.id)
    message = _message(chat)
    second = _token(user)
    first = _token(user)
    await _add(sessions, linked, kept, chat, message, second, first)
    async with sessions() as s:
        row = await s.get(RefreshToken, first.id)
        assert row is not None
        row.replaced_by = second.id
        await s.commit()

    await _delete(sessions, Document, linked.id)
    stored_chat = await _get(sessions, Chat, chat.id)
    assert stored_chat is not None
    assert stored_chat.document_id is None

    await _delete(sessions, RefreshToken, second.id)
    stored_token = await _get(sessions, RefreshToken, first.id)
    assert stored_token is not None
    assert stored_token.replaced_by is None

    await _delete(sessions, User, user.id)
    async with sessions() as s:
        assert (await s.scalars(select(Chat))).all() == []
        assert (await s.scalars(select(Message))).all() == []
        assert (await s.scalars(select(RefreshToken))).all() == []
        assert (await s.scalars(select(Document))).all() == []


# I12
async def test_on_delete_restrict(sessions: Sessions) -> None:
    org, actor = await _org_and_user(sessions)
    with pytest.raises(IntegrityError) as exc:
        await _delete(sessions, Organization, org.id)
    assert '"fk_users_organization_id_organizations"' in str(exc.value.orig)

    await _add(sessions, _audit(org, actor))
    with pytest.raises(IntegrityError) as exc:
        await _delete(sessions, User, actor.id)
    assert '"fk_audit_log_actor_user_id_users"' in str(exc.value.orig)

    inviter = _user(org, role="admin")
    invitee = _user(org)
    invite = Invite(
        organization_id=org.id,
        code_hash=_hash(),
        expires_at=_soon(),
        created_by=inviter.id,
        used_by=invitee.id,
        used_at=datetime.now(UTC),
    )
    usage = _usage(org, user_id=invitee.id)
    await _add(sessions, inviter, invitee, invite, usage)
    with pytest.raises(IntegrityError) as exc:
        await _delete(sessions, User, inviter.id)
    assert '"fk_invites_created_by_users"' in str(exc.value.orig)

    await _delete(sessions, User, invitee.id)
    stored_invite = await _get(sessions, Invite, invite.id)
    assert stored_invite is not None
    assert stored_invite.used_by is None
    stored_usage = await _get(sessions, UsageLog, usage.id)
    assert stored_usage is not None
    assert stored_usage.user_id is None
