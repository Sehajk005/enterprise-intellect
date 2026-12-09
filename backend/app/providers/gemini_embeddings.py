"""Gemini implementation of EmbeddingProvider. Shares the google.genai import with gemini_llm.py.

Texts are sent as one ``types.Content`` per text: the SDK merges a plain list of strings into a
single content (one aggregated embedding) for gemini-embedding-2. Every call goes through
``with_retries``, which owns all retries (the SDK is left at its single-attempt default).
"""

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Self

import httpx
from google import genai
from google.genai import errors, types

from app.core.config import Settings
from app.core.usage import UsageEvent, UsageRecorder
from app.models.enums import UsageKind
from app.providers.embeddings import EmbeddingResponseError
from app.providers.retry import with_retries

logger = logging.getLogger("app.providers.embeddings")


def apply_instruction(template: str, text: str) -> str:
    """Insert ``text`` at ``{text}``. Not str.format: chunk text may contain braces."""
    prefix, suffix = template.split("{text}")
    return prefix + text + suffix


def is_retryable_gemini_error(exc: BaseException) -> bool:
    """Timeouts, 429 and 5xx are retried; everything else is not."""
    if isinstance(exc, errors.APIError):
        return exc.code == 429 or 500 <= exc.code <= 599
    return isinstance(exc, httpx.TimeoutException | TimeoutError)


def _input_tokens(embeddings: Sequence[types.ContentEmbedding], instructed: Sequence[str]) -> int:
    """Token count reported by Gemini, or a ~4 chars/token estimate when any count is missing."""
    counts = [e.statistics.token_count if e.statistics else None for e in embeddings]
    reported = [c for c in counts if c is not None]
    if len(reported) == len(counts):
        return round(sum(reported))
    return sum(math.ceil(len(t) / 4) for t in instructed)


class GeminiEmbeddingProvider:
    def __init__(
        self,
        client: genai.Client,
        *,
        model: str,
        dimension: int,
        doc_instruction: str,
        query_instruction: str,
        batch_size: int,
        timeout_s: float,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._model = model
        self._dimension = dimension
        self._doc_instruction = doc_instruction
        self._query_instruction = query_instruction
        self._batch_size = batch_size
        self._timeout_s = timeout_s
        self._sleep = sleep

    @classmethod
    def from_settings(cls, settings: Settings, *, client: genai.Client | None = None) -> Self:
        # Construction does no network I/O.
        if client is None:
            client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())
        return cls(
            client,
            model=settings.embedding_model,
            dimension=settings.embedding_dim,
            doc_instruction=settings.embedding_doc_instruction,
            query_instruction=settings.embedding_query_instruction,
            batch_size=settings.embedding_batch_size,
            timeout_s=settings.embedding_timeout_s,
        )

    @property
    def model(self) -> str:
        return self._model

    @property
    def dimension(self) -> int:
        return self._dimension

    async def embed_documents(
        self, texts: Sequence[str], *, usage: UsageRecorder
    ) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            vectors.extend(
                await self._embed_batch(batch, self._doc_instruction, UsageKind.EMBED_DOC, usage)
            )
        return vectors

    async def embed_query(self, text: str, *, usage: UsageRecorder) -> list[float]:
        vectors = await self._embed_batch(
            [text], self._query_instruction, UsageKind.EMBED_QUERY, usage
        )
        return vectors[0]

    async def _embed_batch(
        self,
        texts: Sequence[str],
        template: str,
        kind: UsageKind,
        usage: UsageRecorder,
    ) -> list[list[float]]:
        instructed = [apply_instruction(template, t) for t in texts]
        contents = [types.Content(role="user", parts=[types.Part(text=t)]) for t in instructed]
        config = types.EmbedContentConfig(output_dimensionality=self._dimension)
        start = time.perf_counter()
        response = await with_retries(
            lambda: self._client.aio.models.embed_content(
                model=self._model, contents=contents, config=config
            ),
            name=kind.value,
            model=self._model,
            is_retryable=is_retryable_gemini_error,
            timeout_s=self._timeout_s,
            sleep=self._sleep,
        )
        latency_ms = round((time.perf_counter() - start) * 1000)

        embeddings = response.embeddings or []
        if len(embeddings) != len(texts):
            raise EmbeddingResponseError("embedding count does not match the number of inputs")
        vectors = [list(e.values or []) for e in embeddings]
        if any(len(v) != self._dimension for v in vectors):
            raise EmbeddingResponseError("embedding length does not match the configured dimension")

        input_tokens = _input_tokens(embeddings, instructed)
        await usage.record(UsageEvent(kind, self._model, input_tokens, 0, latency_ms))
        logger.info(
            "embedding call",
            extra={
                "operation": kind.value,
                "model": self._model,
                "batch_size": len(texts),
                "input_tokens": input_tokens,
                "latency_ms": latency_ms,
            },
        )
        return vectors
