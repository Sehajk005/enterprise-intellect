"""Spec 4.3.2 plan tests KE1, KS1-KS13 (eval EV-06, EV-08..EV-11, EV-19, EV-21, EV-22, EV-25)."""

import json
import logging
import uuid
from pathlib import Path
from typing import Any, cast

import pytest

from app.core.errors import (
    DOCUMENT_NOT_READY_MESSAGE,
    KEY_POINTS_GENERATION_FAILED_MESSAGE,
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
from app.prompts import keypoints_v1
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.schemas.documents import KeyPoint, KeyPointsOut
from app.services.summary import KEY_POINTS_TEMPERATURE, SummaryService
from tests.fakes import FakeLLMProvider, TempDirFileStorage

SCOPE = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
SECRET_TEXT = "SECRET-DOC-TEXT"  # pragma: allowlist secret
SECRET_POINT = "SECRET-POINT"  # pragma: allowlist secret
SECRET_BAD = "SECRET-BAD"  # pragma: allowlist secret
MSG = "Couldn't generate key points, please try again."
BLOCKS = [
    Block(page=1, section=None, kind="paragraph", text=f"First page. {SECRET_TEXT}"),
    Block(page=2, section=None, kind="paragraph", text="Second page."),
]
SECTION_BLOCKS = [
    Block(page=None, section="Scope", kind="paragraph", text="Some scope text."),
    Block(page=None, section="Pay", kind="paragraph", text="Some pay text."),
]


def _reply(*pages: int | None, section: str | None = None) -> str:
    pts = [{"point": f"P{i}", "page": p, "section": section} for i, p in enumerate(pages)]
    return json.dumps({"points": pts})


VALID = _reply(1, 2)


class FakeDocuments:
    def __init__(self, doc: Document | None, *, save_result: bool = True) -> None:
        self.doc = doc
        self.save_result = save_result
        self.saves: list[tuple[Any, ...]] = []

    async def get_personal(self, scope: Scope, doc_id: uuid.UUID) -> Document | None:
        return self.doc

    async def save_summary(self, *a: Any, **k: Any) -> bool:
        raise AssertionError("save_summary must not be called")

    async def save_key_points(
        self,
        scope: Scope,
        doc_id: uuid.UUID,
        *,
        key_points: dict[str, Any],
        prompt_version: str,
    ) -> bool:
        self.saves.append((scope, doc_id, key_points, prompt_version))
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
    page_count: int | None = 2,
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
        page_count=page_count,
    )


class Rig:
    def __init__(
        self,
        tmp_path: Path,
        *,
        doc: Document | None,
        save_result: bool = True,
        max_tokens: int = 30000,
        storage: Any = None,
        blocks: list[Block] | None = None,
    ) -> None:
        self.storage = TempDirFileStorage(tmp_path)
        self.documents = FakeDocuments(doc, save_result=save_result)
        self.usage = RecordingUsageLog()
        self.llm = FakeLLMProvider(temperature=0.9)
        self.doc = doc
        self.blocks = blocks or BLOCKS
        self.service = SummaryService(
            documents=cast(DocumentRepository, self.documents),
            usage_log=cast(UsageLogRepository, self.usage),
            storage=storage or self.storage,
            llm=self.llm,
            max_tokens=max_tokens,
        )

    async def store_text(self) -> None:
        saved = await save_extracted_text(
            self.storage, ParsedDocument(parser="t", blocks=self.blocks)
        )
        assert self.doc is not None
        self.doc.text_path = saved.text_path

    @property
    def doc_id(self) -> uuid.UUID:
        assert self.doc is not None
        return self.doc.id


async def _rig(tmp_path: Path, **kw: Any) -> Rig:
    doc = kw.pop("doc", None) or _doc(**kw.pop("doc_kw", {}))
    rig = Rig(tmp_path, doc=doc, **kw)
    await rig.store_text()
    return rig


def test_error_row_invalid_json_twice_message() -> None:
    err = GenerationFailedError(KEY_POINTS_GENERATION_FAILED_MESSAGE)
    assert (err.status_code, err.code) == (502, "generation_failed")
    assert err.message == MSG
    assert err.commit_on_error is True


