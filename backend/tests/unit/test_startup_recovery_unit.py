"""StartupRecoveryService with stub units, no database (spec 2.4.9, plan U1-U8, L1-L2).

Stub units record events in order: ``open``, each repository call, ``commit`` or ``rollback``.
Eval cases: EV-04 (U1, U2), EV-05 (U4, U5), EV-08 (U6), EV-10 (U7), EV-12 (U3, U8, L1, L2).
"""

import ast
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.errors import NotFoundError, UpstreamUnavailableError
from app.core.scope import Scope
from app.models.enums import DocScope, DocStatus, UserRole
from app.providers.storage import StorageError
from app.repositories.documents import InterruptedDocument
from app.services.document_delete import DeletionRepositories
from app.services.startup_recovery import (
    INTERRUPTED_MESSAGE,
    RecoveryReport,
    StartupRecoveryService,
)

APP = Path(__file__).resolve().parents[2] / "app"
SERVICE = APP / "services" / "startup_recovery.py"
FORBIDDEN_IMPORTS = (
    "sqlalchemy",
    "pinecone",
    "app.providers.pinecone_vectors",
    "app.providers.vectors",
)

ORG_A, ORG_B = uuid.uuid4(), uuid.uuid4()
ADMIN, USER_U, USER_B = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
MARKER_NAME = "Secret_Name_Marker.txt"
MARKER_TEXT = "Zebra quartz policy marker 7731."


def _row(
    status: DocStatus, doc_scope: DocScope, org: uuid.UUID, user: uuid.UUID, role: UserRole
) -> InterruptedDocument:
    return InterruptedDocument(uuid.uuid4(), status, doc_scope, org, user, role)


P = _row(DocStatus.PENDING, DocScope.KB, ORG_A, ADMIN, UserRole.ADMIN)
Q = _row(DocStatus.PROCESSING, DocScope.PERSONAL, ORG_A, USER_U, UserRole.USER)
D1 = _row(DocStatus.DELETING, DocScope.KB, ORG_A, ADMIN, UserRole.ADMIN)
D2 = _row(DocStatus.DELETING, DocScope.PERSONAL, ORG_B, USER_B, UserRole.USER)


def scope_of(row: InterruptedDocument) -> Scope:
    return Scope(row.organization_id, row.user_id, row.role)


class _Docs:
    def __init__(self, stub: "Stub") -> None:
        self._stub = stub

    async def list_interrupted(self) -> list[InterruptedDocument]:
        self._stub.events.append("list")
        return list(self._stub.rows)

    async def mark_interrupted(
        self, scope: Scope, doc_id: uuid.UUID, *, error_message: str
    ) -> bool:
        self._stub.events.append(("mark", scope, doc_id, error_message))
        return self._stub.mark_result


class _Vecs:
    def __init__(self, stub: "Stub") -> None:
        self._stub = stub

    async def delete_document(self, scope: Scope, doc_id: uuid.UUID) -> int:
        self._stub.events.append(("vec", scope, doc_id))
        exc = self._stub.vec_exc_for.get(doc_id)
        if exc is not None:
            raise exc
        return 3


class Stub:
    def __init__(
        self,
        rows: list[InterruptedDocument],
        *,
        mark_result: bool = True,
        vec_exc_for: dict[uuid.UUID, BaseException] | None = None,
        open_exc: BaseException | None = None,
    ) -> None:
        self.rows = rows
        self.mark_result = mark_result
        self.vec_exc_for = vec_exc_for or {}
        self.open_exc = open_exc
        self.events: list[Any] = []
        self.opened = 0

    @asynccontextmanager
    async def units(self) -> AsyncIterator[DeletionRepositories]:
        self.opened += 1
        if self.open_exc is not None:
            raise self.open_exc
        self.events.append("open")
        repos = DeletionRepositories(
            documents=cast(Any, _Docs(self)),
            vectors=cast(Any, _Vecs(self)),
            audit=cast(Any, object()),
        )
        try:
            yield repos
        except BaseException:
            self.events.append("rollback")
            raise
        self.events.append("commit")


