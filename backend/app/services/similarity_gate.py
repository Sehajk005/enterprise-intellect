"""Similarity gate (FR-3.2-04): decides in code, from scores only, whether the model is called.

``check`` never calls the model. ``open_stream`` is the answer call for both sections and refuses a
closed decision before the provider is touched. Errors propagate: an outage must never look like
"not found". Never logs the query, chunk text, filenames, sections or the prompt.
"""

import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Final, Literal, Self

from app.core.config import Settings
from app.core.scope import Scope
from app.core.usage import UsageRecorder
from app.models.enums import DocScope, MessageStatus, UsageKind
from app.prompts.common import RenderedPrompt
from app.providers.llm import LLMProvider
from app.repositories.documents import DocumentRepository
from app.repositories.vectors import VectorMatch

KB_NOT_FOUND_REPLY: Final = "I couldn't find this in the company documents."
UPLOAD_NOT_FOUND_REPLY: Final = "I couldn't find this in the uploaded document."
KB_EMPTY_REPLY: Final = "The company knowledge base is empty. Ask your admin to add documents."

logger = logging.getLogger("app.services.similarity_gate")

type GateOutcome = Literal["open", "below_threshold", "no_matches", "kb_empty"]


class GateClosedError(RuntimeError):
    """Programming error: an answer stream was requested for a closed decision. Not an AppError
    (it must never happen in a correct pipeline; the unknown-exception handler makes it a 500)."""


@dataclass(frozen=True, slots=True)
class GateDecision:
    outcome: GateOutcome
    top_score: float | None  # best match score, unrounded; None when there were no matches
    matches: tuple[VectorMatch, ...]  # chunks allowed to reach the model; () whenever closed
    # The section's fixed reply: used for the gate reply, the prompt and the citation check.
    not_found_text: str = KB_NOT_FOUND_REPLY

    @property
    def is_open(self) -> bool:
        return self.outcome == "open"

    @property
    def reply(self) -> str | None:
        if self.is_open:
            return None
        return KB_EMPTY_REPLY if self.outcome == "kb_empty" else self.not_found_text

    @property
    def status(self) -> MessageStatus | None:
        """None when open: the final status of an answered turn is decided after the stream."""
        return None if self.is_open else MessageStatus.NOT_FOUND


class SimilarityGate:
    def __init__(
        self, llm: LLMProvider, documents: DocumentRepository, *, threshold: float
    ) -> None:
        if not 0.0 <= threshold <= 1.0:  # also rejects NaN
            raise ValueError("threshold must be between 0 and 1")
        self._llm = llm
        self._documents = documents
        self._threshold = threshold

    @classmethod
    def from_settings(
        cls, settings: Settings, llm: LLMProvider, documents: DocumentRepository
    ) -> Self:
        return cls(llm, documents, threshold=settings.similarity_threshold)

    async def check(
        self, scope: Scope, matches: Sequence[VectorMatch], *, doc_id: uuid.UUID | None = None
    ) -> GateDecision:
        decision = await self._decide(scope, matches, doc_id=doc_id)
        logger.info(
            "similarity gate",
            extra={
                "outcome": decision.outcome,
                "top_score": decision.top_score,
                "threshold": self._threshold,
                "candidates": len(matches),
            },
        )
        return decision

    async def _decide(
        self, scope: Scope, matches: Sequence[VectorMatch], *, doc_id: uuid.UUID | None
    ) -> GateDecision:
        text = KB_NOT_FOUND_REPLY if doc_id is None else UPLOAD_NOT_FOUND_REPLY
        if not matches:
            if doc_id is not None:  # a document chat never asks about the company KB
                return GateDecision("no_matches", None, (), text)
            # Only here: a kept match already proves the KB has a ready document.
            ready = await self._documents.has_ready(scope, doc_scope=DocScope.KB)
            return GateDecision("no_matches" if ready else "kb_empty", None, (), text)
        top = max(m.score for m in matches)
        if top >= self._threshold:
            return GateDecision("open", top, tuple(matches), text)
        return GateDecision("below_threshold", top, (), text)

    def open_stream(
        self, decision: GateDecision, prompt: RenderedPrompt, *, usage: UsageRecorder
    ) -> AsyncIterator[str]:
        """A plain ``def``, so a closed decision is refused at call time, not on first iteration.
        No temperature: the provider applies the configured answer temperature."""
        if not decision.is_open:
            raise GateClosedError("the similarity gate is closed; the model must not be called")
        return self._llm.stream(
            system=prompt.system, user=prompt.user, kind=UsageKind.ANSWER, usage=usage
        )
