"""Message repository write path, no database (spec 3.1.2, plan tests 1-7)."""

import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.scope import Scope
from app.models import Message
from app.models.enums import MessageRole, UserRole
from app.repositories.messages import (
    InvalidCitationsError,
    MessageRepository,
    validate_citations,
)
from app.schemas.common import Citation

KEYS = {"document_id", "filename", "page", "section", "chunk_index", "score"}


def _pdf() -> Citation:
    return Citation(
        document_id=uuid.uuid4(),
        filename="policy.pdf",
        page=4,
        section="3.2 Contractor leave",
        chunk_index=7,
        score=0.81,
    )


def _txt() -> dict[str, Any]:
    return {
        "document_id": str(uuid.uuid4()),
        "filename": "notes.txt",
        "page": None,
        "section": None,
        "chunk_index": 0,
        "score": 0.66,
    }


def _scope() -> Scope:
    return Scope(uuid.uuid4(), uuid.uuid4(), UserRole.USER)


def _fake_session() -> MagicMock:
    session = MagicMock()
    session.execute = AsyncMock()
    session.scalars = AsyncMock()
    session.flush = AsyncMock()
    return session


def test_fr_3_1_06_validate_citations_returns_json_ready_dicts() -> None:
    pdf, txt = _pdf(), _txt()
    out = validate_citations([pdf, txt])
    assert len(out) == 2
    for item in out:
        assert set(item) == KEYS
        assert isinstance(item["document_id"], str)
    assert uuid.UUID(out[0]["document_id"]) == pdf.document_id
    assert out[0]["filename"] == "policy.pdf"
    assert out[0]["page"] == 4
    assert out[0]["section"] == "3.2 Contractor leave"
    assert out[0]["chunk_index"] == 7
    assert out[0]["score"] == 0.81
    assert out[1]["document_id"] == txt["document_id"]
    assert out[1]["page"] is None and out[1]["section"] is None
    assert validate_citations([]) == []


def test_fr_3_1_06_validate_citations_drops_unknown_keys() -> None:
    item = {**_txt(), "text": "chunk body", "namespace": "org_x_kb"}
    out = validate_citations([item])
    assert set(out[0]) == KEYS


def _without(key: str) -> dict[str, Any]:
    d = _txt()
    del d[key]
    return d


@pytest.mark.parametrize(
    "bad",
    [
        _without("chunk_index"),
        {**_txt(), "document_id": "not-a-uuid"},
        {**_txt(), "score": "abc"},
        {**_txt(), "page": "four"},
        _without("page"),
        "just a string",
    ],
    ids=["no-chunk-index", "bad-uuid", "bad-score", "bad-page", "no-page-key", "plain-string"],
)
def test_fr_3_1_06_validate_citations_rejects_malformed(bad: Any) -> None:
    with pytest.raises(InvalidCitationsError) as info:
        validate_citations([bad])
    assert isinstance(info.value, ValueError)


@pytest.mark.parametrize(
    "override",
    [
        {"score": float("nan")},
        {"score": float("inf")},
        {"section": "a\x00b"},
        {"filename": "a\x00b.pdf"},
    ],
    ids=["nan", "inf", "nul-section", "nul-filename"],
)
def test_fr_3_1_06_validate_citations_rejects_jsonb_unsafe_values(
    override: dict[str, Any],
) -> None:
    with pytest.raises(InvalidCitationsError):
        validate_citations([{**_txt(), **override}])


def test_fr_3_1_06_mutated_citation_model_is_revalidated() -> None:
    c = _pdf()
    c.score = "high"  # type: ignore[assignment]
    with pytest.raises(InvalidCitationsError):
        validate_citations([c])


def test_invalid_citations_error_hides_input_values() -> None:
    bad = {**_txt(), "filename": "Confidential_Salary_Bands.pdf", "score": "very-secret-score"}
    with pytest.raises(InvalidCitationsError) as info:
        validate_citations([bad])
    text = str(info.value)
    assert "score" in text
    assert "Confidential_Salary_Bands" not in text
    assert "very-secret-score" not in text
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


async def test_fr_3_1_06_insert_validates_before_any_sql() -> None:
    session = _fake_session()
    repo = MessageRepository(session)
    with pytest.raises(InvalidCitationsError):
        await repo.insert(
            _scope(),
            uuid.uuid4(),
            role=MessageRole.ASSISTANT,
            content="x",
            citations=[{"filename": "a.pdf"}],
        )
    session.execute.assert_not_called()
    session.scalars.assert_not_called()
    session.add.assert_not_called()
    session.flush.assert_not_called()


async def test_inherited_add_is_disabled() -> None:
    session = _fake_session()
    repo = MessageRepository(session)
    with pytest.raises(NotImplementedError):
        await repo.add(_scope(), Message(chat_id=uuid.uuid4(), role="user", content="x"))
    session.execute.assert_not_called()
    session.scalars.assert_not_called()
    session.add.assert_not_called()
    session.flush.assert_not_called()