class StubDeletion:
    def __init__(self, exc_for: dict[uuid.UUID, BaseException] | None = None) -> None:
        self.exc_for = exc_for or {}
        self.calls: list[tuple[Scope, DocScope, uuid.UUID]] = []

    async def delete(self, scope: Scope, doc_scope: DocScope, doc_id: uuid.UUID) -> None:
        self.calls.append((scope, doc_scope, doc_id))
        exc = self.exc_for.get(doc_id)
        if exc is not None:
            raise exc


def service(stub: Stub, deletion: StubDeletion | None = None) -> StartupRecoveryService:
    return StartupRecoveryService(stub.units, cast(Any, deletion or StubDeletion()))


def _unit_events(stub: Stub) -> list[list[Any]]:
    """The events grouped per unit (open ... commit/rollback), the listing unit first."""
    units: list[list[Any]] = []
    for event in stub.events:
        if event == "open":
            units.append([])
        else:
            units[-1].append(event)
    return units


def _records(caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == message]


# -- U1 / EV-04 ---------------------------------------------------------------------------------
async def test_FR_2_4_11_in_flight_rows_marked_failed_with_vector_delete_in_one_unit() -> None:
    stub = Stub([P, Q])
    report = await service(stub).run()
    units = _unit_events(stub)
    assert units[0] == ["list", "commit"]
    assert units[1:] == [
        [("mark", scope_of(P), P.id, INTERRUPTED_MESSAGE), ("vec", scope_of(P), P.id), "commit"],
        [("mark", scope_of(Q), Q.id, INTERRUPTED_MESSAGE), ("vec", scope_of(Q), Q.id), "commit"],
    ]
    assert report.marked_failed == 2 and report.errors == 0


# -- U2 / EV-04 ---------------------------------------------------------------------------------
async def test_vector_delete_failure_rolls_back_and_next_row_still_recovered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = Stub([P, Q], vec_exc_for={P.id: UpstreamUnavailableError()})
    caplog.set_level(logging.INFO)
    report = await service(stub).run()
    units = _unit_events(stub)
    assert units[1][-1] == "rollback" and "commit" not in units[1]
    assert units[2][-1] == "commit"
    assert report.errors == 1 and report.marked_failed == 1
    warnings = _records(caplog, "startup recovery item failed")
    assert len(warnings) == 1
    rec = warnings[0]
    assert rec.levelno == logging.WARNING
    assert rec.__dict__["doc_id"] == str(P.id)
    assert rec.__dict__["action"] == "mark_failed"
    assert rec.__dict__["error_type"] == "UpstreamUnavailableError"


