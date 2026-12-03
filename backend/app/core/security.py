"""Password hashing (argon2id, TRD section 8), access tokens and elevated admin tokens (HS256 JWT,
TRD section 10).
"""

import functools
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings
from app.core.errors import AdminSessionRequiredError, UnauthorizedError
from app.models.enums import UserRole

_hasher = PasswordHasher()

ACCESS_TOKEN_ALGORITHM: Final = "HS256"
ACCESS_TOKEN_LEEWAY_SECONDS: Final = 5
ADMIN_TOKEN_SCOPE: Final = "admin"
REFRESH_TOKEN_BYTES: Final = 32  # 256 bits (NFR-1.4-01)
INVITE_CODE_ALPHABET: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # pragma: allowlist secret
INVITE_CODE_LENGTH: Final = 26  # 26 x 5 bits = 130 bits (NFR-1.6-01)
INVITE_CODE_GROUP: Final = 4
_REQUIRED_CLAIMS: Final = ("sub", "org", "role", "exp", "jti")
_ADMIN_REQUIRED_CLAIMS: Final = ("sub", "org", "scope", "exp")


@dataclass(frozen=True, slots=True)
class AccessClaims:
    user_id: uuid.UUID
    organization_id: uuid.UUID
    role: UserRole
    jti: str
    expires_at: datetime  # aware UTC


@dataclass(frozen=True, slots=True)
class AdminClaims:
    user_id: uuid.UUID
    organization_id: uuid.UUID
    expires_at: datetime  # aware UTC


def create_access_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    organization_id: uuid.UUID,
    role: UserRole,
    now: datetime | None = None,
) -> str:
    """Sign an access token; ``now`` exists so tests can mint expired tokens."""
    issued = now or datetime.now(UTC)
    expires = issued + timedelta(minutes=settings.access_token_ttl_min)
    payload = {
        "sub": str(user_id),
        "org": str(organization_id),
        "role": UserRole(role).value,
        "exp": int(expires.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(
        payload, settings.jwt_secret.get_secret_value(), algorithm=ACCESS_TOKEN_ALGORITHM
    )


def create_admin_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    organization_id: uuid.UUID,
    now: datetime | None = None,
) -> str:
    """Sign an elevated admin token (TRD 10); ``now`` lets tests mint expired tokens."""
    issued = now or datetime.now(UTC)
    expires = issued + timedelta(minutes=settings.admin_token_ttl_min)
    payload = {
        "sub": str(user_id),
        "org": str(organization_id),
        "scope": ADMIN_TOKEN_SCOPE,
        "exp": int(expires.timestamp()),
    }
    return jwt.encode(
        payload, settings.jwt_secret.get_secret_value(), algorithm=ACCESS_TOKEN_ALGORITHM
    )


def decode_access_token(settings: Settings, token: str) -> AccessClaims:
    """Verify and parse a token; every failure is the same ``UnauthorizedError``."""
    try:
        data = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[ACCESS_TOKEN_ALGORITHM],
            options={"require": list(_REQUIRED_CLAIMS)},
            leeway=ACCESS_TOKEN_LEEWAY_SECONDS,
        )
        jti = data["jti"]
        if not isinstance(jti, str) or not jti:
            raise ValueError("bad jti")
        return AccessClaims(
            user_id=uuid.UUID(data["sub"]),
            organization_id=uuid.UUID(data["org"]),
            role=UserRole(data["role"]),
            jti=jti,
            expires_at=datetime.fromtimestamp(data["exp"], tz=UTC),
        )
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        # from None: no exception chain, so the token can never reach a log through it.
        raise UnauthorizedError() from None


def decode_admin_token(settings: Settings, token: str) -> AdminClaims:
    """Verify an elevated admin token (TRD 10); every failure is the same AdminSessionRequiredError."""
    try:
        data = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[ACCESS_TOKEN_ALGORITHM],
            options={"require": list(_ADMIN_REQUIRED_CLAIMS)},
            leeway=ACCESS_TOKEN_LEEWAY_SECONDS,
        )
        if data["scope"] != ADMIN_TOKEN_SCOPE:
            raise ValueError("not an admin token")
        return AdminClaims(
            user_id=uuid.UUID(data["sub"]),
            organization_id=uuid.UUID(data["org"]),
            expires_at=datetime.fromtimestamp(data["exp"], tz=UTC),
        )
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        # from None: no exception chain, so the token can never reach a log through it.
        raise AdminSessionRequiredError() from None


def hash_password(password: str) -> str:
    """Return an ``$argon2id$...`` hash with a random salt."""
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """True if ``password`` matches ``password_hash``; False for a mismatch, a bad hash or unencodable text."""
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError, UnicodeEncodeError):
        return False


def generate_refresh_token() -> str:
    """A new random 256-bit refresh token (43 URL-safe characters)."""
    return secrets.token_urlsafe(REFRESH_TOKEN_BYTES)


def hash_refresh_token(token: str) -> str:
    """SHA-256 hex digest; only this is stored, never the token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@functools.cache
def dummy_password_hash() -> str:
    """An argon2id hash nobody can match, so unknown-email logins cost one verify too."""
    return hash_password(secrets.token_urlsafe(32))


def generate_invite_code() -> str:
    """A new random invite code in display form: six groups of four and a final group of two."""
    raw = "".join(secrets.choice(INVITE_CODE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))
    return "-".join(
        raw[i : i + INVITE_CODE_GROUP] for i in range(0, INVITE_CODE_LENGTH, INVITE_CODE_GROUP)
    )


def normalize_invite_code(code: str) -> str:
    """Canonical form (D11): drop all whitespace and hyphens, upper-case. No validation."""
    return "".join(ch for ch in code if not ch.isspace() and ch != "-").upper()


def hash_invite_code(code: str) -> str:
    """SHA-256 hex of the normalised code; only this is stored, never the code."""
    return hashlib.sha256(normalize_invite_code(code).encode("utf-8")).hexdigest()


def is_well_formed_invite_code(code: str) -> bool:
    """True if the normalised code is exactly 26 Crockford base32 characters. Never raises."""
    n = normalize_invite_code(code)
    return len(n) == INVITE_CODE_LENGTH and all(ch in INVITE_CODE_ALPHABET for ch in n)
