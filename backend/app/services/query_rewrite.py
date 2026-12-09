"""Follow-up query rewriting (FR-3.2-02). Never logs the question, history or reply."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal, Self

from app.core.config import Settings
from app.core.usage import UsageRecorder
from app.models.enums import UsageKind
from app.prompts import rewrite_v1
from app.prompts.common import HistoryTurn
from app.providers.llm import LLMProvider

REWRITE_TEMPERATURE: Final = 0.0
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RewriteResult:
    query: str  # what retrieval searches with
    rewritten_query: str | None  # for messages.rewritten_query; None when not rewritten
    outcome: Literal["skipped", "rewritten", "fallback"]


class QueryRewriter:
    def __init__(self, llm: LLMProvider, *, history_messages: int) -> None:
        self._llm = llm
        self._history_messages = history_messages

    @classmethod
    def from_settings(cls, settings: Settings, llm: LLMProvider) -> Self:
        return cls(llm, history_messages=settings.history_messages)

    async def rewrite(
        self, question: str, history: Sequence[HistoryTurn], *, usage: UsageRecorder
    ) -> RewriteResult:
        """``history`` is the earlier messages, oldest first, without the current question."""
        window = list(history[-self._history_messages :]) if self._history_messages > 0 else []
        if not window:
            return RewriteResult(question, None, "skipped")
        prompt = rewrite_v1.render(question, window)
        try:
            text = await self._llm.generate(
                system=prompt.system,
                user=prompt.user,
                kind=UsageKind.REWRITE,
                usage=usage,
                temperature=REWRITE_TEMPERATURE,
            )
        except Exception as exc:  # noqa: BLE001  # any rewrite failure degrades to the raw question
            self._warn("error", prompt.version, len(window), type(exc).__name__)
            return RewriteResult(question, None, "fallback")
        query = text.strip()
        if not query:
            self._warn("empty", prompt.version, len(window))
            return RewriteResult(question, None, "fallback")
        logger.info(
            "query rewritten",
            extra={"prompt_version": prompt.version, "history_turns": len(window)},
        )
        return RewriteResult(query, query, "rewritten")

    @staticmethod
    def _warn(reason: str, version: str, turns: int, error_type: str | None = None) -> None:
        extra: dict[str, object] = {
            "reason": reason,
            "prompt_version": version,
            "history_turns": turns,
        }
        if error_type is not None:
            extra["error_type"] = error_type
        logger.warning("query rewrite failed, using the raw question", extra=extra)
