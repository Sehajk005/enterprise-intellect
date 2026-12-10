"""Types shared by the versioned prompt templates."""

from dataclasses import dataclass

from app.models.enums import MessageRole


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    role: MessageRole  # user | assistant
    content: str  # message text as stored; never logged


@dataclass(frozen=True, slots=True)
class RenderedPrompt:
    version: str  # e.g. "rewrite-v1"
    system: str  # passed to LLMProvider.generate(system=...)
    user: str  # passed as user=...
