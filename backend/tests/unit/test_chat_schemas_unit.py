"""Chat schemas (spec 3.1.1, plan tests 1-5)."""

import pytest
from pydantic import ValidationError

from app.schemas.chats import (
    ChatCreateIn,
    ChatDetailOut,
    ChatRenameIn,
    ChatSummaryOut,
    MessageOut,
)
from app.schemas.common import Citation

SUMMARY_FIELDS = {"id", "mode", "title", "document_id", "document_status", "updated_at"}


@pytest.mark.parametrize("title", ["", "   ", "\t\n"])
def test_rename_title_rejects_empty_and_whitespace(title: str) -> None:
    with pytest.raises(ValidationError):
        ChatRenameIn(title=title)


def test_rename_title_length_bounds() -> None:
    assert ChatRenameIn(title="a").title == "a"
    assert len(ChatRenameIn(title="a" * 200).title) == 200
    with pytest.raises(ValidationError):
        ChatRenameIn(title="a" * 201)


def test_rename_title_trimmed_and_verbatim() -> None:
    assert ChatRenameIn(title="  <b>Hi</b> & co  ").title == "<b>Hi</b> & co"


def test_chat_create_in_only_kb() -> None:
    assert ChatCreateIn().mode == "kb"
    with pytest.raises(ValidationError):
        ChatCreateIn(mode="upload")  # type: ignore[arg-type]


def test_out_schemas_expose_no_internal_fields() -> None:
    """NFR-3.1-03."""
    assert set(ChatSummaryOut.model_fields) == SUMMARY_FIELDS
    assert set(ChatDetailOut.model_fields) == SUMMARY_FIELDS | {"messages"}
    assert set(MessageOut.model_fields) == {
        "id",
        "role",
        "content",
        "status",
        "citations",
        "created_at",
    }
    assert set(Citation.model_fields) == {
        "document_id",
        "filename",
        "page",
        "section",
        "chunk_index",
        "score",
    }
