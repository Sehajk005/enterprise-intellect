"""AST layering checks for the ingestion job (spec 2.4.2, eval EV-05)."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
SERVICE = APP / "services" / "ingestion_job.py"
ALLOWED_OWNER_USERS = {"repositories/documents.py", "services/ingestion_job.py"}
FORBIDDEN_IMPORTS = (
    "sqlalchemy",
    "pinecone",
    "app.providers.pinecone_vectors",
    "app.providers.vectors",
)


def _mentions_get_job_owner(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr == "get_job_owner":
            return True
        if isinstance(node, ast.Name) and node.id == "get_job_owner":
            return True
        if (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name == "get_job_owner"
        ):
            return True
    return False


def _service_violations(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        for module in modules:
            if any(module == f or module.startswith(f + ".") for f in FORBIDDEN_IMPORTS):
                found.append(f"import {module}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "upsert"
        ):
            target = node.func.value
            if not (isinstance(target, ast.Attribute) and target.attr == "vectors"):
                found.append("upsert on something other than the vectors repository")
    return found


def test_EV_05_get_job_owner_is_referenced_only_by_documents_repo_and_job_service() -> None:
    users = {
        path.relative_to(APP).as_posix()
        for path in APP.rglob("*.py")
        if _mentions_get_job_owner(path.read_text(encoding="utf-8"))
    }
    assert users == ALLOWED_OWNER_USERS


def test_EV_05_job_service_has_no_session_or_index_imports() -> None:
    assert _service_violations(SERVICE.read_text(encoding="utf-8")) == []


def test_EV_05_checker_flags_a_violating_source() -> None:  # positive control
    bad = "from sqlalchemy.ext.asyncio import AsyncSession\nindex.upsert(ns, rows)\n"
    assert _service_violations(bad) == [
        "import sqlalchemy.ext.asyncio",
        "upsert on something other than the vectors repository",
    ]
