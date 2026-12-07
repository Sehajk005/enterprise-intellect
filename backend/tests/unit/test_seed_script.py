"""Seed script: input checks, exit codes and output (no database)."""

import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from app.core.config import ConfigError, Settings
from app.models.enums import UserRole
from scripts import seed
from scripts.seed import SeedError, SeedResult, normalize_seed_input
from scripts.seed_documents import DocumentsResult

PW = "a-long-enough-password"  # pragma: allowlist secret
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "seed.py"


def _result(
    *, org_created: bool, admin_created: bool, role: UserRole = UserRole.ADMIN
) -> SeedResult:
    return SeedResult(
        organization_id=uuid.uuid4(),
        organization_created=org_created,
        admin_id=uuid.uuid4(),
        admin_email="admin@example.com",
        admin_created=admin_created,
        admin_role=role,
    )


def _fake_run(monkeypatch: pytest.MonkeyPatch, result: SeedResult | Exception) -> list[int]:
    calls: list[int] = []

    async def fake(
        settings: Settings, *, reset: bool = False, demo_users: bool = False
    ) -> SeedResult:
        calls.append(1)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(seed, "run", fake)
    _skip_documents_step(monkeypatch)
    return calls


def _skip_documents_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """``main`` also runs the documents step (spec 2.6.1); these tests are about the accounts."""

    async def fake_documents(settings: Settings, accounts: SeedResult) -> DocumentsResult:
        return DocumentsResult(index_created=False, rows=())

    monkeypatch.setattr(seed, "run_documents", fake_documents)
    monkeypatch.setattr(seed, "report_documents", lambda settings, docs: 0)


def test_normalize_lowercases_and_strips_email_and_org() -> None:
    data = normalize_seed_input("  Acme Corp ", "  Admin@Example.COM ", PW)
    assert data.org_name == "Acme Corp"
    assert data.admin_email == "admin@example.com"
    assert data.admin_password == PW


@pytest.mark.parametrize(
    ("org", "email", "password", "variable"),
    [
        ("  ", "a@b.co", PW, "SEED_ORG_NAME"),
        ("x" * 201, "a@b.co", PW, "SEED_ORG_NAME"),
        ("Acme", "  ", PW, "SEED_ADMIN_EMAIL"),
        ("Acme", "adminexample.com", PW, "SEED_ADMIN_EMAIL"),
        ("Acme", "@example.com", PW, "SEED_ADMIN_EMAIL"),
        ("Acme", "a" * 320 + "@b.co", PW, "SEED_ADMIN_EMAIL"),
        ("Acme", "a@b.co", "short-pw9", "SEED_ADMIN_PASSWORD"),
    ],
)
def test_normalize_rejects_bad_input(org: str, email: str, password: str, variable: str) -> None:
    with pytest.raises(SeedError) as info:
        normalize_seed_input(org, email, password)
    assert variable in str(info.value)
    assert password not in str(info.value)


def test_normalize_accepts_ten_character_password() -> None:
    assert normalize_seed_input("Acme", "a@b.co", "0123456789").admin_password == "0123456789"


def test_main_first_run_prints_created_and_returns_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", PW)
    _fake_run(monkeypatch, _result(org_created=True, admin_created=True))
    assert seed.main([]) == 0
    out = capsys.readouterr()
    assert out.out.count("created") == 2
    assert "already exists" not in out.out
    assert "admin@example.com" in out.out
    assert PW not in out.out + out.err


def test_main_rerun_prints_already_exists(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_run(monkeypatch, _result(org_created=False, admin_created=False))
    assert seed.main([]) == 0
    assert capsys.readouterr().out.count("already exists") == 2


def test_main_config_error_returns_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom() -> Settings:
        raise ConfigError("Invalid configuration: nope")

    monkeypatch.setattr(seed, "load_settings", boom)
    calls = _fake_run(monkeypatch, _result(org_created=True, admin_created=True))
    assert seed.main([]) == 1
    err = capsys.readouterr().err
    assert "Invalid configuration" in err
    assert "Traceback" not in err
    assert calls == []


@pytest.mark.parametrize(
    "error",
    [
        SeedError("SEED_ADMIN_PASSWORD must be at least 10 characters"),
        OSError("connect ... postgres:secret@host"),
        OperationalError("stmt", None, Exception("postgres:secret@host")),
    ],
)
def test_main_seed_error_and_db_error_return_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    _fake_run(monkeypatch, error)
    assert seed.main([]) == 1
    err = capsys.readouterr().err
    assert "seed:" in err
    assert "secret" not in err
    if not isinstance(error, SeedError):
        assert type(error).__name__ in err


def test_main_existing_non_admin_returns_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_run(monkeypatch, _result(org_created=False, admin_created=False, role=UserRole.USER))
    assert seed.main([]) == 1
    assert "not promoted" in capsys.readouterr().err


def test_script_runs_as_a_file_from_any_cwd(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "usage:" in proc.stdout
