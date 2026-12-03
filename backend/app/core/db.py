"""Async SQLAlchemy engine, session factory and the ``get_db`` dependency.

Rules for later specs:
- Routers and dependencies declare ``session: DbSession``; never bare ``Depends(get_db)``
  (the dependency cache key includes the scope, so mixing them opens two sessions).
- A yield dependency with the default request scope may not depend on ``DbSession``; plain
  (non-yield) dependencies such as repository factories are fine.
- Services never import ``AsyncSession``, ``DbSession`` or ``get_db``; only repositories get it.
- Code outside a request (jobs, seed, streaming that outlives the route) opens its own session
  from ``app.state.db_sessionmaker``.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings
from app.core.errors import AppError


def build_engine(settings: Settings) -> AsyncEngine:
    """Build the engine. No I/O happens until first use. hide_parameters keeps values out of errors."""
    return create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        hide_parameters=True,
        echo=False,
    )


def build_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def ping_database(engine: AsyncEngine) -> None:
    """Run SELECT 1 on a pooled connection; raises on any failure."""
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a session; commit if the route succeeded, roll back and re-raise otherwise."""
    factory: async_sessionmaker[AsyncSession] = request.app.state.db_sessionmaker
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception as exc:
            if isinstance(exc, AppError) and exc.commit_on_error:
                try:
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise
            else:
                await session.rollback()
            raise


# scope="function": commit/rollback runs when the route function ends, before the response is sent.
DbSession = Annotated[AsyncSession, Depends(get_db, scope="function")]
