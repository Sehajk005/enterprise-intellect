"""Spec 4.3.3 plan tests CU1-CU14 (eval EV-01, 02, 05, 06, 09-12, 18, 19, 21, 23, 24, 27, 28)."""

import json
import logging
import uuid
from pathlib import Path
from typing import Any, cast

import pytest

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
from app.prompts import keypoints_v1, summary_v1
from app.repositories.documents import DocumentRepository
from app.repositories.usage_log import UsageLogRepository
from app.schemas.documents import KeyPoint, KeyPointsOut, SummaryOut
from app.services.summary import SummaryService
from tests.fakes import FakeLLMProvider, TempDirFileStorage

SCOPE = Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)
TOO_LONG = (
    "This document is too long to summarize in this version. You can still ask questions about it."
)
DOWN = "The assistant is temporarily unavailable, please try again."
SUM_FAILED = "Couldn't generate a summary, please try again."
KP_FAILED = "Couldn't generate key points, please try again."
STORED_PTS: list[dict[str, Any]] = [
    {"point": "Final report due 30 September 2026", "page": 2, "section": None},
    {"point": "Budget INR 3,850,000", "page": 3, "section": None},
]
STORED_KP: dict[str, Any] = {"prompt_version": "keypoints-v1", "points": STORED_PTS}
NEW_PTS = [{"point": "P0", "page": 1, "section": None}, {"point": "P1", "page": 2, "section": None}]
VALID = json.dumps({"points": NEW_PTS})
BLOCKS = [
    Block(page=1, section=None, kind="paragraph", text="First page."),
    Block(page=2, section=None, kind="paragraph", text="Second page."),
]


class FakeDocuments:
    def __init__(self, doc: Document | None) -> None:
        self.doc = doc
        self.summary_saves: list[tuple[Any, ...]] = []
        self.kp_saves: list[tuple[Any, ...]] = []

    async def get_personal(self, scope: Scope, doc_id: uuid.UUID) -> Document | None:
        return self.doc

    async def save_summary(
        self, scope: Scope, doc_id: uuid.UUID, *, summary: str, prompt_version: str
    ) -> bool:
        self.summary_saves.append((summary, prompt_version))
        return True

    async def save_key_points(
        self, scope: Scope, doc_id: uuid.UUID, *, key_points: dict[str, Any], prompt_version: str
    ) -> bool:
        self.kp_saves.append((key_points, prompt_version))
        return True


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
    summary: str | None = None,
    summary_version: str | None = None,
    key_points: Any = None,
    kp_version: str | None = None,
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
        page_count=4,
        summary=summary,
        summary_prompt_version=summary_version,
        key_points=key_points,
        key_points_prompt_version=kp_version,
    )


def _cached(**over: Any) -> Document:
    kw: dict[str, Any] = {
        "summary": "Cached summary.",
        "summary_version": "summary-v1",
        "key_points": STORED_KP,
        "kp_version": "keypoints-v1",
    }
    kw.update(over)
    return _doc(**kw)


class Rig:
    def __init__(self, tmp_path: Path, doc: Document | None, *, storage: Any = None) -> None:
        self.storage = TempDirFileStorage(tmp_path)
        self.documents = FakeDocuments(doc)
        self.usage = RecordingUsageLog()
        self.llm = FakeLLMProvider(temperature=0.9)
        self.doc = doc
        self.service = SummaryService(
            documents=cast(DocumentRepository, self.documents),
            usage_log=cast(UsageLogRepository, self.usage),
            storage=storage or self.storage,
            llm=self.llm,
            max_tokens=30000,
        )

    async def store_text(self) -> None:
        saved = await save_extracted_text(self.storage, ParsedDocument(parser="t", blocks=BLOCKS))
        assert self.doc is not None
        self.doc.text_path = saved.text_path

    @property
    def doc_id(self) -> uuid.UUID:
        assert self.doc is not None
        return self.doc.id


async def _rig(tmp_path: Path, doc: Document) -> Rig:
    rig = Rig(tmp_path, doc)
    await rig.store_text()
    return rig


def _exploding(tmp_path: Path, doc: Document) -> Rig:
    return Rig(tmp_path, doc, storage=ExplodingStorage())


def _pts() -> list[KeyPoint]:
    return [KeyPoint(**p) for p in STORED_PTS]


