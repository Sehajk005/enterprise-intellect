"""Parsed document models: the shape stored as extracted text (Backend Schema 5)."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

BlockKind = Literal["heading", "paragraph"]


class Block(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    page: Annotated[int, Field(ge=1)] | None  # PDF: physical page; DOCX/TXT: None
    section: str | None  # latest heading text, None before the first heading
    kind: BlockKind
    text: Annotated[str, Field(min_length=1)]


class ParsedDocument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    parser: Annotated[str, Field(min_length=1)]
    blocks: list[Block]
