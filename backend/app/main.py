"""App factory, middleware, routers. Fully populated in phase 1; ping lives here for 0.4."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1.admin import router as admin_router
from app.api.v1.admin_session import router as admin_session_router
from app.api.v1.auth import router as auth_router
from app.api.v1.health import router as health_router
from app.api.v1.ping import router as ping_router
from app.core.config import get_settings
from app.core.db import build_engine, build_sessionmaker
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestIdMiddleware
from app.providers import get_vector_index


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    await app.state.db_engine.dispose()
    await app.state.vector_index.aclose()


def create_app() -> FastAPI:
    # Fail at startup, with a readable ConfigError, if the configuration is missing or invalid.
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(title="Enterprise Intellect", lifespan=_lifespan)
    app.state.settings = settings
    app.state.db_engine = build_engine(settings)
    app.state.db_sessionmaker = build_sessionmaker(app.state.db_engine)
    app.state.vector_index = get_vector_index(settings)
    register_exception_handlers(app)
    app.add_middleware(RequestIdMiddleware)
    app.include_router(ping_router, prefix="/api/v1")
    app.include_router(health_router, prefix="/api/v1")
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(admin_session_router, prefix="/api/v1")
    app.include_router(admin_router, prefix="/api/v1")
    return app


app = create_app()
