"""Summary generation (spec 4.3.1, TRD section 8): one model call over the whole document.

Never logs the document text or the summary.
"""

import logging
import uuid
from typing import Final, Self

from pydantic import BaseModel, Field, ValidationError

from app.core.config import Settings
from app.core.errors import (
    KEY_POINTS_GENERATION_FAILED_MESSAGE,
    DocumentNotReadyError,
    DocumentTooLongError,
    GenerationFailedError,
    NotFoundError,
)
from app.core.scope import Scope
from app.ingestion.text_store import load_extracted_text
from app.models.document import Document
from app.models.enums import DocStatus, UsageKind
from app.prompts import keypoints_v1, summary_v1
from app.prompts.common import RenderedPrompt
from app.providers.llm import LLMProvider
from app.providers.storage import FileStorage
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.schemas.documents import KeyPoint, KeyPointsOut, SummaryOut

logger = logging.getLogger(__name__)

SUMMARY_TEMPERATURE: Final = 0.2  # explicit, so LLM_TEMPERATURE for answers cannot change it
KEY_POINTS_TEMPERATURE: Final = 0.2
KEY_POINTS_ATTEMPTS: Final = 2  # the first call plus one retry (FR-4.3-03)


class _StoredKeyPoints(BaseModel):
    """Backend Schema section 5 shape of documents.key_points."""

    prompt_version: str
    points: list[KeyPoint] = Field(min_length=1)


def _cached_summary(doc: Document) -> str | None:
    """The stored summary when made with the current summary prompt and not blank."""
    if doc.summary_prompt_version != summary_v1.VERSION:
        return None
    if doc.summary is None or not doc.summary.strip():
        return None
    return doc.summary


def _cached_key_points(doc: Document) -> list[KeyPoint] | None:
    """The stored points when made with the current prompt and still well formed, else None."""
    if doc.key_points_prompt_version != keypoints_v1.VERSION or doc.key_points is None:
        return None
    stored: _StoredKeyPoints | None = None
    try:
        stored = _StoredKeyPoints.model_validate(doc.key_points)
    except ValidationError:
        pass  # never chain or log it: the error echoes the stored content
    if stored is None or stored.prompt_version != keypoints_v1.VERSION:
        return None
    return stored.points


def _page_or_none(page: int | None, page_count: int | None) -> int | None:
    if page is not None and page_count is not None and 1 <= page <= page_count:
        return page
    return None


def cached_results(
    doc: Document, *, max_tokens: int
) -> tuple[SummaryOut | None, KeyPointsOut | None]:
    """What POST summary / key-points would return from cache without regenerate. Read only,
    no model call. Nothing unless the document is ready and within the token limit, so the GET
    never shows a result the POST would refuse. Logs nothing."""
    if (
        doc.status != DocStatus.READY.value
        or doc.token_count is None
        or doc.token_count > max_tokens
    ):
        return None, None
    summary = _cached_summary(doc)
    points = _cached_key_points(doc)
    return (
        None
        if summary is None
        else SummaryOut(summary=summary, cached=True, prompt_version=summary_v1.VERSION),
        None
        if points is None
        else KeyPointsOut(points=points, cached=True, prompt_version=keypoints_v1.VERSION),
    )


