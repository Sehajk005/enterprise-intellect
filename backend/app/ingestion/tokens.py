"""Token estimate used by the chunker and stored token counts (FR-2.3-01).

One function on purpose: a real tokenizer can replace the body without touching callers.
"""

from typing import Final

CHARS_PER_TOKEN: Final = 4


def count_tokens(text: str) -> int:
    """Approximate token count: characters (code points) / 4, rounded up. "" -> 0."""
    return -(-len(text) // CHARS_PER_TOKEN)
