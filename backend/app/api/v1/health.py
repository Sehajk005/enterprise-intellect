"""GET /api/v1/health: public liveness of dependencies (Postgres and Pinecone)."""

import functools
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.db import ping_database
from app.schemas.health import HealthOut
from app.services.health import HealthService

router = APIRouter()


def get_health_service(request: Request) -> HealthService:
    engine: AsyncEngine = request.app.state.db_engine
    return HealthService(
        db_probe=functools.partial(ping_database, engine),
        vector_probe=request.app.state.vector_index.describe_index_stats,
    )


@router.get(
    "/health",
    response_model=HealthOut,
    responses={503: {"model": HealthOut, "description": "A dependency is down"}},
)
async def health(
    response: Response,
    service: Annotated[HealthService, Depends(get_health_service)],
) -> HealthOut:
    result = await service.check()
    if not result.healthy:
        response.status_code = 503
    return result
