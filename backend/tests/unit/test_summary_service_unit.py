"""Spec 4.3.1 plan tests E1-E2, S1-S12 (eval EV-05..EV-07, EV-14, EV-15, EV-16, EV-18, EV-20, EV-21).

Stub repositories and a temp-dir storage, no network and no database.
"""

import logging
import uuid
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.config import Settings
from app.core.errors import (
    DOCUMENT_NOT_READY_MESSAGE,
    DocumentNotReadyError,
    DocumentTooLongError,
    GenerationFailedError,
    NotFoundError,
    UpstreamUnavailableError,
)
from app.core.scope import Scope
from app.core.usage import UsageEvent
from app.ingestion.parsed_document import Block, ParsedDocument
from app.ingestion.text_store import save_extracted_text
from app.models.document import Document
from app.models.enums import UsageKind, UserRole
from app.prompts import summary_v1
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.schemas.documents import SummaryOut
from app.services.summary import SUMMARY_TEMPERATURE, SummaryService
from tests.fakes import FakeLLMProvider, TempDirFileStorage

SCOPE = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
SECRET_TEXT = "SECRET-DOC-TEXT"  # pragma: allowlist secret
SECRET_SUMMARY = "SECRET-SUMMARY"  # pragma: allowlist secret
TOO_LONG = (
    "This document is too long to summarize in this version. You can still ask questions about it."
)
BLOCKS = [
    Block(page=1, section=None, kind="paragraph", text=f"First page. {SECRET_TEXT}"),
    Block(page=2, section=None, kind="paragraph", text="Second page."),
]


class FakeDocuments:
    def __init__(self, doc: Document | None, *, save_result: bool = True) -> None:
        self.doc = doc
        self.save_result = save_result
        self.saves: list[tuple[Any, ...]] = []

    async def get_personal(self, scope: Scope, doc_id: uuid.UUID) -> Document | None:
        return self.doc

    async def save_summary(
        self, scope: Scope, doc_id: uuid.UUID, *, summary: str, prompt_version: str
    ) -> bool:
        self.saves.append((scope, doc_id, summary, prompt_version))
        return self.save_result


class RecordingUsageLog:
    def __init__(self) -> None:
        self.events: list[UsageEvent] = []

    def recorder(self, scope: Scope) -> "RecordingUsageLog":
        return self

    async def record(self, event: UsageEvent) -> None:
        self.events.append(event)


class ExplodingStorage:
    async def open(self, key: str) -> bytes:
        raise AssertionError("storage must not be read")


def _doc(
    *,
    status: str = "ready",
    token_count: int | None = 1000,
    text_path: str | None = "k",
) -> Document:
    return Document(
        id=uuid.uuid4(),
        organization_id=SCOPE.organization_id,
        scope="personal",
        owner_user_id=SCOPE.user_id,
        filename="a.pdf",
        status=status,
        token_count=token_count,
        text_path=text_path,
    )


class Rig:
    def __init__(
        self,
        tmp_path: Path,
        *,
        doc: Document | None,
        save_result: bool = True,
        max_tokens: int = 30000,
        llm: FakeLLMProvider | None = None,
        storage: Any = None,
    ) -> None:
        self.storage = TempDirFileStorage(tmp_path)
        self.documents = FakeDocuments(doc, save_result=save_result)
        self.usage = RecordingUsageLog()
        self.llm = llm or FakeLLMProvider()
        self.doc = doc
        self.service = SummaryService(
            documents=cast(DocumentRepository, self.documents),
            usage_log=cast(UsageLogRepository, self.usage),
            storage=storage or self.storage,
            llm=self.llm,
            max_tokens=max_tokens,
        )

    async def store_text(self) -> None:
        saved = await save_extracted_text(self.storage, ParsedDocument(parser="t", blocks=BLOCKS))
        assert self.doc is not None
        self.doc.text_path = saved.text_path


