"""DocumentDeletionService with stub units, no database (spec 2.4.6, plan U1-U7, L1-L2).

Stub units record events in order: ``open``, the repository call, ``commit`` or ``rollback``.
Eval cases EV-14 (U1, U4, U5, U6) and EV-13 (U7) are marked in the names.
"""

import ast
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.errors import ForbiddenError, NotFoundError, UpstreamUnavailableError
from app.core.scope import Scope
from app.models.enums import DocScope, UserRole
from app.providers.storage import StorageError
from app.repositories.documents import DeletionTarget
from app.services.document_delete import DeletionRepositories, DocumentDeletionService

APP = Path(__file__).resolve().parents[2] / "app"
SERVICE = APP / "services" / "document_delete.py"
FORBIDDEN_IMPORTS = (
    "sqlalchemy",
    "pinecone",
    "app.providers.pinecone_vectors",
    "app.providers.vectors",
)

ORG, ADMIN = uuid.uuid4(), uuid.uuid4()
SCOPE_ADMIN = Scope(ORG, ADMIN, UserRole.ADMIN)
OLD = DeletionTarget(uuid.uuid4(), 1, "a" * 32, "b" * 32, "Old.txt")
TARGET = DeletionTarget(uuid.uuid4(), 2, "c" * 32, None, "Target.txt")


class _Docs:
    def __init__(self, stub: "Stub") -> None:
        self._stub = stub

    async def mark_deleting(
        self, scope: Scope, *, doc_scope: DocScope, doc_id: uuid.UUID
    ) -> list[DeletionTarget]:
        self._stub.events.append("mark")
        return list(self._stub.targets)

    async def delete_deleting(
        self, scope: Scope, *, doc_scope: DocScope, doc_id: uuid.UUID
    ) -> bool:
        self._stub.events.append(f"row:{doc_id}")
        return self._stub.row_result


class _Vecs:
    def __init__(self, stub: "Stub") -> None:
        self._stub = stub

    async def delete_document(self, scope: Scope, doc_id: uuid.UUID) -> int:
        self._stub.events.append(f"vec:{doc_id}")
        exc = self._stub.vec_exc_for.get(doc_id) or self._stub.vec_exc
        if exc is not None:
            raise exc
        return 3


class _Storage:
    def __init__(self, stub: "Stub") -> None:
        self._stub = stub

    async def save(self, data: bytes) -> str:  # pragma: no cover - never used
        raise AssertionError

    async def open(self, key: str) -> bytes:  # pragma: no cover - never used
        raise AssertionError

    async def delete(self, key: str) -> None:
        self._stub.events.append(f"file:{key}")
        if self._stub.storage_exc is not None:
            raise self._stub.storage_exc


class _NoAudit:
    """No-op recorder: keeps the event-order assertions of the delete steps unchanged."""

    async def record(self, *args: Any, **kw: Any) -> None:
        return None


class Stub:
    def __init__(
        self,
        targets: list[DeletionTarget],
        *,
        vec_exc: BaseException | None = None,
        storage_exc: BaseException | None = None,
        row_result: bool = True,
        vec_exc_for: dict[uuid.UUID, BaseException] | None = None,
    ) -> None:
        self.vec_exc_for = vec_exc_for or {}
        self.targets = targets
        self.vec_exc = vec_exc
        self.storage_exc = storage_exc
        self.row_result = row_result
        self.events: list[str] = []
        self.entered = 0

    @asynccontextmanager
    async def units(self) -> AsyncIterator[DeletionRepositories]:
        self.entered += 1
        self.events.append("open")
        repos = DeletionRepositories(
            documents=cast(Any, _Docs(self)),
            vectors=cast(Any, _Vecs(self)),
            audit=cast(Any, _NoAudit()),
        )
        try:
            yield repos
        except BaseException:
            self.events.append("rollback")
            raise
        self.events.append("commit")

    def service(self) -> DocumentDeletionService:
        return DocumentDeletionService(self.units, cast(Any, _Storage(self)))

    def steps(self) -> list[str]:
        return [e for e in self.events if e != "open"]


def _short(steps: list[str]) -> list[str]:
    names = {str(OLD.id): "old", str(TARGET.id): "target"}
    out = []
    for step in steps:
        head, _, tail = step.partition(":")
        out.append(f"{head}:{names.get(tail, tail)}" if tail and tail in names else step)
    return out


# -- U1 / EV-14 -------------------------------------------------------------------------------------
async def test_FR_2_4_08_steps_run_in_order_deleting_vectors_files_row() -> None:  # EV-14
    stub = Stub([OLD, TARGET])
    await stub.service().delete(SCOPE_ADMIN, DocScope.KB, TARGET.id)
    assert _short(stub.steps()) == [
        "mark",
        "commit",
        "vec:old",
        "commit",
        f"file:{OLD.raw_path}",
        f"file:{OLD.text_path}",
        "row:old",
        "commit",
        "vec:target",
        "commit",
        f"file:{TARGET.raw_path}",
        "row:target",
        "commit",
    ]
    assert sum(1 for e in stub.events if e.startswith("vec:")) == 2
    assert sum(1 for e in stub.events if e.startswith("row:")) == 2


# -- U2 ---------------------------------------------------------------------------------------------
async def test_not_found_when_nothing_marked() -> None:
    stub = Stub([])
    with pytest.raises(NotFoundError):
        await stub.service().delete(SCOPE_ADMIN, DocScope.KB, uuid.uuid4())
    assert stub.steps() == ["mark", "commit"]


