"""AST layering check for the query rewriter (spec 3.2.2, plan test 17)."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
FILES = (
    APP / "services" / "query_rewrite.py",
    APP / "prompts" / "rewrite_v1.py",
    APP / "prompts" / "common.py",
)
FORBIDDEN = (
    "sqlalchemy",
    "pinecone",
    "google",
    "app.providers.gemini_llm",
    "app.providers.fake_llm",
    "app.repositories",
)


def _violations(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        found += [
            f"import {m}"
            for m in modules
            if any(m == f or m.startswith(f + ".") for f in FORBIDDEN)
        ]
    return found


def test_query_rewrite_service_imports_no_sdk_session_or_concrete_provider() -> None:
    for path in FILES:
        assert _violations(path.read_text(encoding="utf-8")) == [], path.name


def test_layering_scan_flags_forbidden_imports_positive_control() -> None:
    source = "from google import genai\nfrom sqlalchemy.ext.asyncio import AsyncSession\n"
    assert len(_violations(source)) == 2
