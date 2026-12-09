"""Fake providers for tests.

The fakes live in ``app/providers/fake_*.py`` (so ``PROVIDERS=fake`` can select them) and are
re-exported here. ``FakeLLMProvider`` is the scripted LLM fake (spec 3.2.1).
"""

from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_llm import FakeLLMProvider
from app.providers.fake_storage import TempDirFileStorage
from app.providers.fake_vectors import InMemoryVectorIndex
from tests.fakes.audit_log import RecordingAuditLog
from tests.fakes.job_runner import RecordingJobRunner

__all__ = [
    "FakeEmbeddingProvider",
    "FakeLLMProvider",
    "InMemoryVectorIndex",
    "RecordingAuditLog",
    "RecordingJobRunner",
    "TempDirFileStorage",
]
