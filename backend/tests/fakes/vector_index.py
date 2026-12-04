"""Re-export of the in-memory vector index, which moved to ``app/providers/fake_vectors.py``
in spec 2.1.5 (so the app factory can select it). Kept so existing imports keep working."""

from app.providers.fake_vectors import Call, InMemoryVectorIndex

__all__ = ["Call", "InMemoryVectorIndex"]
