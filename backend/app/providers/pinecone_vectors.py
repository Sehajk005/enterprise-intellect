"""Pinecone adapter for ``VectorIndex`` (spec 2.1.3). The only module that imports ``pinecone``.

Every data-plane call goes through ``with_retries`` (3 attempts, per-attempt timeout). The SDK's
own transport retries are switched off, so "3 attempts" means 3 HTTP requests. The index host is
resolved lazily on first use, so building the adapter does no network I/O.

Logs carry the operation, namespace, count and latency, never vector values, metadata, filters,
exception text or the API key.
"""

import asyncio
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import partial
from typing import Any, Final, Self

import httpx
from pinecone import ApiError, AsyncPinecone, NotFoundError, RetryConfig, ServerlessSpec
from pinecone.async_client.async_index import AsyncIndex

from app.core.config import Settings
from app.providers.retry import with_retries
from app.providers.vectors import IndexMatch, IndexRecord, IndexStats, VectorIndexSetupError

logger = logging.getLogger("app.providers.vectors")

PINECONE_TIMEOUT_S: Final = 10.0
UPSERT_BATCH_SIZE: Final = 20  # 3,072 floats as JSON are ~60-70 KB per record; stays under 2 MB
DELETE_BATCH_SIZE: Final = 1000  # Pinecone's per-request delete cap

INDEX_POLL_S: Final = 2.0
INDEX_READY_TIMEOUT_S: Final = 180

_RETRYABLE_STATUS: Final = frozenset({408, 429})


def is_retryable_pinecone_error(exc: BaseException) -> bool:
    """Timeouts, 408, 429 and 5xx are retried; everything else is the caller's problem."""
    if isinstance(exc, ApiError):
        return exc.status_code in _RETRYABLE_STATUS or 500 <= exc.status_code <= 599
    return isinstance(exc, httpx.TimeoutException | TimeoutError)  # PineconeTimeoutError too


def _disable_sdk_retries(idx: AsyncIndex) -> None:
    """Replace the SDK's transport retry policy (pinecone 10.3.0, private attribute).

    ``AsyncIndex`` takes no retry option and defaults to 3 retries on 408/429/5xx. This must run
    before the lazy httpx client is built. Tests count HTTP requests, so an SDK upgrade that
    breaks this fails loudly.
    """
    http: Any = idx._http
    http._config = dataclasses.replace(http._config, retry_config=RetryConfig(max_retries=0))


def _read_attr(model: Any, name: str) -> Any:
    """``IndexModel.dimension`` / ``.metric`` raise when the index has no single dense field."""
    try:
        return getattr(model, name)
    except AttributeError:
        return None


