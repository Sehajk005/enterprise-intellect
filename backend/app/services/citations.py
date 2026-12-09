"""Citations built in code from chunk metadata (FR-3.2-06, TRD section 7). The model's text is
read only to recognise the fixed not-found reply; it never becomes a citation. Logs nothing."""

import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from app.models.enums import MessageStatus
from app.schemas.common import Citation

# U+2018 / U+2019 and U+201C / U+201D to their ASCII forms.
_ASCII_QUOTES: Final = str.maketrans("‘’“”", "''\"\"")
# Wrapping quotes, markdown emphasis or code marks and periods; whitespace is a space by then.
_WRAPPING: Final = " \"'`*_."


class CitableChunk(Protocol):
    """What a citation reads from a chunk. ``VectorMatch`` satisfies it structurally, so this
    module imports no repository. Read-only properties, because ``VectorMatch`` is frozen."""

    @property
    def doc_id(self) -> uuid.UUID: ...
    @property
    def chunk_index(self) -> int: ...
    @property
    def score(self) -> float: ...
    @property
    def filename(self) -> str: ...
    @property
    def page(self) -> int | None: ...
    @property
    def section(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class CitedAnswer:
    status: MessageStatus  # COMPLETE or NOT_FOUND, never ERROR
    citations: tuple[Citation, ...]  # () exactly when status is NOT_FOUND


def build_citations(chunks: Sequence[CitableChunk]) -> list[Citation]:
    """One citation per (document, page), taken from that page's best chunk, best score first."""
    best: dict[tuple[uuid.UUID, int | None], CitableChunk] = {}
    # The sort is stable, so equal scores keep their input order.
    for chunk in sorted(chunks, key=lambda c: -c.score):
        best.setdefault((chunk.doc_id, chunk.page), chunk)
    return [
        Citation(
            document_id=c.doc_id,
            filename=c.filename,
            page=c.page,
            section=c.section,
            chunk_index=c.chunk_index,
            score=c.score,
        )
        for c in best.values()
    ]


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(_ASCII_QUOTES)
    return " ".join(text.split()).strip(_WRAPPING).casefold()


def is_not_found_reply(reply: str, not_found_text: str) -> bool:
    """True only when the whole reply is the fixed text, ignoring formatting."""
    expected = _normalise(not_found_text)
    if not expected:
        raise ValueError("the not-found text must not be blank")
    return _normalise(reply) == expected


def cite_answer(reply: str, chunks: Sequence[CitableChunk], *, not_found_text: str) -> CitedAnswer:
    """Status and citations of an answered turn; ``chunks`` are the ones sent to the model."""
    if not chunks:
        raise ValueError("an answered turn needs the chunks sent to the model")
    if is_not_found_reply(reply, not_found_text):
        return CitedAnswer(MessageStatus.NOT_FOUND, ())
    return CitedAnswer(MessageStatus.COMPLETE, tuple(build_citations(chunks)))