async def test_ac_4_3_02_valid_json_points_with_pages(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    rig.llm.script(VALID)
    out = await rig.service.key_points(SCOPE, rig.doc_id)
    pts = [KeyPoint(point="P0", page=1, section=None), KeyPoint(point="P1", page=2, section=None)]
    assert out == KeyPointsOut(points=pts, cached=False, prompt_version="keypoints-v1")
    assert len(rig.llm.calls) == 1
    c = rig.llm.calls[0]
    exp = keypoints_v1.render(BLOCKS)
    assert (c.method, c.kind, c.temperature) == ("generate", UsageKind.KEY_POINTS, 0.2)
    assert KEY_POINTS_TEMPERATURE == 0.2
    assert (c.system, c.user) == (exp.system, exp.user)
    assert rig.documents.saves == [
        (
            SCOPE,
            rig.doc_id,
            {"prompt_version": "keypoints-v1", "points": [p.model_dump() for p in pts]},
            "keypoints-v1",
        )
    ]
    assert [e.kind for e in rig.usage.events] == [UsageKind.KEY_POINTS]


async def test_ac_4_3_02_invalid_then_valid_succeeds_after_one_retry(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = await _rig(tmp_path)
    rig.llm.script("Here are the points: ...", VALID)
    with caplog.at_level(logging.INFO):
        out = await rig.service.key_points(SCOPE, rig.doc_id)
    assert [p.page for p in out.points] == [1, 2] and out.cached is False
    assert len(rig.llm.calls) == 2
    a, b = rig.llm.calls
    assert (a.system, a.user, a.temperature) == (b.system, b.user, b.temperature)
    assert b.temperature == 0.2
    assert len(rig.usage.events) == 2
    assert all(e.kind == UsageKind.KEY_POINTS for e in rig.usage.events)
    assert len(rig.documents.saves) == 1
    invalid = [r for r in caplog.records if getattr(r, "outcome", None) == "invalid"]
    assert len(invalid) == 1 and invalid[0].attempt == 1  # type: ignore[attr-defined]
    ok = [r for r in caplog.records if getattr(r, "outcome", None) == "generated"]
    assert len(ok) == 1 and ok[0].attempts == 2  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "second",
    ["nope", '{"points": []}', '```json\n{"points":[{"page":1}]}\n```'],
)
async def test_ac_4_3_02_invalid_twice_friendly_error_nothing_cached(
    tmp_path: Path, second: str
) -> None:
    rig = await _rig(tmp_path)
    rig.llm.script("not json", second, VALID)
    with pytest.raises(GenerationFailedError) as exc:
        await rig.service.key_points(SCOPE, rig.doc_id)
    assert (exc.value.status_code, exc.value.code, exc.value.message) == (
        502,
        "generation_failed",
        MSG,
    )
    assert len(rig.llm.calls) == 2
    assert rig.documents.saves == []
    assert len(rig.usage.events) == 2


async def test_edge_page_outside_range_is_null(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = await _rig(tmp_path, doc_kw={"page_count": 4})
    rig.llm.script(_reply(0, -1, 5, 4, 1, None))
    with caplog.at_level(logging.INFO):
        out = await rig.service.key_points(SCOPE, rig.doc_id)
    want = [None, None, None, 4, 1, None]
    assert [p.page for p in out.points] == want
    saved = rig.documents.saves[0][2]["points"]
    assert [p["page"] for p in saved] == want
    ok = [r for r in caplog.records if getattr(r, "outcome", None) == "generated"]
    assert ok[0].pages_cleared == 3  # type: ignore[attr-defined]


async def test_edge_txt_docx_section_only(tmp_path: Path) -> None:
    rig = await _rig(tmp_path, doc_kw={"page_count": None}, blocks=SECTION_BLOCKS)
    rig.llm.script('{"points":[{"point":"A","page":2,"section":"Scope"}]}')
    out = await rig.service.key_points(SCOPE, rig.doc_id)
    assert [(p.point, p.page, p.section) for p in out.points] == [("A", None, "Scope")]
    assert "[Page" not in rig.llm.calls[0].user


async def test_behaviour_2_too_long_no_model_call(tmp_path: Path) -> None:
    doc = _doc(token_count=30001)
    rig = Rig(tmp_path, doc=doc, storage=ExplodingStorage())
    with pytest.raises(DocumentTooLongError) as exc:
        await rig.service.key_points(SCOPE, doc.id)
    assert (exc.value.status_code, exc.value.code) == (422, "document_too_long")
    assert rig.llm.calls == [] and rig.documents.saves == []
    ok = await _rig(tmp_path / "ok", doc_kw={"token_count": 30000})
    ok.llm.script(VALID)
    await ok.service.key_points(SCOPE, ok.doc_id)
    assert len(ok.llm.calls) == 1


@pytest.mark.parametrize("case", ["none", "deleting"])
async def test_behaviour_1_missing_or_deleting_is_404(tmp_path: Path, case: str) -> None:
    doc = None if case == "none" else _doc(status="deleting")
    rig = Rig(tmp_path, doc=doc)
    with pytest.raises(NotFoundError):
        await rig.service.key_points(SCOPE, doc.id if doc else uuid.uuid4())
    assert rig.llm.calls == [] and rig.documents.saves == []


@pytest.mark.parametrize("status", ["pending", "processing", "failed", "superseded"])
async def test_error_row_not_ready_409(tmp_path: Path, status: str) -> None:
    doc = _doc(status=status, token_count=99999)
    rig = Rig(tmp_path, doc=doc)
    with pytest.raises(DocumentNotReadyError) as exc:
        await rig.service.key_points(SCOPE, doc.id)
    assert (exc.value.status_code, exc.value.code) == (409, "document_not_ready")
    assert exc.value.message == DOCUMENT_NOT_READY_MESSAGE
    assert rig.llm.calls == []


async def test_error_row_upstream_down_first_attempt(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    rig.llm.script(UpstreamUnavailableError())
    with pytest.raises(UpstreamUnavailableError) as exc:
        await rig.service.key_points(SCOPE, rig.doc_id)
    assert (exc.value.status_code, exc.value.code) == (503, "upstream_unavailable")
    assert exc.value.message == "The assistant is temporarily unavailable, please try again."
    assert len(rig.llm.calls) == 1
    assert rig.documents.saves == [] and rig.usage.events == []


async def test_upstream_down_on_retry_propagates(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    rig.llm.script("bad", UpstreamUnavailableError())
    with pytest.raises(UpstreamUnavailableError):
        await rig.service.key_points(SCOPE, rig.doc_id)
    assert len(rig.llm.calls) == 2
    assert rig.documents.saves == []
    assert len(rig.usage.events) == 1


async def test_save_not_applied_still_returns_uncached(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = await _rig(tmp_path, save_result=False)
    rig.llm.script(VALID)
    with caplog.at_level(logging.INFO):
        out = await rig.service.key_points(SCOPE, rig.doc_id)
    assert out.cached is False and len(out.points) == 2
    assert [r for r in caplog.records if getattr(r, "saved", None) is False]


@pytest.mark.parametrize("field", ["token_count", "text_path"])
async def test_broken_ready_row_never_skips_the_check(tmp_path: Path, field: str) -> None:
    doc = _doc(token_count=None) if field == "token_count" else _doc(text_path=None)
    rig = Rig(tmp_path, doc=doc)
    with pytest.raises(RuntimeError):
        await rig.service.key_points(SCOPE, doc.id)
    assert rig.llm.calls == [] and rig.documents.saves == []


async def test_logs_carry_no_text(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    good = json.dumps({"points": [{"point": SECRET_POINT, "page": 1, "section": None}]})
    with caplog.at_level(logging.INFO):
        a = await _rig(tmp_path / "a")
        a.llm.script(good)
        await a.service.key_points(SCOPE, a.doc_id)
        b = await _rig(tmp_path / "b")
        b.llm.script(SECRET_BAD, good)
        await b.service.key_points(SCOPE, b.doc_id)
        c = await _rig(tmp_path / "c")
        c.llm.script(SECRET_BAD, SECRET_BAD)
        with pytest.raises(GenerationFailedError):
            await c.service.key_points(SCOPE, c.doc_id)
        d = Rig(tmp_path / "d", doc=_doc(token_count=30001), storage=ExplodingStorage())
        with pytest.raises(DocumentTooLongError):
            await d.service.key_points(SCOPE, d.doc_id)
    assert caplog.records
    for r in caplog.records:
        blob = r.getMessage() + " " + " ".join(str(v) for v in r.__dict__.values())
        for secret in (SECRET_TEXT, SECRET_POINT, SECRET_BAD):
            assert secret not in blob
    ok = [r for r in caplog.records if getattr(r, "outcome", None) == "generated"]
    assert len(ok) == 2
    for key in ("outcome", "attempts", "point_count", "pages_cleared", "prompt_version", "saved"):
        assert hasattr(ok[0], key)
