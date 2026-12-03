"""Enum value sets (Backend Schema section 2). Stored as VARCHAR with a CHECK constraint."""

from enum import StrEnum


class UserRole(StrEnum):
    USER = "user"
    ADMIN = "admin"


class ChatMode(StrEnum):
    KB = "kb"
    UPLOAD = "upload"


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class MessageStatus(StrEnum):
    COMPLETE = "complete"
    NOT_FOUND = "not_found"
    ERROR = "error"


class DocScope(StrEnum):
    KB = "kb"
    PERSONAL = "personal"


class DocStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    SUPERSEDED = "superseded"
    DELETING = "deleting"


class AuditAction(StrEnum):
    DOC_UPLOAD = "doc.upload"
    DOC_REPLACE = "doc.replace"
    DOC_DELETE = "doc.delete"
    DOC_RETRY = "doc.retry"
    INVITE_CREATE = "invite.create"
    USER_PASSWORD_RESET = "user.password_reset"  # pragma: allowlist secret
    ADMIN_UNLOCK = "admin.unlock"
    ADMIN_UNLOCK_FAILED = "admin.unlock_failed"


class UsageKind(StrEnum):
    EMBED_DOC = "embed_doc"
    EMBED_QUERY = "embed_query"
    REWRITE = "rewrite"
    ANSWER = "answer"
    SUMMARY = "summary"
    KEY_POINTS = "key_points"


def sql_in(column: str, enum_cls: type[StrEnum]) -> str:
    """CHECK text for an enum column, e.g. ``role IN ('user', 'admin')``."""
    values = ", ".join(f"'{member.value}'" for member in enum_cls)
    return f"{column} IN ({values})"
