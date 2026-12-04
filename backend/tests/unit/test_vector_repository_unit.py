"""Spec 2.1.3 tests 20-22: VectorRepository without a database."""

import ast
import inspect
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.repositories.vectors import (
    VectorRepository,
    _is_kb_namespace,
    personal_namespace_for,
)
from tests.fakes.vector_index import InMemoryVectorIndex

APP = Path(__file__).resolve().parents[2] / "app"


# 20
async def test_repository_methods_never_take_a_namespace_FR_2_1_05() -> None:
    for name in ("upsert", "query", "delete_document"):
        params = list(inspect.signature(getattr(VectorRepository, name)).parameters)
        assert "namespace" not in params
        assert "filter" not in params
        assert params[1] == "scope"

    session = MagicMock()
    index = InMemoryVectorIndex(dimension=8)
    repo = VectorRepository(session, index, dimension=8)
    doc_id = uuid.uuid4()
    with pytest.raises(TypeError):
        await repo.upsert("not-a-scope", doc_id, [], chunker_version="v1", embedding_model="m")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        await repo.query("not-a-scope", [0.0] * 8, 5)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        await repo.delete_document("not-a-scope", doc_id)  # type: ignore[arg-type]
    assert session.mock_calls == []
    assert index.calls == []


# 21
@pytest.mark.parametrize(
    ("kind", "suffix", "ok"),
    [
        ("kb", "kb", True),
        ("kb", "kb_v2", True),
        ("kb", "kb_v10", True),
        ("kb", "kbx", False),
        ("kb", "kb_v", False),
        ("kb", "user_OTHER", False),
        ("other-org-kb", "", False),
    ],
)
def test_namespace_helpers_and_guard(kind: str, suffix: str, ok: bool) -> None:
    org, other_org, owner, other_user = (uuid.uuid4() for _ in range(4))
    assert personal_namespace_for(org, owner) == f"org_{org}_user_{owner}"
    if kind == "other-org-kb":
        assert _is_kb_namespace(org, f"org_{other_org}_kb") is False
        return
    namespace = f"org_{org}_{suffix.replace('OTHER', str(other_user))}"
    assert _is_kb_namespace(org, namespace) is ok
    # a personal namespace never passes as a KB namespace
    assert _is_kb_namespace(org, personal_namespace_for(org, owner)) is False
    assert personal_namespace_for(org, owner) != personal_namespace_for(org, other_user)


# 22
def _imports_low_level_index(tree: ast.AST) -> list[str]:
    forbidden_modules = {"app.providers.vectors", "app.providers.pinecone_vectors"}
    forbidden_names = {"VectorIndex", "get_vector_index", "PineconeVectorIndex"}
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            hits += [a.name for a in node.names if a.name in forbidden_modules]
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module in forbidden_modules:
                hits.append(node.module)
            elif node.module == "app.providers":
                hits += [a.name for a in node.names if a.name in forbidden_names]
    return hits


def test_services_and_routes_never_import_the_low_level_vector_index_NFR_2_1_04() -> None:
    control = APP / "repositories" / "vectors.py"
    assert _imports_low_level_index(ast.parse(control.read_text(encoding="utf-8"))), (
        "scan is vacuous: the repository itself must import the low-level index"
    )
    offenders: dict[Path, list[str]] = {}
    for folder in ("services", "api"):
        for path in (APP / folder).rglob("*.py"):
            hits = _imports_low_level_index(ast.parse(path.read_text(encoding="utf-8")))
            if hits:
                offenders[path] = hits
    assert offenders == {}
