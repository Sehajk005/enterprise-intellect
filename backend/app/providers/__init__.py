"""Providers: llm, embeddings, storage, jobs (interfaces + impls).

Implementations are chosen by config in this module only (TRD section 3).
"""

from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import ConfigError, Settings
from app.providers.embeddings import EmbeddingProvider
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_llm import FakeLLMProvider
from app.providers.fake_storage import TempDirFileStorage
from app.providers.fake_vectors import InMemoryVectorIndex
from app.providers.gemini_embeddings import GeminiEmbeddingProvider
from app.providers.gemini_llm import GeminiLLMProvider
from app.providers.jobs import BackgroundTasksJobRunner, JobContext, JobResources, JobRunner
from app.providers.llm import LLMProvider
from app.providers.pinecone_vectors import PineconeVectorIndex
from app.providers.storage import FileStorage, LocalFileStorage
from app.providers.vectors import VectorIndex


def _use_fakes(settings: Settings) -> bool:
    """True when ``PROVIDERS=fake``. Fakes never serve real traffic: refused in production."""
    if settings.providers != "fake":
        return False
    if settings.is_production:
        raise ConfigError(
            "PROVIDERS=fake is for tests only and is not allowed when APP_ENV=production"
        )
    return True


def get_file_storage(settings: Settings) -> FileStorage:
    """The configured FileStorage. Only place an implementation is chosen."""
    if _use_fakes(settings):
        return TempDirFileStorage()
    return LocalFileStorage(settings.storage_dir)


def get_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """The configured EmbeddingProvider. Only place an implementation is chosen."""
    if _use_fakes(settings):
        return FakeEmbeddingProvider.from_settings(settings)
    return GeminiEmbeddingProvider.from_settings(settings)


def get_llm_provider(settings: Settings) -> LLMProvider:
    """The configured LLMProvider. Only place an implementation is chosen."""
    if _use_fakes(settings):
        return FakeLLMProvider.from_settings(settings)
    return GeminiLLMProvider.from_settings(settings)


def get_vector_index(settings: Settings) -> VectorIndex:
    """The configured VectorIndex. Only place an implementation is chosen."""
    if _use_fakes(settings):
        return InMemoryVectorIndex.from_settings(settings)
    return PineconeVectorIndex.from_settings(settings)


def get_job_runner(
    settings: Settings,
    *,
    background_tasks: BackgroundTasks,
    sessionmaker: async_sessionmaker[AsyncSession],
    resources: JobResources | None = None,
) -> JobRunner:
    """The configured JobRunner. Only place an implementation is chosen."""
    return BackgroundTasksJobRunner(background_tasks, sessionmaker, resources=resources)


__all__ = [
    "EmbeddingProvider",
    "FileStorage",
    "JobContext",
    "JobResources",
    "JobRunner",
    "LLMProvider",
    "VectorIndex",
    "get_embedding_provider",
    "get_file_storage",
    "get_job_runner",
    "get_llm_provider",
    "get_vector_index",
]
