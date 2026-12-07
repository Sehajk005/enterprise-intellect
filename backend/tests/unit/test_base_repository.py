"""Unit tests for 1.2.3: BaseRepository rules that need no database."""

import importlib
import inspect
import pkgutil
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast, get_type_hints

import pytest
from mypy import api as mypy_api
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories
from app.core.scope import Scope
from app.models import Base, Organization, RefreshToken, User
from app.models.enums import UserRole
from app.repositories.base import BaseRepository

BACKEND_DIR = Path(__file__).resolve().parents[2]


class _UserRepo(BaseRepository[User]):
    model = User


class _UntouchableSession:
    """Stands in for AsyncSession; any use of it (execute, add, flush, ...) fails the test."""

    def __getattr__(self, name: str) -> Any:
        pytest.fail(f"session.{name} was used")


def _untouchable_repo() -> _UserRepo:
    return _UserRepo(cast(AsyncSession, _UntouchableSession()))


# R1
@pytest.mark.parametrize("bad_model", [Organization, RefreshToken])
def test_subclass_with_org_less_model_is_rejected(bad_model: type[Base]) -> None:
    with pytest.raises(TypeError, match="organization_id"):

        class _OrgLessRepo(BaseRepository[Base]):
            model = bad_model


# R2
def test_subclass_without_model_is_rejected() -> None:
    with pytest.raises(TypeError, match="model"):

        class _NoModelRepo(BaseRepository[User]):
            pass


# R3
def test_select_always_filters_by_organization() -> None:
    scope = Scope(organization_id=uuid.uuid4(), user_id=uuid.uuid4(), role=UserRole.USER)
    repo = _untouchable_repo()

    compiled = repo._select(scope).compile(dialect=postgresql.dialect())

    where = str(compiled).split("WHERE", 1)[1]
    assert "users.organization_id = " in where
    assert list(compiled.params.values()) == [scope.organization_id]


@pytest.mark.parametrize("helper", ["_org_filter", "_select"])
def test_filter_helpers_reject_non_scope(helper: str) -> None:
    # Has the attribute the filter reads, but is not a Scope (e.g. a request body).
    lookalike = SimpleNamespace(organization_id=uuid.uuid4())
    repo = _untouchable_repo()

    with pytest.raises(TypeError, match="Scope"):
        getattr(repo, helper)(lookalike)


_UNSCOPED_CALLS: dict[str, Callable[[_UserRepo], Awaitable[object]]] = {
    "get": lambda repo: repo.get(None, uuid.uuid4()),  # type: ignore[arg-type]
    "get_or_raise": lambda repo: repo.get_or_raise(None, uuid.uuid4()),  # type: ignore[arg-type]
    "list_all": lambda repo: repo.list_all(None),  # type: ignore[arg-type]
    "add": lambda repo: repo.add(None, User()),  # type: ignore[arg-type]
    "delete": lambda repo: repo.delete(None, uuid.uuid4()),  # type: ignore[arg-type]
}


# R4
@pytest.mark.parametrize("method", sorted(_UNSCOPED_CALLS))
async def test_public_methods_reject_missing_scope_at_runtime(method: str) -> None:
    repo = _untouchable_repo()

    with pytest.raises(TypeError, match="Scope"):
        await _UNSCOPED_CALLS[method](repo)


# Plan 1.4.3 Q1: pre-authentication login lookup, there is no token yet, so no Scope.
# Plan 1.4.4 Q2: pre-authentication refresh lookup: the cookie is the credential, no Scope yet.
# Exact dotted names only; each entry must still exist (checked below).
_UNSCOPED_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {
        "app.repositories.users.UserRepository.list_by_email_any_org",
        "app.repositories.refresh_tokens.RefreshTokenRepository.get_by_hash_with_user",
        # Plan 1.6.2 Q3: pre-authentication signup lookup: the invite code is the credential, no Scope yet.
        "app.repositories.invites.InviteRepository.get_by_hash_for_update",
        # Plan 2.4.2 Q1: background-job bootstrap: the job gets only a doc id, no token, so no Scope.
        "app.repositories.documents.DocumentRepository.get_job_owner",
        # Plan 2.4.9 Q1: startup recovery bootstrap: no token at startup, each row's Scope is
        # rebuilt from the row. Only services/startup_recovery.py may call it (test L2).
        "app.repositories.documents.DocumentRepository.list_interrupted",
    }
)


