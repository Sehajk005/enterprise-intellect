"""Layering scan (spec 2.1.2, test 29): vendor SDKs are imported only under app/providers."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"


def _vendor_imports(tree: ast.AST) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            hits += [a.name for a in node.names if a.name.split(".")[0] in {"google", "pinecone"}]
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root == "pinecone" or node.module.startswith("google.genai"):
                hits.append(node.module)
            elif node.module == "google" and any(a.name == "genai" for a in node.names):
                hits.append("google.genai")
    return hits


def test_google_genai_and_pinecone_imported_only_in_providers() -> None:
    found: dict[Path, list[str]] = {}
    for path in APP.rglob("*.py"):
        hits = _vendor_imports(ast.parse(path.read_text(encoding="utf-8")))
        if hits:
            found[path] = hits

    assert found, "scan is vacuous: expected at least gemini_embeddings.py"
    providers = APP / "providers"
    outside = [p for p in found if providers not in p.parents]
    assert outside == []
