"""The one place a chunker is chosen from config (FR-2.3-05, NFR-2.3-03)."""

from collections.abc import Callable
from typing import Final

from app.core.config import ConfigError, Settings
from app.ingestion.chunker import Chunker
from app.ingestion.structure_aware_chunker import StructureAwareChunker

ChunkerFactory = Callable[[Settings], Chunker]

CHUNKERS: Final[dict[str, ChunkerFactory]] = {
    StructureAwareChunker.version: lambda s: StructureAwareChunker(
        min_tokens=s.chunk_min_tokens,
        max_tokens=s.chunk_max_tokens,
        overlap_tokens=s.chunk_overlap_tokens,
    ),
}


def get_chunker(settings: Settings) -> Chunker:
    factory = CHUNKERS.get(settings.chunker)
    if factory is None:
        known = ", ".join(sorted(CHUNKERS))
        raise ConfigError(f"Unknown CHUNKER {settings.chunker!r}; known: {known}")
    return factory(settings)