# CU1 (EV-01)
async def test_ac_4_3_03_summary_cache_hit_no_model_call(tmp_path: Path) -> None:
    rig = _exploding(tmp_path, _cached())
    out = await rig.service.summarize(SCOPE, rig.doc_id)
    assert out == SummaryOut(summary="Cached summary.", cached=True, prompt_version="summary-v1")
    assert rig.llm.calls == [] and rig.usage.events == [] and rig.documents.summary_saves == []


# CU2 (EV-05)
async def test_ac_4_3_03_summary_regenerate_calls_llm(tmp_path: Path) -> None:
    rig = await _rig(tmp_path, _cached())
    rig.llm.script("Fresh summary.")
    out = await rig.service.summarize(SCOPE, rig.doc_id, regenerate=True)
    assert out == SummaryOut(summary="Fresh summary.", cached=False, prompt_version="summary-v1")
    assert len(rig.llm.calls) == 1
    c = rig.llm.calls[0]
    assert (c.method, c.kind, c.temperature) == ("generate", UsageKind.SUMMARY, 0.2)
    assert rig.documents.summary_saves == [("Fresh summary.", "summary-v1")]
    assert len(rig.usage.events) == 1


# CU3 (EV-09)
@pytest.mark.parametrize("stored", ["summary-v0", None])
async def test_edge_summary_stale_version_is_a_miss(tmp_path: Path, stored: str | None) -> None:
    rig = await _rig(tmp_path, _doc(summary="Old.", summary_version=stored))
    rig.llm.script("New.")
    out = await rig.service.summarize(SCOPE, rig.doc_id)
    assert (out.cached, out.summary) == (False, "New.")
    assert len(rig.llm.calls) == 1
    assert rig.documents.summary_saves == [("New.", "summary-v1")]


# CU4 (EV-10)
async def test_ac_4_3_03_summary_prompt_version_bump_invalidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(summary_v1, "VERSION", "summary-v2")
    rig = await _rig(tmp_path / "a", _doc(summary="Old.", summary_version="summary-v1"))
    rig.llm.script("New.")
    out = await rig.service.summarize(SCOPE, rig.doc_id)
    assert (out.cached, out.prompt_version) == (False, "summary-v2")
    assert len(rig.llm.calls) == 1
    assert rig.documents.summary_saves == [("New.", "summary-v2")]
    two = await _rig(tmp_path / "b", _doc(summary="New.", summary_version="summary-v2"))
    out2 = await two.service.summarize(SCOPE, two.doc_id)
    assert (out2.cached, out2.prompt_version) == (True, "summary-v2")
    assert two.llm.calls == []


# CU5 (EV-23)
@pytest.mark.parametrize("blank", ["", "   \n"])
async def test_edge_blank_cached_summary_is_a_miss(tmp_path: Path, blank: str) -> None:
    rig = await _rig(tmp_path, _doc(summary=blank, summary_version="summary-v1"))
    rig.llm.script("New.")
    out = await rig.service.summarize(SCOPE, rig.doc_id)
    assert out.cached is False
    assert len(rig.llm.calls) == 1
    assert rig.documents.summary_saves == [("New.", "summary-v1")]


# CU6 (EV-02)
async def test_ac_4_3_03_key_points_cache_hit_no_model_call(tmp_path: Path) -> None:
    rig = _exploding(tmp_path, _cached())
    out = await rig.service.key_points(SCOPE, rig.doc_id)
    assert out == KeyPointsOut(points=_pts(), cached=True, prompt_version="keypoints-v1")
    assert rig.llm.calls == [] and rig.usage.events == [] and rig.documents.kp_saves == []


# CU7 (EV-06)
async def test_ac_4_3_03_key_points_regenerate_calls_llm(tmp_path: Path) -> None:
    rig = await _rig(tmp_path, _cached())
    rig.llm.script(VALID)
    out = await rig.service.key_points(SCOPE, rig.doc_id, regenerate=True)
    assert out.cached is False
    assert [p.model_dump() for p in out.points] == NEW_PTS
    assert len(rig.llm.calls) == 1
    c = rig.llm.calls[0]
    assert (c.method, c.kind, c.temperature) == ("generate", UsageKind.KEY_POINTS, 0.2)
    assert rig.documents.kp_saves == [
        ({"prompt_version": "keypoints-v1", "points": NEW_PTS}, "keypoints-v1")
    ]


