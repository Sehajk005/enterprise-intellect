"""Structure-aware chunker `sa-1` (FR-2.3-02..04).

Packs whole paragraphs of a ParsedDocument into chunks of min..max tokens (measured only with
`count_tokens`), with a word-boundary overlap between neighbours of one section. Chunks never cross
a section; a section always closes its last chunk, whatever its size. Pure and synchronous: no I/O,
no logging, no state kept between `split` calls.
"""

import re
from typing import ClassVar, Final

from app.core.errors import EMPTY_DOCUMENT_MESSAGE, UnreadableDocumentError
from app.ingestion.chunker import Chunk, Chunker
from app.ingestion.parsed_document import Block, ParsedDocument
from app.ingestion.tokens import count_tokens

PARAGRAPH_SEPARATOR: Final = "\n\n"
SENTENCE_SEPARATOR: Final = " "
_SENTENCE_END: Final = re.compile(r"(?<=[.!?])\s+|(?<=[.!?][\"'”’)\]])\s+")
_WHITESPACE: Final = re.compile(r"\s+")


def split_sentences(text: str) -> list[str]:
    """Split after . ! ? (plus an optional closing quote or bracket) followed by whitespace."""
    return [piece.strip() for piece in _SENTENCE_END.split(text) if piece.strip()]


def _section_groups(blocks: list[Block]) -> list[tuple[str | None, list[Block]]]:
    groups: list[tuple[str | None, list[Block]]] = []
    for block in blocks:
        if not groups or block.kind == "heading" or block.section != groups[-1][0]:
            groups.append((block.section, [block]))
        else:
            groups[-1][1].append(block)
    return groups


class StructureAwareChunker(Chunker):
    version: ClassVar[str] = "sa-1"

    def __init__(self, *, min_tokens: int, max_tokens: int, overlap_tokens: int) -> None:
        if not (1 <= min_tokens <= max_tokens and 0 <= overlap_tokens < min_tokens):
            raise ValueError(
                "need 1 <= min_tokens <= max_tokens and 0 <= overlap_tokens < min_tokens"
            )
        self.min_tokens = min_tokens
        self.max_tokens = max_tokens
        self.overlap_tokens = overlap_tokens

    def split(self, parsed_doc: ParsedDocument) -> list[Chunk]:
        out: list[Chunk] = []
        for section, blocks in _section_groups(parsed_doc.blocks):
            if not any(block.kind == "paragraph" for block in blocks):
                continue  # a heading followed directly by another heading has no body
            packer = _Packer(self, section, out)
            for block in blocks:
                packer.add_paragraph(block.text, block.page)
            packer.finish()
        if not out:
            raise UnreadableDocumentError(EMPTY_DOCUMENT_MESSAGE, details={"cause": "no_chunks"})
        return out


