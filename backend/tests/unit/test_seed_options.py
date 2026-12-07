"""Seed script --demo-users / --reset: options, output, delete order (no database)."""

import asyncio
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from app.core.config import Settings, load_settings
from app.models import Base
from app.models.enums import UserRole
from scripts import seed
from scripts.seed import (
    DEMO_ORG_NAME,
    DEMO_USERS,
    RESET_DELETE_ORDER,
    DemoOrg,
    DemoUserResult,
    ResetResult,
    SeedError,
    SeedResult,
    check_seed_options,
    normalize_seed_input,
)
from scripts.seed_documents import DocumentsResult

PW = "a-long-enough-password"  # pragma: allowlist secret
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "seed.py"


def _demo(key: str, *, created: bool, role: UserRole = UserRole.USER) -> DemoUserResult:
    return DemoUserResult(
        key=key,
        email=f"{key}@example.com",
        organization_name="Globex Corp" if key == "user_c" else "Acme Corp",
        organization_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        created=created,
        role=role,
    )


def _result(reset: ResetResult | None = None, demo: tuple[DemoUserResult, ...] = ()) -> SeedResult:
    return SeedResult(
        organization_id=uuid.uuid4(),
        organization_created=True,
        admin_id=uuid.uuid4(),
        admin_email="admin@example.com",
        admin_created=True,
        admin_role=UserRole.ADMIN,
        reset=reset,
        demo_users=demo,
    )


def _patch_run(monkeypatch: pytest.MonkeyPatch, result: SeedResult) -> list[dict[str, bool]]:
    calls: list[dict[str, bool]] = []

    async def fake(settings: Settings, *, reset: bool, demo_users: bool) -> SeedResult:
        calls.append({"reset": reset, "demo_users": demo_users})
        return result

    monkeypatch.setattr(seed, "run", fake)

    async def fake_documents(settings: Settings, accounts: SeedResult) -> DocumentsResult:
        return DocumentsResult(index_created=False, rows=())

    # main also runs the documents step (spec 2.6.1); these tests are about the accounts step
    monkeypatch.setattr(seed, "run_documents", fake_documents)
    monkeypatch.setattr(seed, "report_documents", lambda settings, docs: 0)
    return calls


def test_help_lists_demo_users_and_reset(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--demo-users" in proc.stdout
    assert "--reset" in proc.stdout


@pytest.mark.parametrize(
    "argv",
    [[], ["--demo-users"], ["--reset"], ["--reset", "--demo-users"]],
)
def test_main_passes_flags_to_run(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    calls = _patch_run(monkeypatch, _result())
    assert seed.main(argv) == 0
    assert calls == [{"reset": "--reset" in argv, "demo_users": "--demo-users" in argv}]


def test_main_prints_reset_and_demo_lines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", PW)
    demo = (
        _demo("user_a", created=True),
        _demo("user_b", created=True),
        _demo("user_c", created=False),
    )
    _patch_run(monkeypatch, _result(reset=ResetResult(2, 5), demo=demo))
    assert seed.main(["--reset", "--demo-users"]) == 0
    out = capsys.readouterr()
    lines = out.out.splitlines()
    assert lines[0] == "reset: removed 2 organization(s) and 5 user(s)"
    for email in ("user_a@example.com", "user_b@example.com", "user_c@example.com"):
        assert email in out.out
    assert '"Globex Corp"' in out.out
    demo_lines = [line for line in lines if line.startswith("user ")]
    assert len(demo_lines) == 3
    assert sum(line.endswith(" created") for line in demo_lines) == 2
    assert sum(line.endswith("already exists") for line in demo_lines) == 1
    assert PW not in out.out + out.err
    assert "$argon2" not in out.out + out.err


def test_main_demo_user_with_other_role_warns_but_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    demo = (_demo("user_a", created=False, role=UserRole.ADMIN),)
    _patch_run(monkeypatch, _result(demo=demo))
    assert seed.main(["--demo-users"]) == 0
    err = capsys.readouterr().err
    assert "user_a@example.com" in err
    assert "left unchanged" in err


def test_run_refuses_reset_in_production_before_db(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("JWT_SECRET", "prod-secret-0123456789abcdef0123456789abcdef")
    settings = load_settings()

    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("build_engine must not be called")

    monkeypatch.setattr(seed, "build_engine", boom)
    with pytest.raises(SeedError) as info:
        asyncio.run(seed.run(settings, reset=True))
    assert "--reset" in str(info.value)
    assert "APP_ENV" in str(info.value)
    assert seed.main(["--reset"]) == 1
    assert "seed:" in capsys.readouterr().err


def _input(org: str = "Acme Corp", email: str = "admin@example.com") -> seed.SeedInput:
    return normalize_seed_input(org, email, PW)


@pytest.mark.parametrize(
    ("org", "email", "reset", "demo_users", "variable"),
    [
        ("  globex CORP ", "admin@example.com", False, True, "SEED_ORG_NAME"),
        ("  globex CORP ", "admin@example.com", True, False, "SEED_ORG_NAME"),
        ("Acme Corp", "USER_A@example.com", False, True, "SEED_ADMIN_EMAIL"),
        ("  globex CORP ", "USER_A@example.com", False, False, None),
        ("Acme Corp", "admin@example.com", True, True, None),
    ],
)
def test_check_seed_options(
    org: str, email: str, reset: bool, demo_users: bool, variable: str | None
) -> None:
    data = _input(org, email)
    if variable is None:
        check_seed_options(data, reset=reset, demo_users=demo_users, is_production=False)
        return
    with pytest.raises(SeedError) as info:
        check_seed_options(data, reset=reset, demo_users=demo_users, is_production=False)
    assert variable in str(info.value)


def test_check_seed_options_refuses_reset_in_production() -> None:
    with pytest.raises(SeedError, match="--reset"):
        check_seed_options(_input(), reset=True, demo_users=False, is_production=True)
    with pytest.raises(SeedError, match="--demo-users"):
        check_seed_options(_input(), reset=False, demo_users=True, is_production=True)


def test_reset_delete_order_covers_every_table_child_first() -> None:
    names = [m.__table__.name for m in RESET_DELETE_ORDER]  # type: ignore[attr-defined]
    assert len(names) == len(set(names))
    assert set(names) == set(Base.metadata.tables)
    for table in Base.metadata.tables.values():
        for fk in table.foreign_keys:
            parent = fk.column.table.name
            if parent != table.name:
                assert names.index(table.name) < names.index(parent)
    keys = {u.key: u for u in DEMO_USERS}
    assert set(keys) == {"user_a", "user_b", "user_c"}
    assert keys["user_a"].org is DemoOrg.PRIMARY
    assert keys["user_b"].org is DemoOrg.PRIMARY
    assert keys["user_c"].org is DemoOrg.SECOND
    emails = [u.email for u in DEMO_USERS]
    assert len(set(emails)) == 3
    assert all(e == e.lower() for e in emails)
    assert DEMO_ORG_NAME == "Globex Corp"