# CU8 (EV-11)
@pytest.mark.parametrize("stored", ["keypoints-v0", None])
async def test_edge_key_points_stale_version_is_a_miss(tmp_path: Path, stored: str | None) -> None:
    rig = await _rig(tmp_path, _doc(key_points=STORED_KP, kp_version=stored))
    rig.llm.script(VALID)
    out = await rig.service.key_points(SCOPE, rig.doc_id)
    assert out.cached is False
    assert len(rig.llm.calls) == 1
    assert rig.documents.kp_saves[0][1] == "keypoints-v1"


# CU9 (EV-12)
async def test_ac_4_3_03_key_points_prompt_version_bump_invalidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(keypoints_v1, "VERSION", "keypoints-v2")
    rig = await _rig(tmp_path, _doc(key_points=STORED_KP, kp_version="keypoints-v1"))
    rig.llm.script(VALID)
    out = await rig.service.key_points(SCOPE, rig.doc_id)
    assert (out.cached, out.prompt_version) == (False, "keypoints-v2")
    assert len(rig.llm.calls) == 1
    saved, version = rig.documents.kp_saves[0]
    assert saved["prompt_version"] == "keypoints-v2" and version == "keypoints-v2"


UNREADABLE: list[Any] = [
    None,
    {"prompt_version": "keypoints-v1", "points": []},
    {"prompt_version": "keypoints-v1"},
    {"prompt_version": "keypoints-v0", "points": STORED_PTS},
    {"prompt_version": "keypoints-v1", "points": "x"},
    {"prompt_version": "keypoints-v1", "points": [{"page": 1}]},
    ["not", "a", "dict"],
]


# CU10 (EV-24)
@pytest.mark.parametrize("stored", UNREADABLE)
async def test_unreadable_cached_key_points_regenerate(
    tmp_path: Path, stored: Any, caplog: pytest.LogCaptureFixture
) -> None:
    rig = await _rig(tmp_path, _doc(key_points=stored, kp_version="keypoints-v1"))
    rig.llm.script(VALID)
    with caplog.at_level(logging.INFO):
        out = await rig.service.key_points(SCOPE, rig.doc_id)
    assert out.cached is False
    assert len(rig.llm.calls) == 1
    assert len(rig.documents.kp_saves) == 1
    warns = [r for r in caplog.records if getattr(r, "outcome", None) == "cache_invalid"]
    if stored is not None:
        assert len(warns) == 1
    for r in warns:
        assert r.exc_info is None and r.levelno == logging.WARNING


# CU11 (EV-18)
@pytest.mark.parametrize("endpoint", ["summarize", "key_points"])
@pytest.mark.parametrize("regenerate", [False, True])
async def test_behaviour_2_too_long_beats_cache(
    tmp_path: Path, endpoint: str, regenerate: bool
) -> None:
    rig = _exploding(tmp_path, _cached(token_count=30001))
    with pytest.raises(DocumentTooLongError) as exc:
        await getattr(rig.service, endpoint)(SCOPE, rig.doc_id, regenerate=regenerate)
    assert (exc.value.status_code, exc.value.code, exc.value.message) == (
        422,
        "document_too_long",
        TOO_LONG,
    )
    assert rig.llm.calls == []
    assert rig.documents.summary_saves == [] and rig.documents.kp_saves == []


# CU12 (EV-19)
@pytest.mark.parametrize("endpoint", ["summarize", "key_points"])
@pytest.mark.parametrize(
    "case", ["processing", "failed", "superseded", "deleting", "none", "no_text_path"]
)
async def test_behaviour_1_not_ready_or_gone_beats_cache(
    tmp_path: Path, endpoint: str, case: str
) -> None:
    if case == "none":
        rig = Rig(tmp_path, None, storage=ExplodingStorage())
        target = uuid.uuid4()
    else:
        doc = _cached(text_path=None) if case == "no_text_path" else _cached(status=case)
        rig = _exploding(tmp_path, doc)
        target = doc.id
    call = getattr(rig.service, endpoint)
    if case in ("processing", "failed", "superseded"):
        with pytest.raises(DocumentNotReadyError) as exc:
            await call(SCOPE, target)
        assert (exc.value.status_code, exc.value.code) == (409, "document_not_ready")
        assert exc.value.message == DOCUMENT_NOT_READY_MESSAGE
    elif case in ("deleting", "none"):
        with pytest.raises(NotFoundError):
            await call(SCOPE, target)
    else:
        with pytest.raises(RuntimeError):
            await call(SCOPE, target)
    assert rig.llm.calls == []


