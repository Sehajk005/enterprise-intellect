"""SignupService with fake repositories for 1.6.2."""

import inspect
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from pydantic import SecretStr

from app.core.errors import EmailTakenError, InviteInvalidError
from app.core.scope import Scope
from app.core.security import generate_invite_code, hash_invite_code, verify_password
from app.models import Invite, User
from app.models.enums import UserRole
from app.repositories.users import UserRepository
from app.services.auth import SignupService

PW = "correct-horse-battery"  # pragma: allowlist secret
T = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
ORG = uuid.uuid4()


class _FakeInvites:
    def __init__(self, invite: Invite | None, *, mark_ok: bool = True, log: list[str]) -> None:
        self.invite = invite
        self.mark_ok = mark_ok
        self.log = log
        self.lookup_hash: str | None = None
        self.mark_args: tuple[Scope, uuid.UUID, datetime] | None = None

    async def get_by_hash_for_update(self, code_hash: str) -> Invite | None:
        self.log.append("lookup")
        self.lookup_hash = code_hash
        return self.invite

    async def mark_used(self, scope: Scope, invite_id: uuid.UUID, *, at: datetime) -> bool:
        self.log.append("mark_used")
        self.mark_args = (scope, invite_id, at)
        return self.mark_ok


class _FakeUsers:
    def __init__(self, *, taken: bool = False, log: list[str]) -> None:
        self.taken = taken
        self.log = log
        self.call: tuple[Scope, str, str] | None = None

    async def create_user(self, scope: Scope, *, email: str, password_hash: str) -> User | None:
        self.log.append("create_user")
        self.call = (scope, email, password_hash)
        if self.taken:
            return None
        return User(
            id=scope.user_id,
            organization_id=scope.organization_id,
            email=email,
            password_hash=password_hash,
            role="user",
        )


class _Untouchable:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"repository touched: {name}")


def _invite(**over: Any) -> Invite:
    base: dict[str, Any] = {
        "id": uuid.uuid4(),
        "organization_id": ORG,
        "code_hash": "x",
        "expires_at": T + timedelta(days=1),
        "created_by": uuid.uuid4(),
        "used_by": None,
        "used_at": None,
    }
    base.update(over)
    return Invite(**base)


def _svc(
    invite: Invite | None,
    *,
    taken: bool = False,
    mark_ok: bool = True,
) -> tuple[SignupService, _FakeUsers, _FakeInvites, list[str]]:
    log: list[str] = []
    users = _FakeUsers(taken=taken, log=log)
    invites = _FakeInvites(invite, mark_ok=mark_ok, log=log)
    svc = SignupService(cast(Any, users), cast(Any, invites), clock=lambda: T)
    return svc, users, invites, log


async def test_ac_1_6_02_service_creates_user_role_user_and_spends_invite() -> None:
    c = generate_invite_code()
    inv = _invite()
    svc, users, invites, log = _svc(inv)
    result = await svc.signup(c, "new@example.test", SecretStr(PW))
    assert result.role == "user"
    assert result.email == "new@example.test"
    assert log == ["lookup", "create_user", "mark_used"]
    assert invites.lookup_hash == hash_invite_code(c)
    assert users.call is not None
    scope, _email, pw_hash = users.call
    assert scope.organization_id == inv.organization_id
    assert scope.role is UserRole.USER
    assert scope.user_id == result.id
    assert pw_hash.startswith("$argon2id$")
    assert verify_password(pw_hash, PW)
    assert PW not in pw_hash
    assert invites.mark_args == (scope, inv.id, T)


async def test_ac_1_6_03_service_rejects_unknown_used_expired_malformed() -> None:
    c = generate_invite_code()
    cases = [
        None,
        _invite(used_at=T),
        _invite(expires_at=T),
        _invite(expires_at=T - timedelta(seconds=1)),
    ]
    for inv in cases:
        svc, _users, _invites, log = _svc(inv)
        with pytest.raises(InviteInvalidError):
            await svc.signup(c, "new@example.test", SecretStr(PW))
        assert "create_user" not in log
        assert "mark_used" not in log
    svc2 = SignupService(cast(Any, _Untouchable()), cast(Any, _Untouchable()), clock=lambda: T)
    with pytest.raises(InviteInvalidError):
        await svc2.signup("not-a-code", "new@example.test", SecretStr(PW))


async def test_edge_service_normalises_code_before_lookup() -> None:
    c = generate_invite_code()
    for variant in (c.lower(), c.replace("-", " "), c.replace("-", "")):
        svc, _users, invites, _log = _svc(_invite())
        await svc.signup(variant, "new@example.test", SecretStr(PW))
        assert invites.lookup_hash == hash_invite_code(c)


async def test_ac_1_6_05_service_email_taken_does_not_mark_used() -> None:
    svc, _users, _invites, log = _svc(_invite(), taken=True)
    with pytest.raises(EmailTakenError):
        await svc.signup(generate_invite_code(), "new@example.test", SecretStr(PW))
    assert "mark_used" not in log


async def test_fr_1_6_03_service_mark_used_false_raises_invite_invalid() -> None:
    svc, _users, _invites, _log = _svc(_invite(), mark_ok=False)
    with pytest.raises(InviteInvalidError):
        await svc.signup(generate_invite_code(), "new@example.test", SecretStr(PW))


def test_ac_1_6_04_no_role_or_org_input_anywhere() -> None:
    assert list(inspect.signature(SignupService.signup).parameters) == [
        "self",
        "invite_code",
        "email",
        "password",
    ]
    assert list(inspect.signature(UserRepository.create_user).parameters) == [
        "self",
        "scope",
        "email",
        "password_hash",
    ]