# -- U3 ---------------------------------------------------------------------------------------------
async def test_kb_delete_by_non_admin_scope_forbidden_before_any_unit() -> None:
    stub = Stub([TARGET])
    scope = Scope(ORG, uuid.uuid4(), UserRole.USER)
    with pytest.raises(ForbiddenError):
        await stub.service().delete(scope, DocScope.KB, TARGET.id)
    assert stub.entered == 0
    assert stub.events == []


# -- U4 / EV-14 -------------------------------------------------------------------------------------
async def test_vector_step_failure_propagates_and_stops(
    caplog: pytest.LogCaptureFixture,
) -> None:  # EV-14
    exc = UpstreamUnavailableError()
    stub = Stub([TARGET], vec_exc=exc)
    caplog.set_level(logging.INFO)
    with pytest.raises(UpstreamUnavailableError) as info:
        await stub.service().delete(SCOPE_ADMIN, DocScope.KB, TARGET.id)
    assert info.value is exc
    assert _short(stub.steps()) == ["mark", "commit", "vec:target", "rollback"]
    warnings = [r for r in caplog.records if r.getMessage() == "document delete incomplete"]
    assert len(warnings) == 1
    w = warnings[0]
    assert w.levelno == logging.WARNING
    assert w.__dict__["step"] == "vectors"
    assert w.__dict__["error_type"] == "UpstreamUnavailableError"
    assert w.__dict__["doc_id"] == str(TARGET.id)
    assert w.__dict__["row_doc_id"] == str(TARGET.id)


# -- U5 / EV-14 -------------------------------------------------------------------------------------
async def test_storage_step_failure_propagates_and_row_not_deleted(
    caplog: pytest.LogCaptureFixture,
) -> None:  # EV-14
    stub = Stub([TARGET], storage_exc=StorageError("disk"))
    caplog.set_level(logging.INFO)
    with pytest.raises(StorageError):
        await stub.service().delete(SCOPE_ADMIN, DocScope.KB, TARGET.id)
    assert not any(e.startswith("row:") for e in stub.events)
    warnings = [r for r in caplog.records if r.getMessage() == "document delete incomplete"]
    assert len(warnings) == 1
    assert warnings[0].__dict__["step"] == "files"
    assert warnings[0].__dict__["error_type"] == "StorageError"


# -- U6 / EV-14 -------------------------------------------------------------------------------------
async def test_row_already_gone_counts_as_done(caplog: pytest.LogCaptureFixture) -> None:  # EV-14
    stub = Stub([OLD, TARGET], row_result=False)
    caplog.set_level(logging.INFO)
    await stub.service().delete(SCOPE_ADMIN, DocScope.KB, TARGET.id)
    done = [r for r in caplog.records if r.getMessage() == "document deleted"]
    assert len(done) == 1
    assert done[0].__dict__["rows"] == 2
    assert done[0].__dict__["vectors_deleted"] == 6
    assert done[0].__dict__["doc_id"] == str(TARGET.id)
    assert "latency_ms" in done[0].__dict__


# -- U8 ---------------------------------------------------------------------------------------------
async def test_row_gone_at_vector_step_counts_as_done(caplog: pytest.LogCaptureFixture) -> None:
    stub = Stub([OLD, TARGET], vec_exc_for={OLD.id: NotFoundError()})
    caplog.set_level(logging.INFO)
    await stub.service().delete(SCOPE_ADMIN, DocScope.KB, TARGET.id)
    assert _short(stub.steps()) == [
        "mark",
        "commit",
        "vec:old",
        "rollback",
        "vec:target",
        "commit",
        f"file:{TARGET.raw_path}",
        "row:target",
        "commit",
    ]
    assert not [r for r in caplog.records if r.getMessage() == "document delete incomplete"]
    done = [r for r in caplog.records if r.getMessage() == "document deleted"]
    assert len(done) == 1 and done[0].__dict__["vectors_deleted"] == 3


# -- U7 / EV-13 -------------------------------------------------------------------------------------
_STANDARD = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "taskName"}
_ALLOWED_EXTRA = {
    "doc_id",
    "row_doc_id",
    "rows",
    "step",
    "error_type",
    "vectors_deleted",
    "latency_ms",
}


async def test_logs_carry_ids_and_counts_only(caplog: pytest.LogCaptureFixture) -> None:  # EV-13
    caplog.set_level(logging.INFO)
    await Stub([OLD, TARGET]).service().delete(SCOPE_ADMIN, DocScope.KB, TARGET.id)
    failing = Stub([TARGET], vec_exc=UpstreamUnavailableError())
    with pytest.raises(UpstreamUnavailableError):
        await failing.service().delete(SCOPE_ADMIN, DocScope.KB, TARGET.id)
    ours = [r for r in caplog.records if r.name == "app.services.document_delete"]
    assert len(ours) >= 4
    keys = (OLD.raw_path, OLD.text_path, TARGET.raw_path)
    for record in ours:
        hay = logging.Formatter().format(record) + repr(vars(record))
        assert not any(k in hay for k in keys if k)
        extras = set(vars(record)) - _STANDARD
        assert extras <= _ALLOWED_EXTRA, extras


# -- L1 / L2 ----------------------------------------------------------------------------------------
def _violations(source: str) -> list[str]:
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
    return found


def test_delete_service_has_no_session_or_index_imports() -> None:
    assert _violations(SERVICE.read_text(encoding="utf-8")) == []


def test_layering_checker_flags_a_violating_source() -> None:  # positive control
    assert _violations("from sqlalchemy.ext.asyncio import AsyncSession\n") == [
        "import sqlalchemy.ext.asyncio"
    ]
