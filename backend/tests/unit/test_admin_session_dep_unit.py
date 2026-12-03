"""Unit tests for 1.5.4: decode_admin_token, resolve_admin_session, require_admin_session (no DB)."""

import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from fastapi import APIRouter
from fastapi.params import Depends as DependsParam
from fastapi.routing import APIRoute, APIWebSocketRoute, iter_route_contexts
from starlette.routing import BaseRoute

from app.api.v1 import admin as admin_module
from app.api.v1 import admin_session as admin_session_module
from app.core import deps
from app.core.config import Settings, get_settings
from app.core.deps import (
    ADMIN_TOKEN_HEADER,
    AdminSessionDep,
    require_admin_role,
    require_admin_session,
)
from app.core.errors import AdminSessionRequiredError, ForbiddenError
from app.core.scope import Scope
from app.core.security import (
    AdminClaims,
    create_access_token,
    create_admin_token,
    decode_admin_token,
)
from app.main import create_app
from app.models import User
from app.models.enums import UserRole
from app.services import admin_session
from app.services.admin_session import AdminSessionService
from app.services.auth import CurrentUser

OTHER_SECRET = "another-secret-that-is-at-least-32-chars-long"  # pragma: allowlist secret
ROLE_ONLY = {"/api/v1/admin/passkey", "/api/v1/admin/unlock"}
MESSAGE = "Unlock Admin Mode to continue."


class _Untouchable:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("must not be touched")


@pytest.fixture(autouse=True)
def _clear_settings() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _settings() -> Settings:
    return get_settings()


def _current(role: str = "admin") -> CurrentUser:
    uid, oid = uuid.uuid4(), uuid.uuid4()
    user = User(
        id=uid,
        organization_id=oid,
        email="a@x.test",
        role=role,
        password_hash="ph",  # pragma: allowlist secret
    )
    return CurrentUser(
        user=user, scope=Scope(organization_id=oid, user_id=uid, role=UserRole(role))
    )


def _service() -> AdminSessionService:
    return AdminSessionService(_Untouchable(), _Untouchable(), _settings())  # type: ignore[arg-type]


