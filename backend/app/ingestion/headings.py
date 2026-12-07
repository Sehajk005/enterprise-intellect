"""Rule-based heading detection: a short line that is numbered (1., Chapter 1:) or all caps."""

import re
import unicodedata
from typing import Final

HEADING_MAX_CHARS: Final = 80
_MIN_CAPS_LETTERS: Final = 4
_NUMBERED = re.compile(r"^\d{1,3}\.(?:\d{1,3}\.)*(?:\d{1,3})?\s+\S")
_LABELLED = re.compile(
    r"^(?:Chapter|Section|Part)\s+\d{1,3}(?:\.\d{1,3})*"
    r"(?:\s*[:.\-–—]\s*\S.*)?$"
)
_NO_HEADING_END: Final = (".", ",", ";")


def clean_line(raw: str) -> str:
    """Replace control characters with a space, collapse whitespace, strip."""
    spaced = "".join(" " if unicodedata.category(c) == "Cc" else c for c in raw)
    return " ".join(spaced.split())


def is_heading_line(line: str) -> bool:
    """`line` must already be cleaned."""
    if not line or len(line) > HEADING_MAX_CHARS or line.endswith(_NO_HEADING_END):
        return False
    if _NUMBERED.match(line) or _LABELLED.match(line):
        return True
    # Caseless letters (Hindi, CJK) disqualify the line: every letter must be uppercase.
    letters = [c for c in line if c.isalpha()]
    return len(letters) >= _MIN_CAPS_LETTERS and all(c.isupper() for c in letters)
