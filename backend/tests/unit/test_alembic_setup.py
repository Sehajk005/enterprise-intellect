"""Unit tests for 1.2.2: Alembic setup. No database."""

import configparser
import io
import re
import shutil
import subprocess
import sys
from pathlib import Path

from alembic.config import Config
from alembic.script import Script, ScriptDirectory

from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[2]

TABLES = (
    "organizations",
    "users",
    "invites",
    "refresh_tokens",
    "chats",
    "messages",
    "documents",
    "audit_log",
    "usage_log",
)

CHECK_NAMES = (
    "ck_users_role",
    "ck_users_passkey_failed_attempts_nonneg",
    "ck_chats_mode",
    "ck_chats_kb_has_no_document",
    "ck_messages_role",
    "ck_messages_status",
    "ck_documents_scope",
    "ck_documents_status",
    "ck_documents_scope_owner",
    "ck_documents_version_positive",
    "ck_audit_log_action",
    "ck_usage_log_kind",
)

INDEX_AND_UNIQUE_NAMES = (
    "uq_users_organization_id_email",
    "uq_invites_code_hash",
    "uq_refresh_tokens_token_hash",
    "ix_refresh_tokens_user_id",
    "ix_chats_sidebar",
    "ix_messages_chat_id_created_at",
    "ix_documents_dup_name",
    "ix_documents_dup_hash",
    "ix_documents_admin_list",
    "uq_documents_version_group_id_version",
    "ix_audit_log_org_created_at",
    "ix_usage_log_org_created_at",
)


def alembic_config(output_buffer: io.StringIO | None = None) -> Config:
    cfg = Config(BACKEND_DIR / "alembic.ini", output_buffer=output_buffer)
    cfg.attributes["configure_logger"] = False
    return cfg


def test_alembic_ini_has_no_database_url() -> None:
    text = (BACKEND_DIR / "alembic.ini").read_text(encoding="utf-8")
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(text)
    section = parser["alembic"]

    assert "sqlalchemy.url" not in section
    assert section["script_location"] == "%(here)s/alembic"
    assert "%(here)s" in section["prepend_sys_path"]
    # No URL hiding in a comment or under another key.
    assert "postgresql" not in text


def test_revision_chain_starts_at_0001_with_single_head() -> None:
    scripts = ScriptDirectory.from_config(alembic_config())

    assert list(scripts.get_bases()) == ["0001"]
    assert len(scripts.get_heads()) == 1
    initial = scripts.get_revision("0001")
    assert initial is not None
    assert initial.down_revision is None
    assert Path(initial.path).name == "0001_initial.py"


def test_offline_sql_renders_full_schema() -> None:
    buffer = io.StringIO()

    command.upgrade(alembic_config(buffer), "head", sql=True)

    sql = buffer.getvalue()
    for table in TABLES:
        assert re.search(rf"CREATE TABLE {table} \(", sql), table
    for name in CHECK_NAMES + INDEX_AND_UNIQUE_NAMES:
        assert re.search(rf"\b{name}\b", sql), name
    assert sql.count("updated_at DESC") == 1
    assert sql.count("created_at DESC") == 2
    # The CASCADE foreign key must be created before the RESTRICT one (1.2.1 Q8).
    documents = re.search(r"CREATE TABLE documents \(.*?;", sql, re.DOTALL)
    assert documents is not None
    owner = documents.group(0).index("FOREIGN KEY(owner_user_id)")
    uploader = documents.group(0).index("FOREIGN KEY(uploaded_by)")
    assert owner < uploader
    assert re.search(r"(INSERT INTO|UPDATE) alembic_version[^;]*'0001'", sql)


def test_new_revision_passes_ruff_check_and_format(tmp_path: Path) -> None:
    # Work on a copy, so the probe revision never lands in the source tree.
    shutil.copy(BACKEND_DIR / "alembic.ini", tmp_path)
    shutil.copy(BACKEND_DIR / "pyproject.toml", tmp_path)
    shutil.copytree(
        BACKEND_DIR / "alembic",
        tmp_path / "alembic",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    cfg = Config(tmp_path / "alembic.ini")
    cfg.attributes["configure_logger"] = False

    script = command.revision(cfg, message="probe", rev_id="probe")

    assert isinstance(script, Script)
    for args in (["check"], ["format", "--check"]):
        result = subprocess.run(
            [sys.executable, "-m", "ruff", *args, script.path],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,  # the assert below reports ruff's output
        )
        assert result.returncode == 0, result.stdout + result.stderr


def test_dockerfile_runs_migrations_before_uvicorn() -> None:
    lines = (BACKEND_DIR / "Dockerfile").read_text(encoding="utf-8").splitlines()
    cmd_indexes = [i for i, line in enumerate(lines) if line.startswith("CMD")]
    assert cmd_indexes
    last = cmd_indexes[-1]
    cmd = lines[last]

    upgrade = cmd.find("alembic upgrade head")
    chain = cmd.find("&&", upgrade)
    server = cmd.find("exec uvicorn app.main:app", chain)
    assert 0 <= upgrade < chain < server, cmd
    assert not any(line.startswith("CMD") for line in lines[last + 1 :])


def test_migration_has_no_app_imports() -> None:
    path = BACKEND_DIR / "alembic" / "versions" / "0001_initial.py"
    source = path.read_text(encoding="utf-8")

    offending = re.findall(r"^\s*(?:from|import)\s+app(?:\.|\s|$).*", source, re.MULTILINE)
    assert offending == []