async def _rig(tmp_path: Path, **kw: Any) -> Rig:
    doc = kw.pop("doc", None) or _doc(**kw.pop("doc_kw", {}))
    rig = Rig(tmp_path, doc=doc, **kw)
    await rig.store_text()
    return rig


def test_error_row_too_long_error() -> None:
    err = DocumentTooLongError()
    assert (err.status_code, err.code, err.message) == (422, "document_too_long", TOO_LONG)


def test_d3_generation_failed_error() -> None:
    err = GenerationFailedError()
    assert (err.status_code, err.code) == (502, "generation_failed")
    assert err.message == "Couldn't generate a summary, please try again."
    assert err.commit_on_error is True
    assert GenerationFailedError("x").message == "x"


async def test_fr_4_3_01_generates_saves_returns(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    rig.llm.script("  ## Summary\n- point (p. 1)\n")
    out = await rig.service.summarize(SCOPE, rig.doc.id)  # type: ignore[union-attr]
    stripped = "## Summary\n- point (p. 1)"
    assert out == SummaryOut(summary=stripped, cached=False, prompt_version="summary-v1")
    assert len(rig.llm.calls) == 1
    call = rig.llm.calls[0]
    expected = summary_v1.render(BLOCKS)
    assert (call.method, call.kind, call.temperature) == ("generate", UsageKind.SUMMARY, 0.2)
    assert (call.system, call.user) == (expected.system, expected.user)
    assert rig.documents.saves == [(SCOPE, rig.doc.id, stripped, "summary-v1")]  # type: ignore[union-attr]
    assert [e.kind for e in rig.usage.events] == [UsageKind.SUMMARY]


async def test_ev_18_temperature_is_explicit(tmp_path: Path) -> None:
    rig = await _rig(tmp_path, llm=FakeLLMProvider(temperature=0.9))
    await rig.service.summarize(SCOPE, rig.doc.id)  # type: ignore[union-attr]
    assert SUMMARY_TEMPERATURE == 0.2
    assert [c.temperature for c in rig.llm.calls] == [0.2]


async def test_fr_4_3_02_too_long_no_model_call(tmp_path: Path) -> None:
    doc = _doc(token_count=30001)
    rig = Rig(tmp_path, doc=doc, storage=ExplodingStorage())
    with pytest.raises(DocumentTooLongError):
        await rig.service.summarize(SCOPE, doc.id)
    assert rig.llm.calls == []
    assert rig.documents.saves == []
    assert rig.usage.events == []


async def test_fr_4_3_02_limit_is_inclusive(tmp_path: Path) -> None:
    rig = await _rig(tmp_path, doc_kw={"token_count": 30000})
    await rig.service.summarize(SCOPE, rig.doc.id)  # type: ignore[union-attr]
    assert len(rig.llm.calls) == 1


async def test_constraint_limit_from_config(tmp_path: Path) -> None:
    settings = Settings(summary_max_tokens=100)
    for count, calls in ((101, 0), (100, 1)):
        rig = await _rig(tmp_path / str(count), doc_kw={"token_count": count})
        service = SummaryService.from_settings(
            settings,
            documents=cast(DocumentRepository, rig.documents),
            usage_log=cast(UsageLogRepository, rig.usage),
            storage=rig.storage,
            llm=rig.llm,
        )
        if calls == 0:
            with pytest.raises(DocumentTooLongError):
                await service.summarize(SCOPE, rig.doc.id)  # type: ignore[union-attr]
        else:
            await service.summarize(SCOPE, rig.doc.id)  # type: ignore[union-attr]
        assert len(rig.llm.calls) == calls


async def test_behaviour_1_missing_or_foreign_is_404(tmp_path: Path) -> None:
    rig = Rig(tmp_path, doc=None)
    with pytest.raises(NotFoundError) as exc:
        await rig.service.summarize(SCOPE, uuid.uuid4())
    assert (exc.value.status_code, exc.value.code) == (404, "not_found")
    assert rig.llm.calls == [] and rig.documents.saves == []


@pytest.mark.parametrize("status", ["pending", "processing", "failed", "superseded"])
async def test_error_row_not_ready_409(tmp_path: Path, status: str) -> None:
    doc = _doc(status=status, token_count=99999)  # above the limit: status is checked first
    rig = Rig(tmp_path, doc=doc)
    with pytest.raises(DocumentNotReadyError) as exc:
        await rig.service.summarize(SCOPE, doc.id)
    assert (exc.value.status_code, exc.value.code) == (409, "document_not_ready")
    assert exc.value.message == DOCUMENT_NOT_READY_MESSAGE
    assert rig.llm.calls == []


async def test_deleting_is_404(tmp_path: Path) -> None:
    doc = _doc(status="deleting")
    rig = Rig(tmp_path, doc=doc)
    with pytest.raises(NotFoundError):
        await rig.service.summarize(SCOPE, doc.id)
    assert rig.llm.calls == []


@pytest.mark.parametrize("reply", ["", "   \n\t"])
async def test_edge_empty_summary_is_failure_nothing_cached(tmp_path: Path, reply: str) -> None:
    rig = await _rig(tmp_path)
    rig.llm.script(reply)
    with pytest.raises(GenerationFailedError) as exc:
        await rig.service.summarize(SCOPE, rig.doc.id)  # type: ignore[union-attr]
    assert (exc.value.status_code, exc.value.code) == (502, "generation_failed")
    assert rig.documents.saves == []
    assert len(rig.llm.calls) == 1


async def test_error_row_upstream_down(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    rig.llm.script(UpstreamUnavailableError())
    with pytest.raises(UpstreamUnavailableError) as exc:
        await rig.service.summarize(SCOPE, rig.doc.id)  # type: ignore[union-attr]
    assert (exc.value.status_code, exc.value.code) == (503, "upstream_unavailable")
    assert exc.value.message == "The assistant is temporarily unavailable, please try again."
    assert rig.documents.saves == [] and rig.usage.events == []


async def test_save_not_applied_still_returns_uncached(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = await _rig(tmp_path, save_result=False)
    rig.llm.script("A summary.")
    with caplog.at_level(logging.INFO):
        out = await rig.service.summarize(SCOPE, rig.doc.id)  # type: ignore[union-attr]
    assert out == SummaryOut(summary="A summary.", cached=False, prompt_version="summary-v1")
    assert [r for r in caplog.records if getattr(r, "saved", None) is False]


@pytest.mark.parametrize("field", ["token_count", "text_path"])
async def test_broken_ready_row_never_skips_the_check(tmp_path: Path, field: str) -> None:
    doc = _doc(token_count=None) if field == "token_count" else _doc(text_path=None)
    rig = Rig(tmp_path, doc=doc)
    with pytest.raises(RuntimeError):
        await rig.service.summarize(SCOPE, doc.id)
    assert rig.llm.calls == [] and rig.documents.saves == []


async def test_logs_carry_no_text(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        ok = await _rig(tmp_path / "ok")
        ok.llm.script(SECRET_SUMMARY)
        await ok.service.summarize(SCOPE, ok.doc.id)  # type: ignore[union-attr]
        long = Rig(tmp_path / "long", doc=_doc(token_count=30001), storage=ExplodingStorage())
        with pytest.raises(DocumentTooLongError):
            await long.service.summarize(SCOPE, long.doc.id)  # type: ignore[union-attr]
        empty = await _rig(tmp_path / "empty")
        empty.llm.script("  ")
        with pytest.raises(GenerationFailedError):
            await empty.service.summarize(SCOPE, empty.doc.id)  # type: ignore[union-attr]
    assert caplog.records
    for record in caplog.records:
        blob = record.getMessage() + " " + " ".join(str(v) for v in record.__dict__.values())
        assert SECRET_TEXT not in blob and SECRET_SUMMARY not in blob
    success = [r for r in caplog.records if getattr(r, "outcome", None) == "generated"]
    assert len(success) == 1
    for key in ("outcome", "token_count", "prompt_version", "saved"):
        assert hasattr(success[0], key)