def _mint(
    current: CurrentUser,
    *,
    user_id: uuid.UUID | None = None,
    org_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> str:
    return create_admin_token(
        _settings(),
        user_id=user_id or current.scope.user_id,
        organization_id=org_id or current.scope.organization_id,
        now=now,
    )


def _expired_now() -> datetime:
    ttl = timedelta(minutes=_settings().admin_token_ttl_min)
    return datetime.now(UTC) - ttl - timedelta(seconds=10)


def _claims_dict(**over: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "sub": str(uuid.uuid4()),
        "org": str(uuid.uuid4()),
        "scope": "admin",
        "exp": int(time.time()) + 86_400,
    }
    d.update(over)
    return d


def _sign(payload: dict[str, Any], secret: str | None = None, alg: str = "HS256") -> str:
    return jwt.encode(payload, secret or _settings().jwt_secret.get_secret_value(), algorithm=alg)


def _assert_session_error(exc: AdminSessionRequiredError, token: str | None = None) -> None:
    assert exc.status_code == 403
    assert exc.code == "admin_session_required"
    assert exc.message == MESSAGE
    assert exc.details == {}
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True
    if token:
        assert token not in str(exc)


def test_decode_admin_token_round_trip() -> None:
    u, o = uuid.uuid4(), uuid.uuid4()
    token = create_admin_token(_settings(), user_id=u, organization_id=o)
    claims = decode_admin_token(_settings(), token)
    exp = jwt.decode(token, options={"verify_signature": False})["exp"]
    assert claims == AdminClaims(
        user_id=u, organization_id=o, expires_at=datetime.fromtimestamp(exp, UTC)
    )
    assert claims.expires_at.tzinfo is not None


_BAD_CASES = [
    "expired",
    "wrong_secret",
    "hs512",
    "alg_none",
    "scope_user",
    "sub_not_uuid",
    "org_not_uuid",
    "sub_int",
    "exp_str",
    "access_token",
    "empty",
    "garbage",
    "missing_sub",
    "missing_org",
    "missing_scope",
    "missing_exp",
]


def _bad_token(name: str) -> str:
    """Mint one bad token now (not at collection), after the isolated settings are active."""
    if name.startswith("missing_"):
        d = _claims_dict()
        del d[name.removeprefix("missing_")]
        return _sign(d)
    builders: dict[str, Callable[[], str]] = {
        "expired": lambda: _mint(_current(), now=_expired_now()),
        "wrong_secret": lambda: _sign(_claims_dict(), OTHER_SECRET),
        "hs512": lambda: _sign(_claims_dict(), alg="HS512"),
        "alg_none": lambda: jwt.encode(_claims_dict(), key="", algorithm="none"),
        "scope_user": lambda: _sign(_claims_dict(scope="user")),
        "sub_not_uuid": lambda: _sign(_claims_dict(sub="nope")),
        "org_not_uuid": lambda: _sign(_claims_dict(org="nope")),
        "sub_int": lambda: _sign(_claims_dict(sub=5)),
        "exp_str": lambda: _sign(_claims_dict(exp="soon")),
        "access_token": lambda: create_access_token(
            _settings(),
            user_id=uuid.uuid4(),
            organization_id=uuid.uuid4(),
            role=UserRole.ADMIN,
        ),
        "empty": lambda: "",
        "garbage": lambda: "not-a-jwt",
    }
    return builders[name]()


@pytest.mark.parametrize("name", _BAD_CASES)
def test_decode_admin_token_rejects_bad_tokens(name: str) -> None:
    token = _bad_token(name)
    with pytest.raises(AdminSessionRequiredError) as ei:
        decode_admin_token(_settings(), token)
    _assert_session_error(ei.value, token)


def test_decode_admin_token_expiry_boundary() -> None:
    s = _settings()
    u, o = uuid.uuid4(), uuid.uuid4()
    ttl = timedelta(minutes=s.admin_token_ttl_min)
    now = datetime.now(UTC)
    inside = create_admin_token(
        s, user_id=u, organization_id=o, now=now - ttl - timedelta(seconds=2)
    )
    assert decode_admin_token(s, inside).user_id == u
    outside = create_admin_token(
        s, user_id=u, organization_id=o, now=now - ttl - timedelta(seconds=10)
    )
    with pytest.raises(AdminSessionRequiredError):
        decode_admin_token(s, outside)
    fresh = decode_admin_token(s, create_admin_token(s, user_id=u, organization_id=o))
    ahead = (fresh.expires_at - datetime.now(UTC)).total_seconds()
    assert abs(ahead - s.admin_token_ttl_min * 60) <= 2
    assert s.admin_token_ttl_min == 15


def test_admin_session_required_error_shape() -> None:
    e = AdminSessionRequiredError()
    assert e.status_code == 403
    assert e.code == "admin_session_required"
    assert e.message == MESSAGE
    assert isinstance(e, ForbiddenError)
    assert e.commit_on_error is False


def test_ac_1_5_04_resolve_accepts_matching_admin_token() -> None:
    current = _current()
    assert _service().resolve_admin_session(current, _mint(current)) is current


def test_ac_1_5_04_resolve_refuses_user_role(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []

    def _spy(*a: Any, **k: Any) -> None:
        called.append("x")

    monkeypatch.setattr(admin_session, "decode_admin_token", _spy)
    current = _current("user")
    for token in (_mint(current), None):
        with pytest.raises(AdminSessionRequiredError):
            _service().resolve_admin_session(current, token)
    assert called == []


@pytest.mark.parametrize("token", [None, ""])
def test_ac_1_5_04_resolve_refuses_missing_token(token: str | None) -> None:
    with pytest.raises(AdminSessionRequiredError):
        _service().resolve_admin_session(_current(), token)


def test_ac_1_5_04_resolve_refuses_expired_token() -> None:
    current = _current()
    with pytest.raises(AdminSessionRequiredError):
        _service().resolve_admin_session(current, _mint(current, now=_expired_now()))


@pytest.mark.parametrize("which", ["sub", "org", "both"])
def test_ac_1_5_04_resolve_refuses_another_admins_token(which: str) -> None:
    current = _current()
    token = _mint(
        current,
        user_id=uuid.uuid4() if which in ("sub", "both") else None,
        org_id=uuid.uuid4() if which in ("org", "both") else None,
    )
    with pytest.raises(AdminSessionRequiredError):
        _service().resolve_admin_session(current, token)


def test_resolve_refuses_access_token_as_admin_token() -> None:
    current = _current()
    token = create_access_token(
        _settings(),
        user_id=current.scope.user_id,
        organization_id=current.scope.organization_id,
        role=UserRole.ADMIN,
    )
    with pytest.raises(AdminSessionRequiredError):
        _service().resolve_admin_session(current, token)


async def test_require_admin_session_dependency_delegates() -> None:
    assert ADMIN_TOKEN_HEADER == "X-Admin-Token"
    current = _current()
    assert (
        await deps.require_admin_session(current, _service(), admin_token=_mint(current)) is current
    )
    with pytest.raises(AdminSessionRequiredError):
        await deps.require_admin_session(current, _service(), admin_token=None)
    meta = AdminSessionDep.__metadata__  # type: ignore[attr-defined]
    assert len(meta) == 1
    assert isinstance(meta[0], DependsParam)
    assert meta[0].dependency is require_admin_session


def test_admin_router_mounts_require_admin_session() -> None:
    router = admin_module.router
    assert router.prefix == "/admin"
    assert len(router.dependencies) == 1
    assert router.dependencies[0].dependency is require_admin_session
    role_deps = [d.dependency for d in admin_session_module.router.dependencies]
    assert require_admin_role in role_deps
    assert require_admin_session not in role_deps


def _tree_calls(dependant: Any) -> set[Any]:
    calls = {dependant.call}
    for sub in dependant.dependencies:
        calls |= _tree_calls(sub)
    return calls


def _own_routes(router: APIRouter) -> Iterator[BaseRoute]:
    """Routes on `router` or on routers included into it (FastAPI wraps those in _IncludedRouter)."""
    for r in router.routes:
        child = getattr(r, "original_router", None)
        if isinstance(child, APIRouter):
            yield from _own_routes(child)
        else:
            yield r


def test_nfr_1_5_03_admin_router_only_has_dependency_routes() -> None:
    for r in _own_routes(admin_module.router):
        assert isinstance(r, (APIRoute, APIWebSocketRoute)), (
            f"{type(r).__name__} {getattr(r, 'path', None)!r} on admin.router gets neither the "
            "/admin prefix nor require_admin_session; use @router.get/post/..."
        )


async def test_nfr_1_5_03_every_admin_route_is_guarded() -> None:
    app = create_app()
    try:
        seen: set[str] = set()
        # FastAPI 0.165 includes routers lazily, so walk the effective route contexts.
        for route in iter_route_contexts(app.routes):
            path = route.path
            assert path is not None, (
                f"{type(route.original_route).__name__} has no path; host-based routes bypass the guard"
            )
            if not path.startswith("/api/v1/admin"):
                continue
            original = route.original_route
            assert isinstance(original, (APIRoute, APIWebSocketRoute)), (
                f"{path}: {type(original).__name__} under /admin does not get router "
                "dependencies; use @router.get/post/... so require_admin_session applies"
            )
            seen.add(path)
            calls = _tree_calls(route.dependant)
            if path in ROLE_ONLY:
                assert require_admin_role in calls
                assert require_admin_session not in calls
            else:
                assert require_admin_session in calls
        assert ROLE_ONLY <= seen
        assert {r.path for r in admin_session_module.router.routes} == {  # type: ignore[attr-defined]
            "/admin/passkey",
            "/admin/unlock",
        }
    finally:
        await app.state.db_engine.dispose()
