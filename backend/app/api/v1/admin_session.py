"""Admin-role routes (TRD 9): set the passkey, unlock. Role check only, no admin session."""

from fastapi import APIRouter, Depends, Response, status

from app.core.deps import AdminSessionServiceDep, AdminUserDep, require_admin_role
from app.core.rate_limit import limit_unlock_attempts
from app.schemas.auth import AdminTokenOut, PasskeyIn

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin_role)])


@router.post("/passkey", status_code=status.HTTP_201_CREATED, response_class=Response)
async def set_passkey(
    body: PasskeyIn, admin: AdminUserDep, service: AdminSessionServiceDep
) -> Response:
    await service.set_passkey(admin, body.passkey)
    return Response(status_code=status.HTTP_201_CREATED)


@router.post("/unlock", response_model=AdminTokenOut, dependencies=[Depends(limit_unlock_attempts)])
async def unlock(
    body: PasskeyIn, admin: AdminUserDep, service: AdminSessionServiceDep
) -> AdminTokenOut:
    return await service.unlock(admin, body.passkey)
