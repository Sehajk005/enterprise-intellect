"""Access token create/decode tests for 1.4.2 (no database)."""

import base64
import json
import uuid
import warnings
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from jwt.warnings import InsecureKeyLengthWarning

from app.core.config import get_settings
from app.core.errors import UnauthorizedError
from app.core.security import (
    ACCESS_TOKEN_LEEWAY_SECONDS,
    AccessClaims,
    create_access_token,
    decode_access_token,
)
from app.models.enums import UserRole

OTHER_SECRET = "another-secret-that-is-at-least-32-chars-long"  # pragma: allowlist secret


def _secret() -> str:
    return get_settings().jwt_secret.get_secret_value()


def _raw(token: str) -> dict[str, Any]:
    return jwt.decode(token, _secret(), algorithms=["HS256"])


def _sign(payload: dict[str, Any], secret: str | None = None, algorithm: str = "HS256") -> str:
    return jwt.encode(payload, secret or _secret(), algorithm=algorithm)


def _payload(exp_offset: int = 600, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "sub": str(uuid.uuid4()),
        "org": str(uuid.uuid4()),
        "role": "user",
        "exp": int(datetime.now(UTC).timestamp()) + exp_offset,
        "jti": uuid.uuid4().hex,
    }
    payload.update(overrides)
    return payload


def _make(role: UserRole = UserRole.USER, now: datetime | None = None) -> str:
    return create_access_token(
        get_settings(),
        user_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        role=role,
        now=now,
    )


def test_access_token_has_exactly_required_claims_hs256() -> None:
    uid, oid = uuid.uuid4(), uuid.uuid4()
    token = create_access_token(
        get_settings(), user_id=uid, organization_id=oid, role=UserRole.ADMIN
    )
    assert jwt.get_unverified_header(token)["alg"] == "HS256"
    raw = _raw(token)
    assert set(raw) == {"sub", "org", "role", "exp", "jti"}
    assert raw["sub"] == str(uid)
    assert raw["org"] == str(oid)
    assert raw["role"] == "admin"


def test_access_token_lifetime_comes_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    token = _make(now=now)
    assert _raw(token)["exp"] - int(now.timestamp()) == 900
    monkeypatch.setenv("ACCESS_TOKEN_TTL_MIN", "5")
    get_settings.cache_clear()
    token = _make(now=now)
    assert _raw(token)["exp"] - int(now.timestamp()) == 300


def test_each_access_token_has_unique_jti() -> None:
    uid, oid = uuid.uuid4(), uuid.uuid4()
    a = create_access_token(get_settings(), user_id=uid, organization_id=oid, role=UserRole.USER)
    b = create_access_token(get_settings(), user_id=uid, organization_id=oid, role=UserRole.USER)
    assert _raw(a)["jti"] and _raw(b)["jti"]
    assert _raw(a)["jti"] != _raw(b)["jti"]


def test_decode_round_trip_returns_claims() -> None:
    uid, oid = uuid.uuid4(), uuid.uuid4()
    token = create_access_token(
        get_settings(), user_id=uid, organization_id=oid, role=UserRole.USER
    )
    claims = decode_access_token(get_settings(), token)
    assert isinstance(claims, AccessClaims)
    assert claims.user_id == uid
    assert claims.organization_id == oid
    assert claims.role == UserRole.USER
    assert claims.jti == _raw(token)["jti"]
    assert claims.expires_at.tzinfo is not None


def _expired_by(seconds: int) -> str:
    ttl = timedelta(minutes=get_settings().access_token_ttl_min)
    return _make(now=datetime.now(UTC) - ttl - timedelta(seconds=seconds))


def test_decode_rejects_expired_token() -> None:
    with pytest.raises(UnauthorizedError):
        decode_access_token(get_settings(), _expired_by(10))


def test_decode_allows_small_clock_skew() -> None:
    assert ACCESS_TOKEN_LEEWAY_SECONDS == 5
    claims = decode_access_token(get_settings(), _expired_by(1))
    assert isinstance(claims, AccessClaims)
    with pytest.raises(UnauthorizedError):
        decode_access_token(get_settings(), _expired_by(10))


def _b64(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _tampered_payload() -> str:
    token = _sign(_payload())
    header, payload, sig = token.split(".")
    padded = payload + "=" * (-len(payload) % 4)
    data = json.loads(base64.urlsafe_b64decode(padded))
    data["role"] = "admin"
    return f"{header}.{_b64(data)}.{sig}"


@pytest.mark.parametrize("kind", ["wrong_secret", "payload_swapped"])
def test_decode_rejects_tampered_token(kind: str) -> None:
    token = (
        _sign(_payload(), secret=OTHER_SECRET) if kind == "wrong_secret" else _tampered_payload()
    )
    with pytest.raises(UnauthorizedError):
        decode_access_token(get_settings(), token)


def _alg_none() -> str:
    return f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(_payload())}."


def _hs512() -> str:
    # Signed with the real secret so only the algorithm allow-list can reject it.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", InsecureKeyLengthWarning)
        return jwt.encode(_payload(), _secret(), algorithm="HS512")


@pytest.mark.parametrize("maker", [_alg_none, _hs512])
def test_decode_rejects_other_algorithms(maker: Any) -> None:
    with pytest.raises(UnauthorizedError):
        decode_access_token(get_settings(), maker())


@pytest.mark.parametrize("claim", ["sub", "org", "role", "exp", "jti"])
def test_decode_rejects_missing_claim(claim: str) -> None:
    payload = _payload()
    del payload[claim]
    with pytest.raises(UnauthorizedError):
        decode_access_token(get_settings(), _sign(payload))


@pytest.mark.parametrize(
    "overrides",
    [{"sub": "not-a-uuid"}, {"org": "123"}, {"role": "superuser"}, {"jti": ""}],
)
def test_decode_rejects_malformed_claims(overrides: dict[str, Any]) -> None:
    with pytest.raises(UnauthorizedError):
        decode_access_token(get_settings(), _sign(_payload(**overrides)))


@pytest.mark.parametrize("token", ["", "not-a-jwt", "a.b.c"])
def test_decode_rejects_garbage(token: str) -> None:
    with pytest.raises(UnauthorizedError):
        decode_access_token(get_settings(), token)


def test_decode_error_does_not_carry_token() -> None:
    token = _expired_by(10)
    with pytest.raises(UnauthorizedError) as info:
        decode_access_token(get_settings(), token)
    exc = info.value
    assert exc.message == "Please log in to continue."
    assert token not in str(exc)
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True
