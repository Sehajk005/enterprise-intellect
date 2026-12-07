"""Chunker interface and the chunk shape handed to embedding (FR-2.3-02, FR-2.3-04)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar

from app.ingestion.parsed_document import ParsedDocument


@dataclass(frozen=True, slots=True)
class Chunk:
    index: int  # 0-based, contiguous, document order (vector id <doc_id>#<index>)
    text: str  # non-empty
    page: int | None  # first page the chunk text spans (PDF); None for DOCX/TXT
    section: str | None  # heading text of its section; None before the first heading


class Chunker(ABC):
    version: ClassVar[str]  # stored as documents.chunker_version and in vector metadata

    @abstractmethod
    def split(self, parsed_doc: ParsedDocument) -> list[Chunk]: ...
