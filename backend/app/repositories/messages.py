"""Message repository (owner-scoped reads and the single write path, ``insert``).

Messages belong to a chat, and chats to one user, so every query here also filters on the chat's
owner. The inherited ``get`` / ``list_all`` / ``delete`` are overridden to do the same, and
``add`` is disabled: ``insert`` checks ownership, validates citations and bumps the chat.
"""

import math
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final, cast

from pydantic import ValidationError
from sqlalchemy import ColumnElement, CursorResult, Select, and_, delete, func, select, update

from app.core.scope import Scope
from app.models.chat import Chat
from app.models.enums import MessageRole, MessageStatus
from app.models.message import Message
from app.repositories.base import BaseRepository
from app.schemas.common import Citation

REQUEST_ID_MAX_LENGTH: Final = 64  # messages.request_id is VARCHAR(64)


class InvalidCitationsError(ValueError):
    """A citation failed the Citation schema. A programming error, so it surfaces as a 500."""


def _check_jsonb_safe(index: int, citation: Citation, problems: list[str]) -> None:
    """Flags values Postgres jsonb rejects (NaN/Infinity, NUL), so they fail before any write."""
    if not math.isfinite(citation.score):
        problems.append(f"{index}.score: not_finite")
    for name in ("filename", "section"):
        value = getattr(citation, name)
        if isinstance(value, str) and "\0" in value:
            problems.append(f"{index}.{name}: nul_character")


def validate_citations(
    citations: Sequence[Citation | Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Re-validates every citation and returns JSON-ready dicts with only the schema keys.

    The error text names fields and error types, never input values (they hold document text).
    """
    validated: list[Citation] = []
    problems: list[str] = []
    for index, item in enumerate(citations):
        if isinstance(item, Citation):
            data: dict[str, Any] = item.model_dump()
        elif isinstance(item, Mapping):
            data = dict(item)
        else:
            problems.append(f"{index}: not_a_mapping")
            continue
        try:
            citation = Citation.model_validate(data)
        except ValidationError as exc:
            problems.extend(
                f"{index}.{'.'.join(str(p) for p in err['loc'])}: {err['type']}"
                for err in exc.errors(include_input=False, include_url=False)
            )
            continue
        _check_jsonb_safe(index, citation, problems)
        validated.append(citation)
    if problems:
        raise InvalidCitationsError(f"invalid citations: {', '.join(problems)}") from None
    return [c.model_dump(mode="json") for c in validated]


class MessageRepository(BaseRepository[Message]):
    model = Message

    def _owned_chat(self, scope: Scope) -> ColumnElement[bool]:
        self._require_scope(scope)
        return and_(Chat.organization_id == scope.organization_id, Chat.user_id == scope.user_id)

    def _select(self, scope: Scope) -> Select[Message]:
        return cast(
            "Select[Message]",
            select(Message)
            .join(Chat, Chat.id == Message.chat_id)
            .where(self._org_filter(scope), self._owned_chat(scope)),
        )

    async def delete(self, scope: Scope, row_id: uuid.UUID) -> bool:
        self._require_scope(scope)
        owned_chats = select(Chat.id).where(self._owned_chat(scope))
        statement = delete(Message).where(
            self._org_filter(scope), Message.id == row_id, Message.chat_id.in_(owned_chats)
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        await self._session.flush()
        return result.rowcount > 0

    async def list_for_chat(self, scope: Scope, chat_id: uuid.UUID) -> list[Message]:
        """One chat's messages, oldest first; ``[]`` when the caller does not own the chat."""
        statement = (
            self._select(scope)
            .where(Message.chat_id == chat_id)
            .order_by(Message.created_at, Message.id)
        )
        return list((await self._session.scalars(statement)).all())

    async def add(self, scope: Scope, obj: Message) -> Message:
        raise NotImplementedError(
            "use MessageRepository.insert: it checks chat ownership, validates citations "
            "and bumps updated_at"
        )

    async def insert(
        self,
        scope: Scope,
        chat_id: uuid.UUID,
        *,
        role: MessageRole,
        content: str,
        status: MessageStatus = MessageStatus.COMPLETE,
        citations: Sequence[Citation | Mapping[str, Any]] = (),
        rewritten_query: str | None = None,
        top_score: float | None = None,
        request_id: str | None = None,
        message_id: uuid.UUID | None = None,
    ) -> Message | None:
        """Writes one message and bumps the chat; ``None`` when the caller does not own the chat.
        ``message_id`` is for an id announced before the row is written."""
        self._require_scope(scope)
        payload = validate_citations(citations)
        # clock_timestamp() advances per statement (now() would tie inside one transaction), and
        # the UPDATE row-locks the chat so a concurrent delete waits and then cascades.
        bump = (
            update(Chat)
            .where(self._owned_chat(scope), Chat.id == chat_id)
            .values(updated_at=func.clock_timestamp())
            .returning(Chat.updated_at)
            .execution_options(synchronize_session=False)
        )
        stamp: datetime | None = (await self._session.execute(bump)).scalar_one_or_none()
        if stamp is None:
            return None
        message = Message(
            chat_id=chat_id,
            organization_id=scope.organization_id,
            role=role.value,
            content=content,
            status=status.value,
            citations=payload,
            rewritten_query=rewritten_query,
            top_score=top_score,
            request_id=request_id[:REQUEST_ID_MAX_LENGTH] if request_id else None,
            created_at=stamp,
        )
        if message_id is not None:
            message.id = message_id
        return await super().add(scope, message)
