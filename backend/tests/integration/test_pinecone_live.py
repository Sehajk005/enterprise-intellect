"""Live Pinecone smoke (spec 2.1.3, test 41, AC-2.1-03 c, EV-20).

Deselected by default (``-m "not live"``). Run with a real key exported in the shell, against the
existing 3,072-dimension cosine index named by PINECONE_INDEX:
``PINECONE_API_KEY=... uv run pytest -m live tests/integration/test_pinecone_live.py``
"""

import asyncio
import contextlib
import os
import time
import uuid
from collections.abc import Awaitable, Callable

import pytest

from app.core.config import get_settings
from app.providers.pinecone_vectors import PineconeVectorIndex
from app.providers.vectors import IndexMatch, IndexRecord

pytestmark = pytest.mark.live

_PLACEHOLDER = "test-pinecone-key"  # pragma: allowlist secret
DIM = 3072
POLL_EVERY_S = 1.0
POLL_MAX_S = 30.0


@pytest.fixture(autouse=True)
def _require_real_key() -> None:
    key = os.environ.get("PINECONE_API_KEY", "")
    if not key or key == _PLACEHOLDER:
        pytest.skip("PINECONE_API_KEY is not set to a real key; export it in the shell")


def _vec(position: int) -> list[float]:
    values = [0.0] * DIM
    values[position] = 1.0
    return values


def _record(record_id: str, position: int, text: str) -> IndexRecord:
    doc_id = record_id.split("#")[0]
    return IndexRecord(
        id=record_id,
        values=_vec(position),
        metadata={
            "doc_id": doc_id,
            "doc_version": 1,
            "filename": "smoke.pdf",
            "chunk_index": int(record_id.split("#")[1]),
            "chunker_version": "sa-1",
            "embedding_model": "gemini-embedding-2",
            "text": text,
        },
    )


async def _poll(
    probe: Callable[[], Awaitable[list[IndexMatch]]],
    done: Callable[[list[IndexMatch]], bool],
) -> list[IndexMatch]:
    deadline = time.monotonic() + POLL_MAX_S
    while True:
        got = await probe()
        if done(got):
            return got
        if time.monotonic() >= deadline:
            raise AssertionError(f"index did not converge within {POLL_MAX_S}s: {got!r}")
        await asyncio.sleep(POLL_EVERY_S)


async def test_live_pinecone_upsert_query_delete_in_scratch_namespace_AC_2_1_03() -> None:
    index = PineconeVectorIndex.from_settings(get_settings())
    ns = f"ei_smoke_{uuid.uuid4().hex}"
    try:
        assert (await index.describe_index_stats()).dimension == DIM
        await index.upsert(
            ns,
            [_record(f"X#{i}", i, f"x chunk {i}") for i in range(3)] + [_record("Y#0", 10, "y")],
        )

        async def probe() -> list[IndexMatch]:
            return await index.query(ns, _vec(0), top_k=4)

        got = await _poll(probe, lambda m: bool(m) and m[0].id == "X#0")
        assert got[0].metadata["text"] == "x chunk 0"
        assert got[0].metadata["doc_id"] == "X"

        assert await index.delete_by_prefix(ns, "X#") == 3
        got = await _poll(probe, lambda m: [x.id for x in m] == ["Y#0"])
        assert [m.id for m in got] == ["Y#0"]
    finally:
        with contextlib.suppress(Exception):
            await index.delete_by_prefix(ns, "Y#")
        with contextlib.suppress(Exception):
            data = await index._data_index()
            await data.delete_namespace(name=ns)
        await index.aclose()
