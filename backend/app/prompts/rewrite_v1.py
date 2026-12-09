"""Versioned query-rewrite prompt (TRD section 7, "Rewrite")."""

from collections.abc import Sequence
from typing import Final

from app.models.enums import MessageRole
from app.prompts.common import HistoryTurn, RenderedPrompt

VERSION: Final = "rewrite-v1"
SYSTEM: Final = (
    "Rewrite the last question as a standalone search query using this conversation; "
    "output only the query."
)
USER_TEMPLATE: Final = "Conversation:\n{history}\n\nLast question: {question}"
_ROLE_LABEL: Final = {MessageRole.USER: "User", MessageRole.ASSISTANT: "Assistant"}


def render(question: str, history: Sequence[HistoryTurn]) -> RenderedPrompt:
    """Insert history and question verbatim (``str.format`` never re-expands them)."""
    if not history:
        raise ValueError("history must not be empty")
    text = "\n".join(f"{_ROLE_LABEL[t.role]}: {t.content}" for t in history)
    return RenderedPrompt(VERSION, SYSTEM, USER_TEMPLATE.format(history=text, question=question))
