"""Authentication service: login, refresh, logout, and turning an access token into a Scope."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import anyio
import anyio.to_thread
from pydantic import SecretStr

from app.core.clock import Clock, utc_now
from app.core.config import Settings
from app.core.errors import (
    EmailTakenError,
    InvalidCredentialsError,
    InviteInvalidError,
    RefreshTokenReusedError,
    SessionEndedError,
    UnauthorizedError,
)
from app.core.scope import Scope
from app.core.security import (
    create_access_token,
    decode_access_token,
    dummy_password_hash,
    generate_refresh_token,
    hash_invite_code,
    hash_password,
    hash_refresh_token,
    is_well_formed_invite_code,
    verify_password,
)
from app.models import User
from app.models.enums import UserRole
from app.repositories.invites import InviteRepository
from app.repositories.refresh_tokens import RefreshTokenRepository
from app.repositories.users import UserRepository
from app.schemas.auth import MeOut, SignupOut

# Max concurrent logins. Each does argon2 verifies at 64 MiB, so this caps memory; a waiting login
# holds no DB connection because it queues here before its first query.
_LOGIN_GATE = anyio.CapacityLimiter(4)


def _scope_of(user: User) -> Scope:
    # Role always comes from the database row, never from a token claim.
    return Scope(organization_id=user.organization_id, user_id=user.id, role=UserRole(user.role))


def _verify_dummy(secret: str) -> bool:
    # Hash lookup and verify in ONE worker call, so unknown emails queue exactly once.
    return verify_password(dummy_password_hash(), secret)


@dataclass(frozen=True, slots=True)
class CurrentUser:
    user: User
    scope: Scope


@dataclass(frozen=True, slots=True)
class LoginResult:
    access_token: str
    expires_in: int  # seconds
    refresh_token: str = field(repr=False)
    refresh_expires_at: datetime  # aware UTC


class AuthService:
    def __init__(
        self, users: UserRepository, refresh_tokens: RefreshTokenRepository, settings: Settings
    ) -> None:
        self._users = users
        self._refresh_tokens = refresh_tokens
        self._settings = settings

    async def login(self, email: str, password: SecretStr) -> LoginResult:
        async with _LOGIN_GATE:  # wait here, before the first query checks out a connection
            candidates = await self._users.list_by_email_any_org(email)
            secret = password.get_secret_value()
            if not candidates:
                # Same argon2 cost as a real check, so timing does not reveal unknown emails.
                await anyio.to_thread.run_sync(_verify_dummy, secret)
                raise InvalidCredentialsError()
            user = None
            for candidate in candidates:
                if await anyio.to_thread.run_sync(verify_password, candidate.password_hash, secret):
                    user = candidate
                    break
        if user is None:
            raise InvalidCredentialsError()
        result, _ = await self._issue_tokens(user, _scope_of(user), datetime.now(UTC))
        return result

    async def _issue_tokens(
        self, user: User, scope: Scope, now: datetime
    ) -> tuple[LoginResult, uuid.UUID]:
        access = create_access_token(
            self._settings,
            user_id=user.id,
            organization_id=user.organization_id,
            role=scope.role,
        )
        raw = generate_refresh_token()
        expires = now + timedelta(days=self._settings.refresh_token_ttl_days)
        row = await self._refresh_tokens.add(
            scope, token_hash=hash_refresh_token(raw), expires_at=expires
        )
        result = LoginResult(
            access_token=access,
            expires_in=self._settings.access_token_ttl_min * 60,
            refresh_token=raw,
            refresh_expires_at=expires,
        )
        return result, row.id

    async def refresh(self, raw_token: str | None) -> LoginResult:
        if not raw_token:
            raise SessionEndedError()
        now = datetime.now(UTC)
        found = await self._refresh_tokens.get_by_hash_with_user(hash_refresh_token(raw_token))
        if found is None:
            raise SessionEndedError()
        token, user = found
        scope = _scope_of(user)
        if token.revoked_at is not None:
            # Reuse of an already-rotated token: revoke the whole chain (committed by get_db).
            await self._refresh_tokens.revoke_chain(scope, token.id, at=now)
            raise RefreshTokenReusedError()
        if token.expires_at <= now:
            raise SessionEndedError()
        result, new_id = await self._issue_tokens(user, scope, now)
        await self._refresh_tokens.mark_rotated(scope, token.id, replaced_by=new_id, at=now)
        return result

    async def logout(self, scope: Scope, raw_token: str | None) -> None:
        """End the session of this cookie. Idempotent: unknown or foreign cookies do nothing."""
        if not raw_token:
            return
        now = datetime.now(UTC)
        token_id = await self._refresh_tokens.get_id_by_hash(scope, hash_refresh_token(raw_token))
        if token_id is None:
            return
        await self._refresh_tokens.revoke_chain(scope, token_id, at=now)

    async def me(self, current: CurrentUser) -> MeOut:
        scope, user = current.scope, current.user
        name = await self._users.get_organization_name(scope)
        if name is None:
            raise UnauthorizedError()  # unreachable while the organization FK holds
        is_admin = scope.role is UserRole.ADMIN
        return MeOut(
            id=user.id,
            email=user.email,
            role="admin" if is_admin else "user",
            organization_id=scope.organization_id,
            organization_name=name,
            passkey_set=is_admin and user.admin_passkey_hash is not None,
            must_change_password=user.must_change_password,
        )

    async def resolve_access_token(self, token: str | None) -> CurrentUser:
        if not token:
            raise UnauthorizedError()
        claims = decode_access_token(self._settings, token)
        lookup = Scope(
            organization_id=claims.organization_id, user_id=claims.user_id, role=claims.role
        )
        # Filtered by the token's org, so an org that does not match the user finds nothing.
        user = await self._users.get(lookup, claims.user_id)
        if user is None:
            raise UnauthorizedError()
        return CurrentUser(user=user, scope=_scope_of(user))


class SignupService:
    def __init__(
        self, users: UserRepository, invites: InviteRepository, *, clock: Clock = utc_now
    ) -> None:
        self._users = users
        self._invites = invites
        self._clock = clock

    async def signup(self, invite_code: str, email: str, password: SecretStr) -> SignupOut:
        if not is_well_formed_invite_code(invite_code):
            raise InviteInvalidError()
        code_hash = hash_invite_code(invite_code)
        async with _LOGIN_GATE:  # shared argon2 memory cap; no DB connection held while waiting
            password_hash = await anyio.to_thread.run_sync(
                hash_password, password.get_secret_value()
            )
        now = self._clock()
        invite = await self._invites.get_by_hash_for_update(code_hash)  # row lock
        if invite is None or invite.used_at is not None or invite.expires_at <= now:
            raise InviteInvalidError()
        scope = Scope(
            organization_id=invite.organization_id,  # org comes from the invite row only
            user_id=uuid.uuid4(),
            role=UserRole.USER,
        )
        user = await self._users.create_user(scope, email=email, password_hash=password_hash)
        if user is None:
            raise EmailTakenError()  # get_db rolls back: the invite stays unused
        if not await self._invites.mark_used(scope, invite.id, at=now):
            raise InviteInvalidError()  # defensive; unreachable under the row lock
        return SignupOut(id=user.id, email=user.email, role="user")
