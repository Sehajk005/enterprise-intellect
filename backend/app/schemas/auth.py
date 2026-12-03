"""Auth request/response schemas (Backend Schema §7). 1.4.1 adds the password rule only.

`NewPassword` is for passwords being set (signup, admin reset). `LoginIn.password` must
stay a plain `SecretStr` with no minimum, so a short password at login gives the same
401 `invalid_credentials` as any wrong password.
"""

import uuid
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, Field, SecretStr, StringConstraints

PASSWORD_MIN_LENGTH: Final = 10

NewPassword = Annotated[SecretStr, Field(min_length=PASSWORD_MIN_LENGTH)]

PASSKEY_MIN_LENGTH: Final = 8


def _utf8_encodable(value: SecretStr) -> SecretStr:
    try:
        value.get_secret_value().encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("must be valid text") from None  # static, never echoes input
    return value


class PasskeyIn(BaseModel):
    passkey: Annotated[
        SecretStr, Field(min_length=PASSKEY_MIN_LENGTH), AfterValidator(_utf8_encodable)
    ]


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")  # static message, never echoes input
    return value


class LoginIn(BaseModel):
    email: Annotated[
        str,
        StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=320),
        AfterValidator(_no_nul),
    ]
    password: SecretStr  # no minimum on purpose


class TokenOut(BaseModel):
    access_token: str
    expires_in: int  # seconds


MeRole = Literal["user", "admin"]


class MeOut(BaseModel):
    id: uuid.UUID
    email: str  # plain str: stored value is already lowercased; no email-validator dependency
    role: MeRole
    organization_id: uuid.UUID
    organization_name: str
    passkey_set: bool  # admins only; False for users
    must_change_password: bool


class AdminTokenOut(BaseModel):
    admin_token: str
    expires_in: int  # seconds