# CU13 (EV-21)
@pytest.mark.parametrize(
    ("endpoint", "script", "error", "message", "calls"),
    [
        ("summarize", [""], GenerationFailedError, SUM_FAILED, 1),
        ("key_points", ["bad", "bad"], GenerationFailedError, KP_FAILED, 2),
        ("summarize", [UpstreamUnavailableError()], UpstreamUnavailableError, DOWN, 1),
        ("key_points", [UpstreamUnavailableError()], UpstreamUnavailableError, DOWN, 1),
    ],
)
async def test_regenerate_failure_keeps_earlier_cache(
    tmp_path: Path,
    endpoint: str,
    script: list[Any],
    error: type[Exception],
    message: str,
    calls: int,
) -> None:
    rig = await _rig(tmp_path, _cached())
    rig.llm.script(*script)
    with pytest.raises(error) as exc:
        await getattr(rig.service, endpoint)(SCOPE, rig.doc_id, regenerate=True)
    assert getattr(exc.value, "message", None) == message
    assert exc.value.status_code in (502, 503)  # type: ignore[attr-defined]
    assert len(rig.llm.calls) == calls
    assert rig.documents.summary_saves == [] and rig.documents.kp_saves == []
    doc = rig.doc
    assert doc is not None
    assert (doc.summary, doc.summary_prompt_version) == ("Cached summary.", "summary-v1")
    assert (doc.key_points, doc.key_points_prompt_version) == (STORED_KP, "keypoints-v1")


# CU14 (EV-27)
async def test_cache_logs_carry_no_text(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    secret_kp = {
        "prompt_version": "keypoints-v1",
        "points": [{"point": "SECRET-CACHED-POINT", "page": 1, "section": None}],
    }
    broken = {"prompt_version": "keypoints-v1", "points": [{"page": 1, "x": "SECRET-BROKEN"}]}
    with caplog.at_level(logging.INFO):
        a = _exploding(
            tmp_path / "a",
            _doc(
                summary="SECRET-CACHED-SUMMARY",
                summary_version="summary-v1",
                key_points=secret_kp,
                kp_version="keypoints-v1",
            ),
        )
        await a.service.summarize(SCOPE, a.doc_id)
        await a.service.key_points(SCOPE, a.doc_id)
        b = await _rig(tmp_path / "b", _doc(key_points=broken, kp_version="keypoints-v1"))
        b.llm.script(VALID)
        await b.service.key_points(SCOPE, b.doc_id)
    assert caplog.records
    for r in caplog.records:
        blob = r.getMessage() + " " + " ".join(str(v) for v in r.__dict__.values())
        for marker in ("SECRET-CACHED-SUMMARY", "SECRET-CACHED-POINT", "SECRET-BROKEN"):
            assert marker not in blob
        assert r.exc_info is None
    hits = [r for r in caplog.records if getattr(r, "outcome", None) == "cached"]
    assert len(hits) == 2
    for r in hits:
        assert getattr(r, "prompt_version", None) in ("summary-v1", "keypoints-v1")


# EV-28
async def test_cross_kind_independence(tmp_path: Path) -> None:
    a = await _rig(tmp_path / "a", _doc(summary="S.", summary_version="summary-v1"))
    a.llm.script(VALID)
    out = await a.service.key_points(SCOPE, a.doc_id)
    assert out.cached is False and len(a.llm.calls) == 1
    assert (await a.service.summarize(SCOPE, a.doc_id)).cached is True
    assert len(a.llm.calls) == 1

    b = await _rig(tmp_path / "b", _doc(key_points=STORED_KP, kp_version="keypoints-v1"))
    b.llm.script("New.")
    assert (await b.service.summarize(SCOPE, b.doc_id)).cached is False
    assert len(b.llm.calls) == 1
    assert (await b.service.key_points(SCOPE, b.doc_id)).cached is True
    assert len(b.llm.calls) == 1

    c = await _rig(tmp_path / "c", _cached())
    c.llm.script("New.")
    await c.service.summarize(SCOPE, c.doc_id, regenerate=True)
    assert len(c.documents.summary_saves) == 1 and c.documents.kp_saves == []

    d = await _rig(tmp_path / "d", _cached())
    d.llm.script(VALID)
    await d.service.key_points(SCOPE, d.doc_id, regenerate=True)
    assert len(d.documents.kp_saves) == 1 and d.documents.summary_saves == []
