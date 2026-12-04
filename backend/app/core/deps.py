"""Shared FastAPI dependencies: repositories, the auth service, and the current user."""

from typing import Annotated, Final

from fastapi import BackgroundTasks, Depends, Request
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.core.clock import Clock, utc_now
from app.core.config import Settings, get_settings
from app.core.db import DbSession
from app.core.errors import ForbiddenError
from app.models.enums import UserRole
from app.providers import JobRunner, get_job_runner
from app.repositories.audit_log import AuditLogRepository
from app.repositories.invites import InviteRepository
from app.repositories.refresh_tokens import RefreshTokenRepository
from app.repositories.users import UserRepository
from app.services.admin import AdminService
from app.services.admin_session import AdminSessionService
from app.services.auth import AuthService, CurrentUser, SignupService

# auto_error=False so a missing or non-Bearer header reaches us and gets our 401 shape.
_bearer = HTTPBearer(auto_error=False)


def get_user_repository(session: DbSession) -> UserRepository:
    return UserRepository(session)


def get_refresh_token_repository(session: DbSession) -> RefreshTokenRepository:
    return RefreshTokenRepository(session)


def get_auth_service(
    users: Annotated[UserRepository, Depends(get_user_repository)],
    refresh_tokens: Annotated[RefreshTokenRepository, Depends(get_refresh_token_repository)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthService:
    return AuthService(users, refresh_tokens, settings)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    auth: AuthServiceDep,
) -> CurrentUser:
    return await auth.resolve_access_token(credentials.credentials if credentials else None)


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]


def get_audit_log_repository(session: DbSession) -> AuditLogRepository:
    return AuditLogRepository(session)


def get_clock() -> Clock:
    return utc_now


def get_admin_session_service(
    users: Annotated[UserRepository, Depends(get_user_repository)],
    audit: Annotated[AuditLogRepository, Depends(get_audit_log_repository)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> AdminSessionService:
    return AdminSessionService(users, audit, settings, clock=clock)


AdminSessionServiceDep = Annotated[AdminSessionService, Depends(get_admin_session_service)]


def get_invite_repository(session: DbSession) -> InviteRepository:
    return InviteRepository(session)


def get_admin_service(
    invites: Annotated[InviteRepository, Depends(get_invite_repository)],
    audit: Annotated[AuditLogRepository, Depends(get_audit_log_repository)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> AdminService:
    return AdminService(invites, audit, settings, clock=clock)


AdminServiceDep = Annotated[AdminService, Depends(get_admin_service)]


def get_signup_service(
    users: Annotated[UserRepository, Depends(get_user_repository)],
    invites: Annotated[InviteRepository, Depends(get_invite_repository)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> SignupService:
    return SignupService(users, invites, clock=clock)


SignupServiceDep = Annotated[SignupService, Depends(get_signup_service)]


async def require_admin_role(current: CurrentUserDep) -> CurrentUser:
    """Role comes from the database row (see AuthService), never from the token claim."""
    if current.scope.role is not UserRole.ADMIN:
        raise ForbiddenError()
    return current


AdminUserDep = Annotated[CurrentUser, Depends(require_admin_role)]

ADMIN_TOKEN_HEADER: Final = "X-Admin-Token"
# auto_error=False: a missing or empty header reaches the service and gets our 403 shape.
_admin_token_header = APIKeyHeader(
    name=ADMIN_TOKEN_HEADER, auto_error=False, scheme_name="AdminToken"
)


async def require_admin_session(
    current: CurrentUserDep,
    service: AdminSessionServiceDep,
    admin_token: Annotated[str | None, Depends(_admin_token_header)],
) -> CurrentUser:
    """Admin role (from the DB) + valid X-Admin-Token for the same user and org (TRD 10)."""
    return service.resolve_admin_session(current, admin_token)


AdminSessionDep = Annotated[CurrentUser, Depends(require_admin_session)]


def provide_job_runner(
    request: Request,
    background_tasks: BackgroundTasks,
    settings: Annotated[Settings, Depends(get_settings)],
) -> JobRunner:
    return get_job_runner(
        settings,
        background_tasks=background_tasks,
        sessionmaker=request.app.state.db_sessionmaker,
    )


JobRunnerDep = Annotated[JobRunner, Depends(provide_job_runner)]
