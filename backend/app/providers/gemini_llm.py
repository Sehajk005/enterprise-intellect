"""Gemini implementation of LLMProvider (FR-3.2-01).

Model, temperature, max output tokens and the per-call timeout come from config. Every request
goes through ``with_retries``. A stream is retried only until its first chunk arrives: after
text was yielded a retry would duplicate it, so a later failure raises ``upstream_unavailable``.
No tools are ever sent. Logs carry operation, model, token counts and timings, never text.
"""

import asyncio
import logging
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Self

from google import genai
from google.genai import types

from app.core.config import Settings
from app.core.errors import UpstreamUnavailableError
from app.core.usage import UsageEvent, UsageRecorder
from app.models.enums import UsageKind
from app.providers.gemini_embeddings import is_retryable_gemini_error
from app.providers.llm import check_llm_kind
from app.providers.retry import with_retries

logger = logging.getLogger("app.providers.llm")


def _tokens(
    metadata: types.GenerateContentResponseUsageMetadata | None,
    system: str,
    user: str,
    text: str,
) -> tuple[int, int]:
    """Reported token counts, or a ~4 chars/token estimate for any missing one."""
    prompt = metadata.prompt_token_count if metadata else None
    candidates = metadata.candidates_token_count if metadata else None
    thoughts = (metadata.thoughts_token_count if metadata else None) or 0
    input_tokens = prompt if prompt is not None else math.ceil((len(system) + len(user)) / 4)
    output_tokens = candidates + thoughts if candidates is not None else math.ceil(len(text) / 4)
    return input_tokens, output_tokens


class GeminiLLMProvider:
    def __init__(
        self,
        client: genai.Client,
        *,
        model: str,
        temperature: float,
        max_output_tokens: int,
        timeout_s: float,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._model = model
        self._temperature = temperature
        self._max_output_tokens = max_output_tokens
        self._timeout_s = timeout_s
        self._sleep = sleep

    @classmethod
    def from_settings(cls, settings: Settings, *, client: genai.Client | None = None) -> Self:
        # Construction does no network I/O.
        if client is None:
            client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())
        return cls(
            client,
            model=settings.llm_model,
            temperature=settings.llm_temperature,
            max_output_tokens=settings.max_output_tokens,
            timeout_s=settings.llm_timeout_s,
        )

    @property
    def model(self) -> str:
        return self._model

    def _config(self, system: str, temperature: float | None) -> types.GenerateContentConfig:
        # `is None`, not truthiness: 0.0 (rewrite) must be sent as 0.0. No tools, ever.
        return types.GenerateContentConfig(
            system_instruction=system,
            temperature=self._temperature if temperature is None else temperature,
            max_output_tokens=self._max_output_tokens,
        )

    @staticmethod
    def _contents(user: str) -> list[types.Content]:
        return [types.Content(role="user", parts=[types.Part(text=user)])]

    async def _finish(
        self,
        usage: UsageRecorder,
        kind: UsageKind,
        mode: str,
        input_tokens: int,
        output_tokens: int,
        started: float,
        **timings: int | None,
    ) -> None:
        """Record the one usage event of a successful call and log it (never text)."""
        latency_ms = round((time.monotonic() - started) * 1000)
        await usage.record(UsageEvent(kind, self._model, input_tokens, output_tokens, latency_ms))
        logger.info(
            "llm call",
            extra={
                "operation": kind.value,
                "model": self._model,
                "mode": mode,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "latency_ms": latency_ms,
                **timings,
            },
        )

    async def generate(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> str:
        check_llm_kind(kind)
        started = time.monotonic()
        config = self._config(system, temperature)
        contents = self._contents(user)
        response = await with_retries(
            lambda: self._client.aio.models.generate_content(
                model=self._model, contents=contents, config=config
            ),
            name=kind.value,
            model=self._model,
            is_retryable=is_retryable_gemini_error,
            timeout_s=self._timeout_s,
            sleep=self._sleep,
        )
        text = response.text or ""
        input_tokens, output_tokens = _tokens(response.usage_metadata, system, user, text)
        await self._finish(usage, kind, "generate", input_tokens, output_tokens, started)
        return text

    async def stream(
        self,
        *,
        system: str,
        user: str,
        kind: UsageKind,
        usage: UsageRecorder,
        temperature: float | None = None,
    ) -> AsyncIterator[str]:
        check_llm_kind(kind)
        started = time.monotonic()
        config = self._config(system, temperature)
        contents = self._contents(user)
        client = self._client

        async def open_stream() -> tuple[Any, types.GenerateContentResponse | None]:
            # One attempt = open + first chunk, so failures before any output are retried.
            it = await client.aio.models.generate_content_stream(
                model=self._model, contents=contents, config=config
            )
            try:
                return it, await anext(it)
            except StopAsyncIteration:
                return it, None

        upstream, first = await with_retries(
            open_stream,
            name=kind.value,
            model=self._model,
            is_retryable=is_retryable_gemini_error,
            timeout_s=self._timeout_s,
            sleep=self._sleep,
        )
        yielded: list[str] = []
        metadata: types.GenerateContentResponseUsageMetadata | None = None
        first_token_ms: int | None = None
        try:
            chunk = first
            while chunk is not None:
                if chunk.usage_metadata is not None:
                    metadata = chunk.usage_metadata
                text = chunk.text
                if text:
                    if first_token_ms is None:
                        first_token_ms = round((time.monotonic() - started) * 1000)
                    yielded.append(text)
                    yield text
                try:
                    async with asyncio.timeout(self._timeout_s):
                        chunk = await anext(upstream)
                except StopAsyncIteration:
                    chunk = None
                except Exception as exc:
                    if isinstance(exc, TimeoutError) or is_retryable_gemini_error(exc):
                        logger.error(
                            "llm stream failed",
                            extra={
                                "operation": kind.value,
                                "model": self._model,
                                "error_type": type(exc).__name__,
                                "status_code": getattr(exc, "code", None),
                                "chunks_yielded": len(yielded),
                            },
                        )
                        raise UpstreamUnavailableError() from exc
                    raise
            input_tokens, output_tokens = _tokens(metadata, system, user, "".join(yielded))
            await self._finish(
                usage,
                kind,
                "stream",
                input_tokens,
                output_tokens,
                started,
                first_token_ms=first_token_ms,
            )
        finally:
            aclose = getattr(upstream, "aclose", None)
            if aclose is not None:
                await aclose()
