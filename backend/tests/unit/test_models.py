"""Unit tests for 1.2.1: the nine SQLAlchemy models (no DB needed)."""

import uuid
from enum import StrEnum
from typing import Any

import pytest
from sqlalchemy import (
    CHAR,
    REAL,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Integer,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import UnaryExpression

from app.models import (
    AuditAction,
    Base,
    ChatMode,
    DocScope,
    DocStatus,
    Document,
    MessageRole,
    MessageStatus,
    Organization,
    UsageKind,
    UserRole,
)
from app.models.enums import sql_in
from app.models.organization import kb_namespace_for

TABLE_NAMES = [
    "organizations",
    "users",
    "invites",
    "refresh_tokens",
    "chats",
    "messages",
    "documents",
    "audit_log",
    "usage_log",
]

# Transcribed by hand from Backend Schema section 3:
# {table: {column: (sa_type_class, length_or_None, nullable)}}
ColumnSpec = tuple[type, int | None, bool]
UUID_ = (Uuid, None, False)
UUID_NULL = (Uuid, None, True)
TS = (DateTime, None, False)
TS_NULL = (DateTime, None, True)

EXPECTED_COLUMNS: dict[str, dict[str, ColumnSpec]] = {
    "organizations": {
        "id": UUID_,
        "name": (String, 200, False),
        "active_kb_namespace": (String, 100, False),
        "created_at": TS,
    },
    "users": {
        "id": UUID_,
        "organization_id": UUID_,
        "email": (String, 320, False),
        "password_hash": (String, 255, False),
        "role": (String, 16, False),
        "admin_passkey_hash": (String, 255, True),
        "passkey_failed_attempts": (SmallInteger, None, False),
        "passkey_locked_until": TS_NULL,
        "must_change_password": (Boolean, None, False),
        "created_at": TS,
        "updated_at": TS,
    },
    "invites": {
        "id": UUID_,
        "organization_id": UUID_,
        "code_hash": (CHAR, 64, False),
        "expires_at": TS,
        "created_by": UUID_,
        "used_by": UUID_NULL,
        "used_at": TS_NULL,
        "created_at": TS,
    },
    "refresh_tokens": {
        "id": UUID_,
        "user_id": UUID_,
        "token_hash": (CHAR, 64, False),
        "expires_at": TS,
        "revoked_at": TS_NULL,
        "replaced_by": UUID_NULL,
        "created_at": TS,
    },
    "chats": {
        "id": UUID_,
        "organization_id": UUID_,
        "user_id": UUID_,
        "mode": (String, 16, False),
        "title": (String, 200, False),
        "document_id": UUID_NULL,
        "created_at": TS,
        "updated_at": TS,
    },
    "messages": {
        "id": UUID_,
        "chat_id": UUID_,
        "organization_id": UUID_,
        "role": (String, 16, False),
        "content": (Text, None, False),
        "status": (String, 16, False),
        "citations": (postgresql.JSONB, None, False),
        "rewritten_query": (Text, None, True),
        "top_score": (REAL, None, True),
        "request_id": (String, 64, True),
        "created_at": TS,
    },
    "documents": {
        "id": UUID_,
        "organization_id": UUID_,
        "scope": (String, 16, False),
        "owner_user_id": UUID_NULL,
        "uploaded_by": UUID_,
        "filename": (String, 255, False),
        "mime_type": (String, 100, False),
        "size_bytes": (Integer, None, False),
        "content_hash": (CHAR, 64, False),
        "category": (String, 50, True),
        "effective_date": (Date, None, True),
        "version": (Integer, None, False),
        "version_group_id": UUID_,
        "status": (String, 16, False),
        "error_message": (Text, None, True),
        "namespace": (String, 100, False),
        "chunker_version": (String, 20, True),
        "embedding_model": (String, 50, True),
        "embedding_dim": (SmallInteger, None, True),
        "chunk_count": (Integer, None, True),
        "page_count": (Integer, None, True),
        "token_count": (Integer, None, True),
        "raw_path": (String, 500, False),
        "text_path": (String, 500, True),
        "superseded_by": UUID_NULL,
        "summary": (Text, None, True),
        "key_points": (postgresql.JSONB, None, True),
        "summary_prompt_version": (String, 20, True),
        "key_points_prompt_version": (String, 20, True),
        "created_at": TS,
        "updated_at": TS,
    },
    "audit_log": {
        "id": UUID_,
        "organization_id": UUID_,
        "actor_user_id": UUID_,
        "action": (String, 32, False),
        "target_document_id": UUID_NULL,
        "target_user_id": UUID_NULL,
        "detail": (postgresql.JSONB, None, False),
        "request_id": (String, 64, True),
        "created_at": TS,
    },
    "usage_log": {
        "id": UUID_,
        "organization_id": UUID_,
        "user_id": UUID_NULL,
        "request_id": (String, 64, True),
        "kind": (String, 16, False),
        "model": (String, 50, False),
        "input_tokens": (Integer, None, False),
        "output_tokens": (Integer, None, False),
        "latency_ms": (Integer, None, False),
        "created_at": TS,
    },
}


def _table(name: str) -> Table:
    return Base.metadata.tables[name]


# U1
def test_metadata_has_exactly_nine_tables() -> None:
    assert set(Base.metadata.tables) == set(TABLE_NAMES)


# U2
@pytest.mark.parametrize("table_name", TABLE_NAMES)
def test_columns_match_schema_doc(table_name: str) -> None:
    expected = EXPECTED_COLUMNS[table_name]
    columns = _table(table_name).c
    assert {c.name for c in columns} == set(expected)
    for name, (type_class, length, nullable) in expected.items():
        col = columns[name]
        assert type(col.type) is type_class, f"{table_name}.{name}: {col.type!r}"
        if type_class in (String, CHAR):
            assert getattr(col.type, "length", None) == length, f"{table_name}.{name}"
        if type_class is DateTime:
            assert getattr(col.type, "timezone", False) is True, f"{table_name}.{name}"
        assert col.nullable is nullable, f"{table_name}.{name}"


# U3
@pytest.mark.parametrize("table_name", TABLE_NAMES)
def test_primary_key_is_uuid_id(table_name: str) -> None:
    table = _table(table_name)
    assert tuple(c.name for c in table.primary_key.columns) == ("id",)
    assert isinstance(table.c.id.type, Uuid)
    assert table.c.id.default is not None


# U4
def test_timestamps_per_table() -> None:
    with_updated_at = set()
    for name in TABLE_NAMES:
        columns = _table(name).c
        created = columns["created_at"]
        assert isinstance(created.type, DateTime)
        assert created.type.timezone is True
        assert created.nullable is False
        assert created.server_default is not None
        assert created.onupdate is None
        if "updated_at" in columns:
            with_updated_at.add(name)
            updated = columns["updated_at"]
            assert isinstance(updated.type, DateTime)
            assert updated.type.timezone is True
            assert updated.nullable is False
            assert updated.server_default is not None
            assert updated.onupdate is not None
    assert with_updated_at == {"users", "chats", "documents"}


# U5
SERVER_DEFAULTS: dict[tuple[str, str], str] = {
    ("users", "role"): "'user'",
    ("users", "passkey_failed_attempts"): "0",
    ("users", "must_change_password"): "false",
    ("chats", "title"): "'New chat'",
    ("messages", "status"): "'complete'",
    ("messages", "citations"): "'[]'",
    ("documents", "version"): "1",
    ("documents", "status"): "'pending'",
    ("audit_log", "detail"): "'{}'",
    ("usage_log", "input_tokens"): "0",
    ("usage_log", "output_tokens"): "0",
    ("usage_log", "latency_ms"): "0",
}


def test_server_defaults_match_doc() -> None:
    dialect = postgresql.dialect()
    # No statement is needed to render a column default, which the type stubs do not allow for.
    ddl_compiler: Any = dialect.ddl_compiler
    ddl = ddl_compiler(dialect, None)
    for (table_name, column), literal in SERVER_DEFAULTS.items():
        col = _table(table_name).c[column]
        assert col.server_default is not None, f"{table_name}.{column}"
        rendered = ddl.get_column_default_string(col)
        assert literal in rendered, f"{table_name}.{column}: {rendered}"

    # Nothing else (besides the timestamps) has a server default: in particular
    # organizations.active_kb_namespace, documents.version_group_id and the nullable columns.
    actual = {
        (t, c.name)
        for t in TABLE_NAMES
        for c in _table(t).c
        if c.server_default is not None and c.name not in ("created_at", "updated_at")
    }
    assert actual == set(SERVER_DEFAULTS)
    assert _table("organizations").c.active_kb_namespace.server_default is None
    assert _table("documents").c.version_group_id.server_default is None
    assert _table("users").c.admin_passkey_hash.server_default is None
    assert _table("documents").c.summary.server_default is None


# U6
ENUM_VALUES: list[tuple[type[StrEnum], list[str]]] = [
    (UserRole, ["user", "admin"]),
    (ChatMode, ["kb", "upload"]),
    (MessageRole, ["user", "assistant"]),
    (MessageStatus, ["complete", "not_found", "error"]),
    (DocScope, ["kb", "personal"]),
    (DocStatus, ["pending", "processing", "ready", "failed", "superseded", "deleting"]),
    (
        AuditAction,
        [
            "doc.upload",
            "doc.replace",
            "doc.delete",
            "doc.retry",
            "invite.create",
            "user.password_reset",
            "admin.unlock",
            "admin.unlock_failed",
        ],
    ),
    (UsageKind, ["embed_doc", "embed_query", "rewrite", "answer", "summary", "key_points"]),
]


@pytest.mark.parametrize(("enum_cls", "values"), ENUM_VALUES)
def test_enum_values_match_doc(enum_cls: type[StrEnum], values: list[str]) -> None:
    assert sorted(m.value for m in enum_cls) == sorted(values)


# U7
@pytest.mark.parametrize(
    ("enum_cls", "table_name", "column", "max_length"),
    [
        (UserRole, "users", "role", 16),
        (ChatMode, "chats", "mode", 16),
        (MessageRole, "messages", "role", 16),
        (MessageStatus, "messages", "status", 16),
        (DocScope, "documents", "scope", 16),
        (DocStatus, "documents", "status", 16),
        (AuditAction, "audit_log", "action", 32),
        (UsageKind, "usage_log", "kind", 16),
    ],
)
def test_enum_values_fit_column_length(
    enum_cls: type[StrEnum], table_name: str, column: str, max_length: int
) -> None:
    col_type = _table(table_name).c[column].type
    assert isinstance(col_type, String)
    assert col_type.length == max_length
    for member in enum_cls:
        assert len(member.value) <= max_length


# U8
def test_sql_in_renders_check_text() -> None:
    assert sql_in("role", UserRole) == "role IN ('user', 'admin')"


# U9
EXPECTED_CHECKS: dict[str, set[str]] = {
    "organizations": set(),
    "users": {"ck_users_role", "ck_users_passkey_failed_attempts_nonneg"},
    "invites": set(),
    "refresh_tokens": set(),
    "chats": {"ck_chats_mode", "ck_chats_kb_has_no_document"},
    "messages": {"ck_messages_role", "ck_messages_status"},
    "documents": {
        "ck_documents_scope",
        "ck_documents_status",
        "ck_documents_scope_owner",
        "ck_documents_version_positive",
    },
    "audit_log": {"ck_audit_log_action"},
    "usage_log": {"ck_usage_log_kind"},
}


def _checks(table_name: str) -> dict[str, str]:
    return {
        str(c.name): str(c.sqltext)
        for c in _table(table_name).constraints
        if isinstance(c, CheckConstraint)
    }


def test_check_constraints_named_and_complete() -> None:
    for table_name in TABLE_NAMES:
        assert set(_checks(table_name)) == EXPECTED_CHECKS[table_name], table_name

    enum_checks: list[tuple[str, str, type[StrEnum]]] = [
        ("users", "ck_users_role", UserRole),
        ("chats", "ck_chats_mode", ChatMode),
        ("messages", "ck_messages_role", MessageRole),
        ("messages", "ck_messages_status", MessageStatus),
        ("documents", "ck_documents_scope", DocScope),
        ("documents", "ck_documents_status", DocStatus),
        ("audit_log", "ck_audit_log_action", AuditAction),
        ("usage_log", "ck_usage_log_kind", UsageKind),
    ]
    for table_name, check_name, enum_cls in enum_checks:
        sql = _checks(table_name)[check_name]
        for member in enum_cls:
            assert f"'{member.value}'" in sql, f"{check_name}: {member.value}"

    assert "owner_user_id IS NULL" in _checks("documents")["ck_documents_scope_owner"]
    assert "document_id IS NULL" in _checks("chats")["ck_chats_kb_has_no_document"]


# U10
EXPECTED_FKS: dict[tuple[str, str], tuple[str, str]] = {
    ("users", "organization_id"): ("organizations", "RESTRICT"),
    ("invites", "organization_id"): ("organizations", "RESTRICT"),
    ("chats", "organization_id"): ("organizations", "RESTRICT"),
    ("messages", "organization_id"): ("organizations", "RESTRICT"),
    ("documents", "organization_id"): ("organizations", "RESTRICT"),
    ("audit_log", "organization_id"): ("organizations", "RESTRICT"),
    ("usage_log", "organization_id"): ("organizations", "RESTRICT"),
    ("invites", "created_by"): ("users", "RESTRICT"),
    ("invites", "used_by"): ("users", "SET NULL"),
    ("refresh_tokens", "user_id"): ("users", "CASCADE"),
    ("refresh_tokens", "replaced_by"): ("refresh_tokens", "SET NULL"),
    ("chats", "user_id"): ("users", "CASCADE"),
    ("chats", "document_id"): ("documents", "SET NULL"),
    ("messages", "chat_id"): ("chats", "CASCADE"),
    ("documents", "owner_user_id"): ("users", "CASCADE"),
    ("documents", "uploaded_by"): ("users", "RESTRICT"),
    ("documents", "superseded_by"): ("documents", "SET NULL"),
    ("audit_log", "actor_user_id"): ("users", "RESTRICT"),
    ("usage_log", "user_id"): ("users", "SET NULL"),
}


def test_foreign_keys_and_on_delete() -> None:
    actual: dict[tuple[str, str], tuple[str, str]] = {}
    for table_name in TABLE_NAMES:
        for col in _table(table_name).c:
            assert len(col.foreign_keys) <= 1
            for fk in col.foreign_keys:
                target, target_column = fk.target_fullname.split(".")
                assert target_column == "id"
                actual[(table_name, col.name)] = (target, str(fk.ondelete).upper())
    assert actual == EXPECTED_FKS

    assert not _table("audit_log").c.target_document_id.foreign_keys
    assert not _table("audit_log").c.target_user_id.foreign_keys
    assert "organization_id" not in _table("refresh_tokens").c
    assert "organization_id" not in _table("organizations").c


# U11
@pytest.mark.parametrize(
    "table_name",
    ["users", "invites", "chats", "messages", "documents", "audit_log", "usage_log"],
)
def test_organization_id_on_every_data_table(table_name: str) -> None:
    col = _table(table_name).c.organization_id
    assert isinstance(col.type, Uuid)
    assert col.nullable is False
    (fk,) = col.foreign_keys
    assert fk.target_fullname == "organizations.id"
    assert str(fk.ondelete).upper() == "RESTRICT"


# U12: (name, ((column, is_desc), ...), unique)
IndexSpec = tuple[str, tuple[tuple[str, bool], ...], bool]


def _asc(*names: str) -> tuple[tuple[str, bool], ...]:
    return tuple((n, False) for n in names)


EXPECTED_INDEXES: dict[str, set[IndexSpec]] = {
    "organizations": set(),
    "users": {("uq_users_organization_id_email", _asc("organization_id", "email"), True)},
    "invites": {("uq_invites_code_hash", _asc("code_hash"), True)},
    "refresh_tokens": {
        ("uq_refresh_tokens_token_hash", _asc("token_hash"), True),
        ("ix_refresh_tokens_user_id", _asc("user_id"), False),
    },
    "chats": {
        ("ix_chats_sidebar", (*_asc("user_id", "mode"), ("updated_at", True)), False),
    },
    "messages": {("ix_messages_chat_id_created_at", _asc("chat_id", "created_at"), False)},
    "documents": {
        (
            "ix_documents_dup_name",
            _asc("organization_id", "scope", "owner_user_id", "filename"),
            False,
        ),
        (
            "ix_documents_dup_hash",
            _asc("organization_id", "scope", "owner_user_id", "content_hash"),
            False,
        ),
        (
            "ix_documents_admin_list",
            (*_asc("organization_id", "scope", "status"), ("created_at", True)),
            False,
        ),
        ("uq_documents_version_group_id_version", _asc("version_group_id", "version"), True),
    },
    "audit_log": {
        (
            "ix_audit_log_org_created_at",
            (*_asc("organization_id"), ("created_at", True)),
            False,
        ),
    },
    "usage_log": {
        ("ix_usage_log_org_created_at", _asc("organization_id", "created_at"), False),
    },
}


def _index_column(expr: Any) -> tuple[str, bool]:
    if isinstance(expr, UnaryExpression):
        assert expr.modifier is operators.desc_op
        element: Any = expr.element
        return (element.name, True)
    return (expr.name, False)


def _indexes_and_uniques(table: Table) -> set[IndexSpec]:
    found: set[IndexSpec] = set()
    for index in table.indexes:
        columns = tuple(_index_column(e) for e in index.expressions)
        found.add((str(index.name), columns, bool(index.unique)))
    for constraint in table.constraints:
        if isinstance(constraint, UniqueConstraint):
            columns = tuple((c.name, False) for c in constraint.columns)
            found.add((str(constraint.name), columns, True))
    return found


@pytest.mark.parametrize("table_name", TABLE_NAMES)
def test_indexes_and_uniques(table_name: str) -> None:
    assert _indexes_and_uniques(_table(table_name)) == EXPECTED_INDEXES[table_name]


# U13 (1.1.4 IN-06)
def test_every_mapper_has_eager_defaults() -> None:
    mappers = {m.local_table.description: m for m in Base.registry.mappers}
    assert set(mappers) == set(TABLE_NAMES)
    for name, mapper in mappers.items():
        assert mapper.eager_defaults is True, name


# U14
def _document(**kw: Any) -> Document:
    return Document(
        organization_id=uuid.uuid4(),
        scope="kb",
        uploaded_by=uuid.uuid4(),
        filename="a.pdf",
        **kw,
    )


def test_python_side_derived_defaults() -> None:
    org = Organization(name="Acme")
    assert isinstance(org.id, uuid.UUID)
    assert org.id.version == 4
    assert org.active_kb_namespace == f"org_{org.id}_kb"

    doc = _document()
    assert isinstance(doc.id, uuid.UUID)
    assert doc.version_group_id == doc.id

    explicit_id = uuid.uuid4()
    org2 = Organization(id=explicit_id, name="Acme")
    assert org2.id == explicit_id
    assert org2.active_kb_namespace == f"org_{explicit_id}_kb"
    assert Organization(name="Acme", active_kb_namespace="custom").active_kb_namespace == "custom"

    doc2 = _document(id=explicit_id)
    assert doc2.version_group_id == explicit_id
    group = uuid.uuid4()
    assert _document(version_group_id=group).version_group_id == group


def test_derived_defaults_treat_none_as_absent() -> None:
    org = Organization(id=None, name="Acme")
    assert isinstance(org.id, uuid.UUID)
    assert org.active_kb_namespace == f"org_{org.id}_kb"
    other = Organization(id=None, name="Other")
    assert other.active_kb_namespace != org.active_kb_namespace
    unnamed = Organization(name="Acme", active_kb_namespace=None)
    assert unnamed.active_kb_namespace == f"org_{unnamed.id}_kb"

    doc = _document(id=None)
    assert isinstance(doc.id, uuid.UUID)
    assert doc.version_group_id == doc.id
    doc2 = _document(version_group_id=None)
    assert doc2.version_group_id == doc2.id


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_derived_defaults_treat_blank_namespace_as_absent(blank: str) -> None:
    # "" is Pinecone's default namespace, which every such organization would share.
    org = Organization(name="Acme", active_kb_namespace=blank)
    assert org.active_kb_namespace == f"org_{org.id}_kb"


def test_derived_defaults_normalise_string_id() -> None:
    explicit_id = uuid.uuid4()
    org = Organization(id=str(explicit_id).upper(), name="Acme")
    assert org.id == explicit_id
    assert org.active_kb_namespace == f"org_{explicit_id}_kb"

    doc = _document(id=str(explicit_id).upper())
    assert doc.id == explicit_id
    assert doc.version_group_id == explicit_id


def test_kb_namespace_for() -> None:
    org_id = uuid.uuid4()
    namespace = kb_namespace_for(org_id)
    assert namespace == "org_" + str(org_id) + "_kb"
    assert len(namespace) <= 100