# -- U3 / EV-12 ---------------------------------------------------------------------------------
async def test_row_no_longer_in_flight_is_skipped_without_vector_call(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = Stub([P], mark_result=False)
    caplog.set_level(logging.INFO)
    report = await service(stub).run()
    assert not any(isinstance(e, tuple) and e[0] == "vec" for e in stub.events)
    assert report.skipped == 1 and report.marked_failed == 0
    skipped = _records(caplog, "interrupted document skipped")
    assert len(skipped) == 1 and skipped[0].__dict__["reason"] == "not_in_flight"


# -- U4 / EV-05 ---------------------------------------------------------------------------------
async def test_FR_2_4_11_deleting_rows_resume_through_deletion_service() -> None:
    stub = Stub([D1, D2])
    deletion = StubDeletion()
    report = await service(stub, deletion).run()
    assert deletion.calls == [
        (Scope(ORG_A, ADMIN, UserRole.ADMIN), DocScope.KB, D1.id),
        (Scope(ORG_B, USER_B, UserRole.USER), DocScope.PERSONAL, D2.id),
    ]
    assert not any(isinstance(e, tuple) and e[0] == "mark" for e in stub.events)
    assert report.deletes_resumed == 2


# -- U5 / EV-05 ---------------------------------------------------------------------------------
async def test_resume_delete_not_found_is_done_and_other_errors_are_isolated(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = Stub([D1, D2])
    deletion = StubDeletion({D1.id: NotFoundError(), D2.id: StorageError("boom")})
    caplog.set_level(logging.INFO)
    report = await service(stub, deletion).run()
    assert report.already_gone == 1 and report.errors == 1 and report.deletes_resumed == 0
    assert not [
        r
        for r in caplog.records
        if r.__dict__.get("doc_id") == str(D1.id) and r.levelno >= logging.WARNING
    ]
    warnings = _records(caplog, "startup recovery item failed")
    assert len(warnings) == 1
    assert warnings[0].__dict__["action"] == "resume_delete"
    assert warnings[0].__dict__["error_type"] == "StorageError"


async def test_older_deleting_version_not_resumed_alone_when_newest_delete_fails() -> None:
    group = uuid.uuid4()
    v2 = InterruptedDocument(
        uuid.uuid4(), DocStatus.DELETING, DocScope.KB, ORG_A, ADMIN, UserRole.ADMIN, group, 2
    )
    v1 = InterruptedDocument(
        uuid.uuid4(), DocStatus.DELETING, DocScope.KB, ORG_A, USER_U, UserRole.USER, group, 1
    )
    deletion = StubDeletion({v2.id: StorageError("boom")})
    report = await service(Stub([v2, v1]), deletion).run()
    assert [c[2] for c in deletion.calls] == [v2.id]
    assert report.errors == 1


# -- U6 / EV-08 ---------------------------------------------------------------------------------
async def test_listing_failure_skips_recovery_without_raising(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = Stub([P], open_exc=OSError("connection refused"))
    caplog.set_level(logging.INFO)
    report = await service(stub).run()
    assert report == RecoveryReport(listing_failed=True)
    assert stub.opened == 1
    warnings = _records(caplog, "startup recovery skipped")
    assert len(warnings) == 1 and warnings[0].levelno == logging.WARNING
    assert warnings[0].__dict__["error_type"] == "OSError"


# -- U7 / EV-10 ---------------------------------------------------------------------------------
async def test_logs_carry_ids_and_counts_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    stub = Stub(
        [P, Q, D1, D2],
        vec_exc_for={Q.id: UpstreamUnavailableError(f"{MARKER_NAME} {MARKER_TEXT}")},
    )
    deletion = StubDeletion(
        {D1.id: NotFoundError(), D2.id: StorageError(f"{MARKER_NAME} {MARKER_TEXT}")}
    )
    await service(stub, deletion).run()
    stub2 = Stub([P], mark_result=False)
    await service(stub2).run()
    allowed = {
        "doc_id", "action", "error_type", "reason", "previous_status", "vectors_deleted",
        "in_flight", "deleting", "marked_failed", "deletes_resumed", "already_gone",
        "skipped", "errors", "latency_ms",
    }  # fmt: skip
    standard = set(logging.LogRecord("x", logging.INFO, "", 0, "", None, None).__dict__) | {
        "message", "asctime", "_ei_request_id", "request_id",
    }  # fmt: skip
    assert caplog.records
    for rec in caplog.records:
        hay = logging.Formatter().format(rec) + repr(vars(rec))
        assert MARKER_NAME not in hay and MARKER_TEXT not in hay
        assert "Zebra" not in hay
        assert set(rec.__dict__) - standard <= allowed, set(rec.__dict__) - standard - allowed


# -- U8 / EV-12 ---------------------------------------------------------------------------------
def test_interrupted_message_is_the_spec_text() -> None:
    assert INTERRUPTED_MESSAGE == "Processing was interrupted. Retry to try again."


# -- L1 / EV-12 ---------------------------------------------------------------------------------
def _forbidden_imports(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        found += [
            n for n in names if any(n == f or n.startswith(f + ".") for f in FORBIDDEN_IMPORTS)
        ]
    return found


def test_recovery_service_has_no_session_or_index_imports() -> None:
    assert _forbidden_imports("from sqlalchemy.ext.asyncio import AsyncSession\n") == [
        "sqlalchemy.ext.asyncio"
    ]  # positive control
    assert _forbidden_imports(SERVICE.read_text(encoding="utf-8")) == []


# -- L2 / EV-12 ---------------------------------------------------------------------------------
def test_list_interrupted_is_used_only_by_startup_recovery() -> None:
    users = sorted(
        p.relative_to(APP).as_posix()
        for p in APP.rglob("*.py")
        if "list_interrupted" in p.read_text(encoding="utf-8")
    )
    assert users == ["repositories/documents.py", "services/startup_recovery.py"]
