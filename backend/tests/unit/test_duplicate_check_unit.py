"""Duplicate-check helpers without a database (spec 2.4.4)."""

import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.config import get_settings
from app.core.errors import UnprocessableError
from app.core.scope import Scope
from app.models.enums import DocScope, UserRole
from app.repositories.audit_log import AuditLogRepository
from app.repositories.documents import DocumentRepository
from app.services.ingestion import IngestionService, _display_name, suggestion_candidates
from tests.fakes import RecordingAuditLog, RecordingJobRunner, TempDirFileStorage


async def _job(ctx: Any, doc_id: uuid.UUID) -> None:  # sentinel, never run
    return None


@pytest.mark.parametrize(
    ("name", "expected_start"),
    [
        ("Policy.pdf", ["Policy (2).pdf", "Policy (3).pdf", "Policy (4).pdf"]),
        ("Policy (2).pdf", ["Policy (2).pdf", "Policy (3).pdf", "Policy (4).pdf"]),
        ("README", ["README (2)", "README (3)", "README (4)"]),
        (".env", [".env (2)", ".env (3)", ".env (4)"]),
        (
            "a.verylongextensionname",
            [
                "a.verylongextensionname (2)",
                "a.verylongextensionname (3)",
                "a.verylongextensionname (4)",
            ],
        ),
    ],
)
def test_fr_2_4_05_suggestion_candidates(name: str, expected_start: list[str]) -> None:
    assert suggestion_candidates(name, 2, 3) == expected_start


def test_fr_2_4_05_suggestion_candidates_keep_255_limit() -> None:
    name = "x" * 251 + ".pdf"
    assert len(name) == 255
    candidates = suggestion_candidates(name, 2, 3)
    assert all(len(c) <= 255 for c in candidates)
    assert candidates[0].endswith(" (2).pdf")
    assert candidates[2].endswith(" (4).pdf")


class _TakenDocs:
    def __init__(self, taken: set[str] | None = None, everything: bool = False) -> None:
        self.taken = taken or set()
        self.everything = everything
        self.calls = 0

    async def taken_filenames(
        self, scope: Scope, *, doc_scope: DocScope, names: Sequence[str]
    ) -> set[str]:
        self.calls += 1
        return set(names) if self.everything else self.taken & set(names)


def _service(docs: _TakenDocs, tmp_path: Path) -> IngestionService:
    return IngestionService(
        cast(DocumentRepository, docs),
        TempDirFileStorage(tmp_path / "s"),
        RecordingJobRunner(),
        get_settings(),
        ingest_job=_job,
        audit=cast(AuditLogRepository, RecordingAuditLog()),
    )


async def test_fr_2_4_05_suggest_skips_taken_names_and_gives_up_after_cap(tmp_path: Path) -> None:
    scope = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.ADMIN)
    docs = _TakenDocs({"Policy (2).pdf", "Policy (3).pdf"})
    got = await _service(docs, tmp_path)._suggest(scope, DocScope.KB, "Policy.pdf")
    assert got == "Policy (4).pdf"

    everything = _TakenDocs(everything=True)
    got = await _service(everything, tmp_path)._suggest(scope, DocScope.KB, "Policy.pdf")
    assert got is None
    assert everything.calls <= 21


def test_display_name_nfc_and_field_name() -> None:
    nfd = "Café.pdf"
    assert _display_name(nfd) == "Café.pdf"
    assert _display_name("Cafe‍́.pdf") == "Café.pdf"
    with pytest.raises(UnprocessableError) as info:
        _display_name("  ", field="new_filename")
    assert info.value.details["fields"][0]["field"] == "new_filename"
    assert info.value.details["fields"][0]["message"] == "Filename is required."