class _Packer:
    """Builds the chunks of one section group, appending them to `out`."""

    def __init__(
        self, config: StructureAwareChunker, section: str | None, out: list[Chunk]
    ) -> None:
        self._min = config.min_tokens
        self._max = config.max_tokens
        self._overlap = config.overlap_tokens
        self._section = section
        self._out = out
        self._text = ""
        self._spans: list[tuple[int, int | None]] = []  # (offset of a piece in _text, its page)
        self._has_new = False  # False while _text is only the overlap carried over

    # --- sizes ---------------------------------------------------------------------------------

    def _joined(self, piece: str, separator: str) -> str:
        return self._text + separator + piece if self._text else piece

    def _fits(self, piece: str, separator: str) -> bool:
        return count_tokens(self._joined(piece, separator)) <= self._max

    def _can_close(self) -> bool:
        return self._has_new and count_tokens(self._text) >= self._min

    # --- adding text -----------------------------------------------------------------------------

    def _add(self, piece: str, separator: str, page: int | None) -> None:
        if self._text:
            self._text += separator
        self._spans.append((len(self._text), page))
        self._text += piece
        self._has_new = True

    def add_paragraph(self, paragraph: str, page: int | None) -> None:
        if not paragraph.strip():
            return
        if self._fits(paragraph, PARAGRAPH_SEPARATOR):
            self._add(paragraph, PARAGRAPH_SEPARATOR, page)
            return
        if self._can_close():
            self._close()
            if self._fits(paragraph, PARAGRAPH_SEPARATOR):
                self._add(paragraph, PARAGRAPH_SEPARATOR, page)
                return
        for position, sentence in enumerate(split_sentences(paragraph)):
            separator = PARAGRAPH_SEPARATOR if position == 0 else SENTENCE_SEPARATOR
            self._add_sentence(sentence, separator, page)

    def _add_sentence(self, sentence: str, separator: str, page: int | None) -> None:
        pos = 0
        while pos < len(sentence):
            end = self._fit_window(sentence, pos, separator)
            head = sentence[pos:end]
            if end == len(sentence) and self._fits(head, separator):
                self._add(head, separator, page)
                return
            if self._can_close():
                self._close()
                continue
            take = self._fill_length(head, separator)  # scans only the window, not the remainder
            if take == 0:  # not even one character fits next to the overlap
                if self._has_new:
                    self._close()
                else:
                    self._reset()
                continue
            self._add(head[:take].rstrip(), separator, page)
            self._close()
            pos += take
            while pos < len(sentence) and sentence[pos].isspace():
                pos += 1
            separator = SENTENCE_SEPARATOR

    def _fit_window(self, sentence: str, start: int, separator: str) -> int:
        """End index of a window of sentence[start:] that is the whole remainder or just overflows
        a chunk, so per-chunk work stays bounded by the chunk size."""
        width = 256
        while start + width < len(sentence) and self._fits(
            sentence[start : start + width], separator
        ):
            width *= 2
        return min(len(sentence), start + width)

    def _fill_length(self, rest: str, separator: str) -> int:
        """Characters of `rest` to place now: longest word-boundary prefix that fits and brings
        the chunk to min; otherwise the longest character prefix that fits."""
        boundaries = [m.start() for m in _WHITESPACE.finditer(rest) if m.start() > 0]
        low, high = 0, len(boundaries)
        while low < high:
            mid = (low + high) // 2
            if self._fits(rest[: boundaries[mid]], separator):
                low = mid + 1
            else:
                high = mid
        if low > 0:
            word_take = boundaries[low - 1]
            if count_tokens(self._joined(rest[:word_take], separator)) >= self._min:
                return word_take
        low, high = 0, len(rest)
        while low < high:
            mid = (low + high + 1) // 2
            if self._fits(rest[:mid], separator):
                low = mid
            else:
                high = mid - 1
        return low

    # --- closing -------------------------------------------------------------------------------

    def _reset(self) -> None:
        self._text = ""
        self._spans = []
        self._has_new = False

    def _close(self, *, carry_overlap: bool = True) -> None:
        self._out.append(
            Chunk(
                index=len(self._out),
                text=self._text,
                page=self._spans[0][1],
                section=self._section,
            )
        )
        start = self._overlap_start() if carry_overlap else None
        if start is None:
            self._reset()
            return
        page = self._spans[0][1]
        for offset, span_page in self._spans:
            if offset <= start:
                page = span_page
        later = [(offset - start, p) for offset, p in self._spans if offset > start]
        self._text = self._text[start:]
        self._spans = [(0, page), *later]
        self._has_new = False

    def _overlap_start(self) -> int | None:
        """Offset where the next chunk's overlap begins: the longest word-boundary suffix of the
        closed chunk within the overlap budget, else the longest character suffix that fits."""
        budget = self._overlap
        text = self._text
        if budget <= 0:
            return None
        best: int | None = None
        for i in range(len(text) - 1, 0, -1):
            if text[i - 1].isspace() and not text[i].isspace():
                if count_tokens(text[i:]) > budget:
                    break
                best = i
        if best is not None:
            return best
        low, high = 0, len(text)
        while low < high:
            mid = (low + high) // 2
            if count_tokens(text[mid:]) <= budget:
                high = mid
            else:
                low = mid + 1
        while low < len(text) and text[low].isspace():
            low += 1
        return low if 0 < low < len(text) else None

    def finish(self) -> None:
        """End of the section: close the last chunk whatever its size; no overlap carries on."""
        if self._has_new:
            self._close(carry_overlap=False)
        self._reset()
