"""Spec 2.1.3 tests 1-4: the in-memory vector index used by AC-2.1-03."""

import math

import pytest

from app.providers.vectors import IndexRecord
from tests.fakes.vector_index import InMemoryVectorIndex


def _rec(rec_id: str, values: list[float], **meta: str | int) -> IndexRecord:
    return IndexRecord(id=rec_id, values=values, metadata=dict(meta))


# 1
async def test_fake_query_ranks_by_cosine_and_respects_top_k() -> None:
    index = InMemoryVectorIndex(dimension=3)
    await index.upsert(
        "ns",
        [
            _rec("far#0", [0.0, 1.0, 0.0]),
            _rec("near#0", [1.0, 0.0, 0.0]),
            _rec("mid#0", [1.0, 1.0, 0.0]),
        ],
    )
    got = await index.query("ns", [1.0, 0.0, 0.0], top_k=2)
    assert [m.id for m in got] == ["near#0", "mid#0"]
    assert math.isclose(got[0].score, 1.0, abs_tol=1e-9)
    assert math.isclose(got[1].score, 1 / math.sqrt(2), abs_tol=1e-9)


# 2
async def test_fake_namespaces_are_isolated_AC_2_1_03() -> None:
    index = InMemoryVectorIndex(dimension=3)
    for ns in ("ns-a", "ns-b"):
        await index.upsert(ns, [_rec(f"{ns}-1#0", [1.0, 0.0, 0.0]), _rec(f"{ns}-2#0", [1.0, 0, 0])])
    got = await index.query("ns-a", [1.0, 0.0, 0.0], top_k=10)
    assert {m.id for m in got} == {"ns-a-1#0", "ns-a-2#0"}
    assert await index.query("ns-unknown", [1.0, 0.0, 0.0], top_k=10) == []


# 3
async def test_fake_eq_filter_and_delete_by_prefix_are_exact_AC_2_1_03() -> None:
    index = InMemoryVectorIndex(dimension=2)
    v = [1.0, 0.0]
    await index.upsert(
        "ns",
        [
            _rec("a#0", v, doc_id="a"),
            _rec("a#1", v, doc_id="a"),
            _rec("ab#0", v, doc_id="ab"),
        ],
    )
    await index.upsert("other", [_rec("a#0", v, doc_id="a")])
    got = await index.query("ns", v, top_k=10, filter={"doc_id": {"$eq": "a"}})
    assert {m.id for m in got} == {"a#0", "a#1"}
    assert await index.delete_by_prefix("ns", "a#") == 2
    assert index.ids("ns") == {"ab#0"}
    assert index.ids("other") == {"a#0"}
    assert await index.delete_by_prefix("ns", "a#") == 0


# 4
async def test_fake_rejects_null_metadata_empty_prefix_and_wrong_dimension() -> None:
    index = InMemoryVectorIndex(dimension=3)
    with pytest.raises(ValueError):
        await index.upsert("ns", [IndexRecord("a#0", [1.0, 0.0, 0.0], {"page": None})])  # type: ignore[dict-item]
    with pytest.raises(ValueError):
        await index.delete_by_prefix("ns", "")
    with pytest.raises(ValueError):
        await index.query("ns", [1.0, 0.0], top_k=1)
