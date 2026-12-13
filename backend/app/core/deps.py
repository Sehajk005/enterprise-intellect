"""Shared FastAPI dependencies: repositories, the auth service, and the current user."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Final

import anyio
from fastapi import BackgroundTasks, Depends, Request
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.core.clock import Clock, utc_now
from app.core.config import Settings, get_settings
from app.core.db import DbSession
from app.core.errors import ForbiddenError
from app.core.jobs import ingest_document
from app.models.enums import UserRole
from app.providers import FileStorage, JobResources, JobRunner, get_job_runner
from app.providers.llm import LLMProvider
from app.providers.vectors import VectorIndex
from app.repositories.audit_log import AuditLogRepository
from app.repositories.chats import ChatRepository
from app.repositories.documents import DocumentRepository
from app.repositories.invites import InviteRepository
from app.repositories.messages import MessageRepository
from app.repositories.refresh_tokens import RefreshTokenRepository
from app.repositories.usage_log import UsageLogRepository
from app.repositories.users import UserRepository
from app.repositories.vectors import VectorRepository
from app.services.admin import AdminService
from app.services.admin_documents import AdminDocumentService
from app.services.admin_session import AdminSessionService
from app.services.auth import AuthService, CurrentUser, SignupService
from app.services.chats import ChatService
from app.services.document_delete import (
    DeletionRepositories,
    DeletionUnitOfWork,
    DocumentDeletionService,
)
from app.services.ingestion import IngestionService
from app.services.message_stream import MessageStreamService, TurnUnit, TurnUnitOfWork
from app.services.rag import RagService
from app.services.summary import SummaryService

TURN_CLEANUP_TIMEOUT_S: Final = 5.0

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


def get_file_storage_dep(request: Request) -> FileStorage:
    return request.app.state.file_storage  # type: ignore[no-any-return]


def provide_job_runner(
    request: Request,
    background_tasks: BackgroundTasks,
    settings: Annotated[Settings, Depends(get_settings)],
    storage: Annotated[FileStorage, Depends(get_file_storage_dep)],
) -> JobRunner:
    # Storage comes through its dependency, so a test override reaches the job as well.
    return get_job_runner(
        settings,
        background_tasks=background_tasks,
        sessionmaker=request.app.state.db_sessionmaker,
        resources=JobResources(
            settings=settings,
            storage=storage,
            vector_index=request.app.state.vector_index,
            embeddings=request.app.state.embedding_provider,
        ),
    )


JobRunnerDep = Annotated[JobRunner, Depends(provide_job_runner)]


def get_document_repository(session: DbSession) -> DocumentRepository:
    return DocumentRepository(session)


def get_admin_document_service(
    documents: Annotated[DocumentRepository, Depends(get_document_repository)],
) -> AdminDocumentService:
    return AdminDocumentService(documents)


AdminDocumentServiceDep = Annotated[AdminDocumentService, Depends(get_admin_document_service)]


def get_chat_repository(session: DbSession) -> ChatRepository:
    return ChatRepository(session)


def get_ingestion_service(
    documents: Annotated[DocumentRepository, Depends(get_document_repository)],
    storage: Annotated[FileStorage, Depends(get_file_storage_dep)],
    jobs: JobRunnerDep,
    settings: Annotated[Settings, Depends(get_settings)],
    audit: Annotated[AuditLogRepository, Depends(get_audit_log_repository)],
    chats: Annotated[ChatRepository, Depends(get_chat_repository)],
) -> IngestionService:
    return IngestionService(
        documents, storage, jobs, settings, ingest_job=ingest_document, audit=audit, chats=chats
    )


IngestionServiceDep = Annotated[IngestionService, Depends(get_ingestion_service)]


def get_vector_index_dep(request: Request) -> VectorIndex:
    return request.app.state.vector_index  # type: ignore[no-any-return]


def provide_deletion_units(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    index: Annotated[VectorIndex, Depends(get_vector_index_dep)],
) -> DeletionUnitOfWork:
    """One short transaction per delete step, on sessions of its own (spec 2.4.6).

    Not ``DbSession``: ``get_db`` rolls the whole request back on an error, which would undo the
    committed ``deleting`` status that makes a failed delete resumable.
    """
    sessionmaker = request.app.state.db_sessionmaker

    @asynccontextmanager
    async def units() -> AsyncIterator[DeletionRepositories]:
        async with sessionmaker() as session:
            try:
                yield DeletionRepositories(
                    DocumentRepository(session),
                    VectorRepository(session, index, dimension=settings.embedding_dim),
                    AuditLogRepository(session),
                )
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    return units


def get_document_deletion_service(
    units: Annotated[DeletionUnitOfWork, Depends(provide_deletion_units)],
    storage: Annotated[FileStorage, Depends(get_file_storage_dep)],
) -> DocumentDeletionService:
    return DocumentDeletionService(units, storage)


DocumentDeletionServiceDep = Annotated[
    DocumentDeletionService, Depends(get_document_deletion_service)
]


def get_message_repository(session: DbSession) -> MessageRepository:
    return MessageRepository(session)


def get_chat_service(
    chats: Annotated[ChatRepository, Depends(get_chat_repository)],
    messages: Annotated[MessageRepository, Depends(get_message_repository)],
) -> ChatService:
    return ChatService(chats, messages)


ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]


def provide_turn_units(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> TurnUnitOfWork:
    """One fresh session per streamed turn (spec 3.3.1).

    Not ``DbSession``: that one commits and closes when the route function returns, before the
    body streams. Only an explicit ``commit`` persists; leaving the unit without it rolls back.
    """
    sessionmaker = request.app.state.db_sessionmaker
    llm = request.app.state.llm_provider
    embeddings = request.app.state.embedding_provider
    index = request.app.state.vector_index

    @asynccontextmanager
    async def unit() -> AsyncIterator[TurnUnit]:
        session = sessionmaker()
        try:
            yield TurnUnit(
                rag=RagService.from_settings(
                    settings,
                    llm=llm,
                    embeddings=embeddings,
                    chats=ChatRepository(session),
                    messages=MessageRepository(session),
                    users=UserRepository(session),
                    documents=DocumentRepository(session),
                    vectors=VectorRepository(session, index, dimension=settings.embedding_dim),
                    usage_log=UsageLogRepository(session),
                ),
                commit=session.commit,
            )
        finally:
            # Shielded and time-bounded: a cancelled stream must still return its connection.
            with anyio.move_on_after(TURN_CLEANUP_TIMEOUT_S, shield=True):
                try:
                    if session.in_transaction():
                        await session.rollback()  # uncommitted work never persists
                finally:
                    await session.close()

    return unit


def get_message_stream_service(
    units: Annotated[TurnUnitOfWork, Depends(provide_turn_units)],
) -> MessageStreamService:
    return MessageStreamService(units)


MessageStreamServiceDep = Annotated[MessageStreamService, Depends(get_message_stream_service)]


def get_usage_log_repository(session: DbSession) -> UsageLogRepository:
    return UsageLogRepository(session)


def get_llm_provider_dep(request: Request) -> LLMProvider:
    return request.app.state.llm_provider  # type: ignore[no-any-return]


def get_summary_service(
    documents: Annotated[DocumentRepository, Depends(get_document_repository)],
    usage_log: Annotated[UsageLogRepository, Depends(get_usage_log_repository)],
    storage: Annotated[FileStorage, Depends(get_file_storage_dep)],
    llm: Annotated[LLMProvider, Depends(get_llm_provider_dep)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> SummaryService:
    return SummaryService.from_settings(
        settings, documents=documents, usage_log=usage_log, storage=storage, llm=llm
    )


SummaryServiceDep = Annotated[SummaryService, Depends(get_summary_service)]
