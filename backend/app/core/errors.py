"""Typed application errors and the exception handlers that give every error one shape (TRD 9, 12)."""

import logging
import uuid
from typing import Any, ClassVar

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_request_id
from app.core.middleware import REQUEST_ID_HEADER
from app.schemas.common import ErrorBody

GENERIC_500_MESSAGE = "Something went wrong on our side. Please try again."
_NOT_FOUND_MESSAGE = "This item doesn't exist or you don't have access."
UNSUPPORTED_FILE_MESSAGE = "Only PDF, DOCX and TXT files up to 10 MB are supported."
NO_TEXT_LAYER_MESSAGE = "This PDF has no readable text. Scanned PDFs aren't supported yet."
UNREADABLE_DOCUMENT_MESSAGE = "This document failed to process. The file couldn't be read."
EMPTY_DOCUMENT_MESSAGE = "This document failed to process. It has no readable text."

logger = logging.getLogger("app.errors")


class AppError(Exception):
    status_code: ClassVar[int] = 500
    default_code: ClassVar[str] = "internal_error"
    default_message: ClassVar[str] = GENERIC_500_MESSAGE
    # True makes get_db commit (not roll back) before re-raising, for errors whose writes must persist.
    commit_on_error: ClassVar[bool] = False

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code: str = code if code is not None else self.default_code
        self.message: str = message if message is not None else self.default_message
        self.details: dict[str, Any] = dict(details) if details else {}
        super().__init__(self.message)


class BadRequestError(AppError):
    status_code = 400
    default_code = "bad_request"
    default_message = "The request could not be processed."


class UnauthorizedError(AppError):
    status_code = 401
    default_code = "unauthorized"
    default_message = "Please log in to continue."


class InvalidCredentialsError(UnauthorizedError):
    default_code = "invalid_credentials"
    default_message = "Email or password is incorrect"


class PasskeyRejectedError(InvalidCredentialsError):
    commit_on_error = True  # the failure count and audit row must persist with the 401


class AdminLockedError(AppError):
    status_code = 423
    default_code = "admin_locked"
    default_message = "Admin Mode is locked for 15 minutes."
    commit_on_error = True  # the lock and the audit row must persist with the 423


class InviteInvalidError(BadRequestError):
    default_code = "invite_invalid"
    default_message = "This invite code is invalid or has expired"


class RateLimitedError(AppError):
    status_code = 429
    default_code = "rate_limited"
    default_message = "Too many attempts, try again shortly."


class SessionEndedError(UnauthorizedError):
    default_message = "Your session has ended. Please log in again."


class RefreshTokenReusedError(SessionEndedError):
    commit_on_error = True  # the chain revocation must persist even though we return 401


class ForbiddenError(AppError):
    status_code = 403
    default_code = "forbidden"
    default_message = "You don't have permission to do that."


class AdminSessionRequiredError(ForbiddenError):
    default_code = "admin_session_required"
    default_message = "Unlock Admin Mode to continue."


class NotFoundError(AppError):
    status_code = 404
    default_code = "not_found"
    default_message = _NOT_FOUND_MESSAGE


CHAT_NOT_FOUND_MESSAGE = "This chat doesn't exist or you don't have access."


class ChatNotFoundError(NotFoundError):
    """Missing and not-yours look identical (ISO-03)."""

    default_message = CHAT_NOT_FOUND_MESSAGE


class ConflictError(AppError):
    status_code = 409
    default_code = "conflict"
    default_message = "This conflicts with an existing item."


DOCUMENT_DELETED_MESSAGE = "This document was deleted, so this chat is read-only."


class DocumentDeletedError(ConflictError):
    default_code = "document_deleted"
    default_message = DOCUMENT_DELETED_MESSAGE


DOCUMENT_NOT_READY_MESSAGE = "Your document is still being prepared. Try again when it's ready."


class DocumentNotReadyError(ConflictError):
    default_code = "document_not_ready"
    default_message = DOCUMENT_NOT_READY_MESSAGE


class DuplicateNameError(ConflictError):
    default_code = "duplicate_name"
    default_message = "A file with this name already exists."


