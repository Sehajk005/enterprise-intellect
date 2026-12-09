"""History window (FR-3.2-07, TRD section 7): the chat's last HISTORY_MESSAGES messages, trimmed
to a token budget, for both the rewrite and the answer prompt. Long messages are truncated and
marked, never dropped. Logs counts only, never message text."""

import logging
import uuid
from collections.abc import Sequence
from typing import Final, Self

from app.core.config import Settings
from app.core.scope import Scope
from app.ingestion.tokens import CHARS_PER_TOKEN, count_tokens
from app.models.enums import MessageRole
from app.prompts.common import HistoryTurn
from app.repositories.messages import MessageRepository

TRUNCATION_MARKER: Final = " [truncated]"
logger = logging.getLogger("app.services.history")


def _check_limits(max_messages: int, max_tokens: int) -> None:
    if max_messages < 0:
        raise ValueError("max_messages must not be negative")
    if max_tokens < 1:
        raise ValueError("max_tokens must be positive")


def _shared_cap(sizes: Sequence[int], max_tokens: int) -> int:
    """Water-filling: the token cap for long turns when ``sizes`` add up to more than the
    budget. Short turns stay whole and hand their unused share to the longer ones."""
    remaining = max_tokens
    ordered = sorted(sizes)
    for index, size in enumerate(ordered):
        left = len(ordered) - index
        if size * left > remaining:
            return remaining // left
        remaining -= size
    return max(ordered, default=0)  # everything fits: no turn is over the cap


def trim_history(
    turns: Sequence[HistoryTurn], *, max_messages: int, max_tokens: int
) -> list[HistoryTurn]:
    """The last ``max_messages`` turns, oldest first. When they exceed ``max_tokens``, long turns
    keep their head up to a shared cap and end with the marker; none is removed."""
    _check_limits(max_messages, max_tokens)
    window = list(turns[-max_messages:]) if max_messages > 0 else []  # turns[-0:] is everything
    sizes = [count_tokens(t.content) for t in window]
    if sum(sizes) <= max_tokens:
        return window
    cap = _shared_cap(sizes, max_tokens)
    return [
        turn
        if size <= cap
        else HistoryTurn(turn.role, turn.content[: cap * CHARS_PER_TOKEN] + TRUNCATION_MARKER)
        for turn, size in zip(window, sizes, strict=True)
    ]


class HistoryWindow:
    def __init__(self, messages: MessageRepository, *, max_messages: int, max_tokens: int) -> None:
        _check_limits(max_messages, max_tokens)
        self._messages = messages
        self._max_messages = max_messages
        self._max_tokens = max_tokens

    @classmethod
    def from_settings(cls, settings: Settings, messages: MessageRepository) -> Self:
        return cls(
            messages,
            max_messages=settings.history_messages,
            max_tokens=settings.history_max_tokens,
        )

    async def load(
        self, scope: Scope, chat_id: uuid.UUID, *, exclude_message_id: uuid.UUID | None = None
    ) -> list[HistoryTurn]:
        """The window of the caller's own chat; ``[]`` when the caller does not own it.
        ``exclude_message_id`` is the already stored current question."""
        rows = await self._messages.list_for_chat(scope, chat_id)
        turns = [
            HistoryTurn(MessageRole(m.role), m.content) for m in rows if m.id != exclude_message_id
        ]
        kept = trim_history(turns, max_messages=self._max_messages, max_tokens=self._max_tokens)
        originals = turns[len(turns) - len(kept) :]
        logger.info(
            "history window",
            extra={
                "loaded": len(turns),
                "kept": len(kept),
                "truncated": sum(
                    a.content != b.content for a, b in zip(originals, kept, strict=True)
                ),
                "tokens": sum(count_tokens(t.content) for t in kept),
            },
        )
        return kept