# R5
def test_every_repository_method_takes_scope_first() -> None:
    modules = [
        importlib.import_module(info.name)
        for info in pkgutil.walk_packages(app.repositories.__path__, "app.repositories.")
    ]
    checked: set[str] = set()
    exempted: set[str] = set()
    for module in modules:
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ != module.__name__:
                continue
            for name in dir(cls):
                if name.startswith("_"):
                    continue
                attr = inspect.getattr_static(cls, name)
                # A static method has no self/cls to skip.
                skip = 0 if isinstance(attr, staticmethod) else 1
                if isinstance(attr, staticmethod | classmethod):
                    attr = attr.__func__
                if not inspect.isfunction(attr):
                    continue
                where = f"{cls.__module__}.{cls.__qualname__}.{name}"
                if where in _UNSCOPED_ALLOWLIST:
                    exempted.add(where)
                    continue
                params = list(inspect.signature(attr).parameters)[skip:]
                assert params[:1] == ["scope"], f"{where}: first parameter must be scope"
                assert get_type_hints(attr).get("scope") is Scope, f"{where}: scope: Scope"
                checked.add(name)
    assert {"get", "get_or_raise", "list_all", "add", "delete"} <= checked
    assert exempted == _UNSCOPED_ALLOWLIST, (
        f"stale allowlist entries: {_UNSCOPED_ALLOWLIST - exempted}"
    )


_SNIPPET_HEADER = """\
import uuid

from app.core.scope import Scope
from app.models import User
from app.repositories.base import BaseRepository


class UserRepo(BaseRepository[User]):
    model = User


"""

_BAD_SNIPPET = (
    _SNIPPET_HEADER
    + """\
async def calls(repo: UserRepo, row_id: uuid.UUID) -> None:
    await repo.get(row_id)  # bad
    await repo.get(None, row_id)  # bad
    await repo.get(row_id, row_id)  # bad
    await repo.list_all()  # bad
"""
)

_GOOD_SNIPPET = (
    _SNIPPET_HEADER
    + """\
async def calls(repo: UserRepo, scope: Scope, row_id: uuid.UUID) -> None:
    await repo.get(scope, row_id)
    await repo.get(scope, row_id)
    await repo.get(scope, row_id)
    await repo.list_all(scope)
"""
)


# R6
def test_mypy_flags_calls_without_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad = tmp_path / "bad.py"
    good = tmp_path / "good.py"
    bad.write_text(_BAD_SNIPPET, encoding="utf-8")
    good.write_text(_GOOD_SNIPPET, encoding="utf-8")
    bad_lines = {
        number
        for number, line in enumerate(_BAD_SNIPPET.splitlines(), start=1)
        if line.endswith("# bad")
    }
    monkeypatch.setenv("MYPYPATH", str(BACKEND_DIR))

    stdout, stderr, status = mypy_api.run(
        [
            str(bad),
            str(good),
            "--config-file",
            str(BACKEND_DIR / "pyproject.toml"),
            "--cache-dir",
            str(tmp_path / "cache"),
        ]
    )

    output = stdout + stderr
    assert status != 0, output
    errors = [line for line in stdout.splitlines() if ": error:" in line]
    assert not [line for line in errors if "good.py" in line], output
    found = [re.search(r"bad\.py:(\d+): error: .*\[([a-z-]+)\]$", line) for line in errors]
    matches = [match for match in found if match is not None]
    assert len(matches) == len(errors), output
    assert {int(match.group(1)) for match in matches} == bad_lines, output
    assert {match.group(2) for match in matches} <= {"call-arg", "arg-type"}, output
