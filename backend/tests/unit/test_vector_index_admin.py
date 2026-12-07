"""Spec 2.6.1 tests 10-14: index creation and namespace delete (Pinecone stub and the fake).

The Pinecone adapter runs against the loopback stub from ``test_pinecone_vectors``; no network.
"""

# Fixtures are imported from another test module and used by name (pytest fixture pattern).
# ruff: noqa: F811

import json
from typing import Any

import pytest

from app.core.errors import UpstreamUnavailableError
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.vectors import IndexRecord, VectorIndexSetupError
from tests.unit.test_pinecone_vectors import (  # noqa: F401  (fixtures are used by name)
    INDEX_NAME,
    Reply,
    Sleeps,
    StubServer,
    _error,
    make_index,
    sleeps,
    stub,
)

KEY = "test-pinecone-key"  # pragma: allowlist secret
INDEX_PATH = f"/indexes/{INDEX_NAME}"


def _description(
    stub_url: str, *, dimension: int = 3072, metric: str = "cosine", ready: bool = True
) -> dict[str, Any]:
    return {
        "name": INDEX_NAME,
        "host": stub_url,
        "schema": {
            "fields": {"v": {"type": "dense_vector", "dimension": dimension, "metric": metric}}
        },
        "status": {"ready": ready, "state": "Ready" if ready else "Initializing"},
        "deployment": {"deployment_type": "managed", "cloud": "aws", "region": "us-east-1"},
        "deletion_protection": "disabled",
    }


# 10
async def test_pinecone_ensure_index_creates_missing_serverless_cosine_index_FR_2_6_01(
    stub: StubServer, make_index: Any
) -> None:
    stub.script(
        "GET",
        INDEX_PATH,
        _error(404, "no such index"),
        Reply(200, _description(stub.url, ready=False)),
        Reply(200, _description(stub.url, ready=True)),
    )
    stub.script("POST", "/indexes", Reply(200, _description(stub.url, ready=False)))
    created = await make_index().ensure_index(
        dimension=3072, metric="cosine", cloud="aws", region="us-east-1"
    )
    assert created is True
    sent = stub.reqs("POST", "/indexes")
    assert len(sent) == 1
    body = json.dumps(sent[0].body)
    assert "3072" in body
    assert "cosine" in body
    assert "aws" in body
    assert "us-east-1" in body
    assert sent[0].body["name"] == INDEX_NAME
    assert len(stub.reqs("GET", INDEX_PATH)) >= 3  # exists check, then polled until ready


# 11
async def test_pinecone_ensure_index_existing_matching_index_is_left_alone(
    stub: StubServer, make_index: Any
) -> None:
    stub.script("GET", INDEX_PATH, Reply(200, _description(stub.url)))
    created = await make_index().ensure_index(
        dimension=3072, metric="cosine", cloud="aws", region="us-east-1"
    )
    assert created is False
    assert stub.reqs("POST", "/indexes") == []


# 12
@pytest.mark.parametrize("case", ["mismatch", "metric", "unauthorized"])
async def test_pinecone_ensure_index_mismatch_or_auth_error_raises_setup_error(
    stub: StubServer, make_index: Any, case: str
) -> None:
    if case == "mismatch":
        stub.script("GET", INDEX_PATH, Reply(200, _description(stub.url, dimension=768)))
    elif case == "metric":
        stub.script("GET", INDEX_PATH, Reply(200, _description(stub.url, metric="dotproduct")))
    else:
        stub.script("GET", INDEX_PATH, _error(404))
        stub.script("POST", "/indexes", _error(401, "STUB-SECRET-TEXT"))
    with pytest.raises(VectorIndexSetupError) as info:
        await make_index().ensure_index(
            dimension=3072, metric="cosine", cloud="aws", region="us-east-1"
        )
    message = str(info.value)
    assert INDEX_NAME in message or "401" in message
    assert "STUB-SECRET-TEXT" not in message
    assert KEY not in message
    if case == "mismatch":
        assert "768" in message and "3072" in message
    if case == "unauthorized":
        assert "401" in message
    if case != "unauthorized":
        assert stub.reqs("POST", "/indexes") == []


# 13
async def test_pinecone_delete_namespace_FR_2_6_03_deleted(
    stub: StubServer, make_index: Any
) -> None:
    index = make_index()
    assert await index.delete_namespace("ns-a") is True
    assert [r.path for r in stub.requests if r.method == "DELETE"] == ["/namespaces/ns-a"]


async def test_pinecone_delete_namespace_FR_2_6_03_missing_returns_false(
    stub: StubServer, make_index: Any
) -> None:
    stub.script("DELETE", "/namespaces/ns-a", _error(404))
    assert await make_index().delete_namespace("ns-a") is False


async def test_pinecone_delete_namespace_FR_2_6_03_outage_raises_after_three_attempts(
    stub: StubServer, make_index: Any
) -> None:
    stub.script("DELETE", "/namespaces/ns-a", _error(503))
    with pytest.raises(UpstreamUnavailableError):
        await make_index().delete_namespace("ns-a")
    assert len(stub.reqs("DELETE", "/namespaces/ns-a")) == 3


async def test_pinecone_delete_namespace_FR_2_6_03_empty_name_sends_nothing(
    stub: StubServer, make_index: Any
) -> None:
    with pytest.raises(ValueError):
        await make_index().delete_namespace("")
    assert stub.requests == []


# 14
async def test_fake_index_ensure_and_delete_namespace() -> None:
    index = InMemoryVectorIndex(dimension=3)
    assert await index.ensure_index(dimension=3, metric="cosine", cloud="aws", region="r") is True
    assert await index.ensure_index(dimension=3, metric="cosine", cloud="aws", region="r") is False
    assert len(index.calls_of("ensure_index")) == 2
    with pytest.raises(VectorIndexSetupError):
        await index.ensure_index(dimension=5, metric="cosine", cloud="aws", region="r")

    record = IndexRecord(id="d#0", values=[1.0, 0.0, 0.0], metadata={"k": 1})
    await index.upsert("a", [record])
    await index.upsert("b", [record])
    assert await index.delete_namespace("a") is True
    assert "a" not in index.namespaces
    assert index.ids("b") == {"d#0"}
    assert await index.delete_namespace("a") is False
    assert len(index.calls_of("delete_namespace")) == 2

    with pytest.raises(ValueError):
        await index.delete_namespace("")

    index.fail_with = UpstreamUnavailableError()
    with pytest.raises(UpstreamUnavailableError):
        await index.delete_namespace("b")
    with pytest.raises(UpstreamUnavailableError):
        await index.ensure_index(dimension=3, metric="cosine", cloud="aws", region="r")
