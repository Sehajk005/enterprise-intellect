"""Unit tests for the ParsedDocument models (spec 2.2.2, Backend Schema 5)."""

import pytest
from pydantic import ValidationError

from app.ingestion.parsed_document import Block, ParsedDocument


def test_block_validation() -> None:
    Block(page=1, section=None, kind="heading", text="x")
    Block(page=None, section=None, kind="paragraph", text="x")
    for bad in (
        {"page": 0, "section": None, "kind": "heading", "text": "x"},
        {"page": -1, "section": None, "kind": "heading", "text": "x"},
        {"page": 1, "section": None, "kind": "heading", "text": ""},
        {"page": 1, "section": None, "kind": "table", "text": "x"},
        {"page": 1, "section": None, "kind": "heading", "text": "x", "extra": 1},
    ):
        with pytest.raises(ValidationError):
            Block.model_validate(bad)
    block = Block(page=1, section=None, kind="heading", text="x")
    with pytest.raises(ValidationError):
        block.text = "y"  # type: ignore[misc]


def test_parsed_document_validation() -> None:
    ParsedDocument(parser="pypdf", blocks=[])
    with pytest.raises(ValidationError):
        ParsedDocument(parser="", blocks=[])
    with pytest.raises(ValidationError):
        ParsedDocument.model_validate({"parser": "pypdf", "blocks": [], "extra": 1})
    doc = ParsedDocument(
        parser="pypdf",
        blocks=[
            Block(page=1, section="A", kind="heading", text="A"),
            Block(page=1, section="A", kind="paragraph", text="body"),
        ],
    )
    assert ParsedDocument.model_validate(doc.model_dump(mode="json")) == doc