class DuplicateIdenticalError(ConflictError):
    default_code = "duplicate_identical"
    default_message = "This exact file is already uploaded."


class EmailTakenError(ConflictError):
    default_code = "email_taken"
    default_message = "An account with this email already exists"


class UnprocessableError(AppError):
    status_code = 422
    default_code = "unprocessable"
    default_message = "The request could not be processed."


class UnsupportedFileError(AppError):
    status_code = 415
    default_code = "unsupported_file"
    default_message = UNSUPPORTED_FILE_MESSAGE


class FileTooLargeError(UnsupportedFileError):
    status_code = 413  # D4: size is 413, type is 415, same code


class NoTextLayerError(UnprocessableError):
    default_code = "no_text_layer"
    default_message = NO_TEXT_LAYER_MESSAGE


class UnreadableDocumentError(UnprocessableError):
    default_message = UNREADABLE_DOCUMENT_MESSAGE


DOCUMENT_TOO_LONG_MESSAGE = (
    "This document is too long to summarize in this version. You can still ask questions about it."
)


class DocumentTooLongError(UnprocessableError):
    default_code = "document_too_long"
    default_message = DOCUMENT_TOO_LONG_MESSAGE


SUMMARY_GENERATION_FAILED_MESSAGE = "Couldn't generate a summary, please try again."
KEY_POINTS_GENERATION_FAILED_MESSAGE = "Couldn't generate key points, please try again."


class GenerationFailedError(AppError):
    status_code = 502
    default_code = "generation_failed"
    default_message = SUMMARY_GENERATION_FAILED_MESSAGE
    commit_on_error = True  # the usage_log row of the failed call persists; nothing is cached


class UpstreamUnavailableError(AppError):
    status_code = 503
    default_code = "upstream_unavailable"
    default_message = "The assistant is temporarily unavailable, please try again."


def resolve_request_id(request: Request) -> str:
    """State first (the 500 handler runs outside the middleware), then context var, then new."""
    return getattr(request.state, "request_id", None) or get_request_id() or uuid.uuid4().hex


def _error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    rid = resolve_request_id(request)
    merged = {**(headers or {}), REQUEST_ID_HEADER: rid}
    if status_code in (204, 304):
        return Response(status_code=status_code, headers=merged)
    body = {
        "error": ErrorBody(
            code=code, message=message, request_id=rid, details=details or {}
        ).model_dump(mode="json")
    }
    return JSONResponse(body, status_code=status_code, headers=merged)


def _log(code: str, status_code: int) -> None:
    level = logging.WARNING if status_code >= 500 else logging.INFO
    logger.log(level, "request error", extra={"code": code, "status": status_code})


async def handle_app_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, AppError)
    _log(exc.code, exc.status_code)
    return _error_response(
        request,
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )


async def handle_http_exception(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    status = exc.status_code
    if status == 404:
        code, message = "not_found", _NOT_FOUND_MESSAGE
    elif status == 405:
        code, message = "method_not_allowed", "This method is not allowed here."
    else:
        code = "http_error"
        message = (
            exc.detail
            if isinstance(exc.detail, str) and exc.detail
            else "The request could not be completed."
        )
    _log(code, status)
    return _error_response(
        request,
        status_code=status,
        code=code,
        message=message,
        headers=dict(exc.headers) if exc.headers else None,
    )


async def handle_validation_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)
    fields = [
        {"field": ".".join(str(p) for p in err["loc"]), "message": err["msg"]}
        for err in exc.errors()
    ]
    _log("validation_error", 422)
    return _error_response(
        request,
        status_code=422,
        code="validation_error",
        message="Some fields are missing or invalid.",
        details={"fields": fields},
    )


async def handle_unexpected_error(request: Request, exc: Exception) -> Response:
    # No logging here: RequestIdMiddleware already logged the traceback with the request ID.
    return _error_response(
        request,
        status_code=500,
        code="internal_error",
        message=GENERIC_500_MESSAGE,
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, handle_app_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(Exception, handle_unexpected_error)