class SummaryService:
    def __init__(
        self,
        *,
        documents: DocumentRepository,
        usage_log: UsageLogRepository,
        storage: FileStorage,
        llm: LLMProvider,
        max_tokens: int,
    ) -> None:
        self._documents = documents
        self._usage_log = usage_log
        self._storage = storage
        self._llm = llm
        self._max_tokens = max_tokens

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        documents: DocumentRepository,
        usage_log: UsageLogRepository,
        storage: FileStorage,
        llm: LLMProvider,
    ) -> Self:
        return cls(
            documents=documents,
            usage_log=usage_log,
            storage=storage,
            llm=llm,
            max_tokens=settings.summary_max_tokens,
        )

    async def _load_ready(
        self, scope: Scope, doc_id: uuid.UUID, *, operation: str
    ) -> tuple[Document, str]:
        doc = await self._documents.get_personal(scope, doc_id)
        if doc is None or doc.status == DocStatus.DELETING.value:
            raise NotFoundError()
        if doc.status != DocStatus.READY.value:
            raise DocumentNotReadyError()
        # Both are written together before the row becomes ready; never skip the length check.
        if doc.token_count is None or doc.text_path is None:
            raise RuntimeError("ready document without extracted text")
        if doc.token_count > self._max_tokens:
            logger.info(
                f"{operation} refused",
                extra={"outcome": "too_long", "token_count": doc.token_count},
            )
            raise DocumentTooLongError()
        return doc, doc.text_path

    async def summarize(
        self, scope: Scope, doc_id: uuid.UUID, *, regenerate: bool = False
    ) -> SummaryOut:
        doc, text_path = await self._load_ready(scope, doc_id, operation="summary")
        if not regenerate and (cached := _cached_summary(doc)) is not None:
            logger.info(
                "summary cached",
                extra={"outcome": "cached", "prompt_version": summary_v1.VERSION},
            )
            return SummaryOut(summary=cached, cached=True, prompt_version=summary_v1.VERSION)
        parsed = await load_extracted_text(self._storage, text_path)
        prompt = summary_v1.render(parsed.blocks)
        reply = await self._llm.generate(
            system=prompt.system,
            user=prompt.user,
            kind=UsageKind.SUMMARY,
            usage=self._usage_log.recorder(scope),
            temperature=SUMMARY_TEMPERATURE,
        )
        summary = reply.strip()
        if not summary:
            logger.warning(
                "summary generation failed",
                extra={
                    "outcome": "empty",
                    "token_count": doc.token_count,
                    "prompt_version": prompt.version,
                },
            )
            raise GenerationFailedError()
        saved = await self._documents.save_summary(
            scope, doc.id, summary=summary, prompt_version=prompt.version
        )
        logger.info(
            "summary generated",
            extra={
                "outcome": "generated",
                "token_count": doc.token_count,
                "prompt_version": prompt.version,
                "saved": saved,
                "regenerate": regenerate,
            },
        )
        return SummaryOut(summary=summary, cached=False, prompt_version=prompt.version)

    async def key_points(
        self, scope: Scope, doc_id: uuid.UUID, *, regenerate: bool = False
    ) -> KeyPointsOut:
        doc, text_path = await self._load_ready(scope, doc_id, operation="key points")
        if not regenerate:
            if (cached := _cached_key_points(doc)) is not None:
                logger.info(
                    "key points cached",
                    extra={
                        "outcome": "cached",
                        "point_count": len(cached),
                        "prompt_version": keypoints_v1.VERSION,
                    },
                )
                return KeyPointsOut(points=cached, cached=True, prompt_version=keypoints_v1.VERSION)
            if doc.key_points_prompt_version == keypoints_v1.VERSION:
                logger.warning(
                    "key points cache unreadable",
                    extra={"outcome": "cache_invalid", "prompt_version": keypoints_v1.VERSION},
                )
        parsed = await load_extracted_text(self._storage, text_path)
        prompt = keypoints_v1.render(parsed.blocks)
        reply, attempts = await self._request_key_points(scope, prompt, doc.token_count)
        points = [
            KeyPoint(point=p.point, page=_page_or_none(p.page, doc.page_count), section=p.section)
            for p in reply.points
        ]
        pages_cleared = sum(
            1
            for raw, p in zip(reply.points, points, strict=True)
            if raw.page is not None and p.page is None
        )
        saved = await self._documents.save_key_points(
            scope,
            doc.id,
            key_points={
                "prompt_version": prompt.version,
                "points": [p.model_dump() for p in points],
            },
            prompt_version=prompt.version,
        )
        logger.info(
            "key points generated",
            extra={
                "outcome": "generated",
                "attempts": attempts,
                "point_count": len(points),
                "pages_cleared": pages_cleared,
                "token_count": doc.token_count,
                "prompt_version": prompt.version,
                "saved": saved,
                "regenerate": regenerate,
            },
        )
        return KeyPointsOut(points=points, cached=False, prompt_version=prompt.version)

    async def _request_key_points(
        self, scope: Scope, prompt: RenderedPrompt, token_count: int | None
    ) -> tuple[keypoints_v1.KeyPointsReply, int]:
        """Ask for the points, retrying once on an invalid reply (FR-4.3-03). Returns the reply
        and the number of model calls it took."""
        for attempt in range(1, KEY_POINTS_ATTEMPTS + 1):
            raw = await self._llm.generate(
                system=prompt.system,
                user=prompt.user,
                kind=UsageKind.KEY_POINTS,
                usage=self._usage_log.recorder(scope),
                temperature=KEY_POINTS_TEMPERATURE,
            )
            reply = keypoints_v1.parse_reply(raw)
            if reply is not None:
                return reply, attempt
            logger.warning(
                "key points reply invalid",
                extra={"outcome": "invalid", "attempt": attempt, "prompt_version": prompt.version},
            )
        logger.warning(
            "key points generation failed",
            extra={
                "outcome": "failed",
                "attempts": KEY_POINTS_ATTEMPTS,
                "token_count": token_count,
                "prompt_version": prompt.version,
            },
        )
        raise GenerationFailedError(KEY_POINTS_GENERATION_FAILED_MESSAGE)