class PineconeVectorIndex:
    def __init__(
        self,
        client: AsyncPinecone,
        *,
        index_name: str,
        index_host: str | None = None,
        timeout_s: float = PINECONE_TIMEOUT_S,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._index_name = index_name
        self._index_host = index_host
        self._timeout_s = timeout_s
        self._sleep = sleep
        self._index: AsyncIndex | None = None
        self._lock = asyncio.Lock()

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        client: AsyncPinecone | None = None,
        index_host: str | None = None,
    ) -> Self:
        if client is None:
            client = AsyncPinecone(
                api_key=settings.pinecone_api_key.get_secret_value(),
                timeout=PINECONE_TIMEOUT_S,
                retry_config=RetryConfig(max_retries=0),
            )
        return cls(client, index_name=settings.pinecone_index, index_host=index_host)

    async def _resolve(self) -> AsyncIndex:
        async with self._lock:
            if self._index is None:
                idx = await self._client.index(name=self._index_name, host=self._index_host or "")
                _disable_sdk_retries(idx)
                self._index = idx
            return self._index

    async def _data_index(self) -> AsyncIndex:
        """The host lookup (a control-plane call on a cold process) gets the same retry policy."""
        if self._index is not None:
            return self._index
        return await self._call("describe_index", self._resolve)

    async def _call[T](self, name: str, operation: Callable[[], Awaitable[T]]) -> T:
        return await with_retries(
            operation,
            name=f"pinecone_{name}",
            model=None,
            is_retryable=is_retryable_pinecone_error,
            timeout_s=self._timeout_s,
            sleep=self._sleep,
        )

    @staticmethod
    def _log(operation: str, namespace: str | None, count: int, started: float) -> None:
        logger.info(
            "vector call",
            extra={
                "operation": operation,
                "namespace": namespace,
                "count": count,
                "latency_ms": round((time.monotonic() - started) * 1000),
            },
        )

    async def upsert(self, namespace: str, records: Sequence[IndexRecord]) -> None:
        if not records:
            return
        started = time.monotonic()
        idx = await self._data_index()
        for start in range(0, len(records), UPSERT_BATCH_SIZE):
            batch = [
                {"id": r.id, "values": list(r.values), "metadata": dict(r.metadata)}
                for r in records[start : start + UPSERT_BATCH_SIZE]
            ]
            # batch_size=None: a failed request raises (with batch_size set the SDK swallows it).
            # Upsert is idempotent (same ID overwrites), so retrying a whole batch is safe.
            await self._call(
                "upsert",
                partial(
                    idx.upsert,
                    vectors=batch,
                    namespace=namespace,
                    batch_size=None,
                    show_progress=False,
                ),
            )
        self._log("upsert", namespace, len(records), started)

    async def query(
        self,
        namespace: str,
        vector: Sequence[float],
        top_k: int,
        filter: Mapping[str, Any] | None = None,
    ) -> list[IndexMatch]:
        started = time.monotonic()
        idx = await self._data_index()
        response = await self._call(
            "query",
            lambda: idx.query(
                vector=list(vector),
                top_k=top_k,
                namespace=namespace,
                filter=filter,
                include_metadata=True,
                include_values=False,
            ),
        )
        matches = [
            IndexMatch(id=m.id, score=m.score, metadata=dict(m.metadata or {}))
            for m in response.matches
        ]
        self._log("query", namespace, len(matches), started)
        return matches

    async def delete_by_prefix(self, namespace: str, prefix: str) -> int:
        if not prefix:
            raise ValueError("an empty prefix would match the whole namespace")
        started = time.monotonic()
        idx = await self._data_index()
        ids: list[str] = []
        token: str | None = None
        try:
            while True:
                page = await self._call(
                    "list",
                    partial(
                        idx.list_paginated,
                        prefix=prefix,
                        pagination_token=token,
                        namespace=namespace,
                    ),
                )
                ids += [v.id for v in page.vectors if v.id]
                token = page.pagination.next if page.pagination else None
                if token is None:
                    break
            # Everything is collected first: deleting mid-walk could invalidate the token.
            for start in range(0, len(ids), DELETE_BATCH_SIZE):
                chunk = ids[start : start + DELETE_BATCH_SIZE]
                await self._call("delete", partial(idx.delete, ids=chunk, namespace=namespace))
        except NotFoundError:
            return 0  # the namespace does not exist, so there is nothing to delete
        self._log("delete", namespace, len(ids), started)
        return len(ids)

    async def describe_index_stats(self) -> IndexStats:
        """One attempt, no retries: /health has its own time budget."""
        started = time.monotonic()
        idx = await self._resolve()
        stats = await idx.describe_index_stats()
        self._log("describe_index_stats", None, stats.total_vector_count, started)
        return IndexStats(dimension=stats.dimension, total_vector_count=stats.total_vector_count)

    async def _admin[T](self, operation: str, call: Callable[[], Awaitable[T]]) -> T:
        """A control-plane call with the shared retry policy. A non-retryable API error becomes
        ``VectorIndexSetupError`` with the status code only (the API text can echo the request)."""
        try:
            return await self._call(operation, call)
        except NotFoundError:
            raise
        except ApiError as exc:
            raise VectorIndexSetupError(
                f"Pinecone {operation} failed with status {exc.status_code}"
            ) from None

    async def ensure_index(self, *, dimension: int, metric: str, cloud: str, region: str) -> bool:
        """Create the serverless index if it is missing, wait until it is ready, then check that
        its dimension and metric match. True only when this call created it."""
        started = time.monotonic()
        name = self._index_name
        indexes = self._client.indexes
        created = False
        try:
            model = await self._admin("describe_index", partial(indexes.describe, name))
        except NotFoundError:
            model = None
        if model is None:
            # The legacy dimension/metric/spec form: a schema= index is a document index and
            # would not accept the plain vector upserts this app makes.
            try:
                await self._admin(
                    "create_index",
                    partial(
                        indexes.create,
                        name=name,
                        dimension=dimension,
                        metric=metric,
                        spec=ServerlessSpec(cloud=cloud, region=region),
                        timeout=-1,
                    ),
                )
                created = True
            except VectorIndexSetupError as exc:
                if "status 409" not in str(exc):
                    raise
                # someone else created it first
        polls = int(INDEX_READY_TIMEOUT_S / INDEX_POLL_S)
        for attempt in range(polls + 1):
            model = await self._admin("describe_index", partial(indexes.describe, name))
            if model.status.ready:
                break
            if attempt < polls:
                await self._sleep(INDEX_POLL_S)
        else:
            raise VectorIndexSetupError(
                f"Pinecone index '{name}' was not ready after {INDEX_READY_TIMEOUT_S}s"
            )
        actual_dimension = _read_attr(model, "dimension")
        actual_metric = _read_attr(model, "metric")
        if actual_dimension != dimension or str(actual_metric).lower() != metric.lower():
            raise VectorIndexSetupError(
                f"Pinecone index '{name}' has dimension {actual_dimension} and metric "
                f"{actual_metric}; expected {dimension} and {metric}"
            )
        self._log("ensure_index", None, int(created), started)
        return created

    async def delete_namespace(self, namespace: str) -> bool:
        if not namespace:
            raise ValueError("a namespace name is required")
        started = time.monotonic()
        try:
            idx = await self._resolve_admin()
            await self._admin("delete_namespace", partial(idx.delete_namespace, name=namespace))
        except NotFoundError:
            return False  # the index or the namespace does not exist: nothing to delete
        self._log("delete_namespace", namespace, 1, started)
        return True

    async def _resolve_admin(self) -> AsyncIndex:
        """Like ``_data_index`` but a non-retryable API error becomes ``VectorIndexSetupError``."""
        if self._index is not None:
            return self._index
        return await self._admin("describe_index", self._resolve)

    async def aclose(self) -> None:
        index, self._index = self._index, None
        if index is not None:
            await index.close()
        await self._client.close()
