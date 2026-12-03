"""Admin console routes (TRD 9 Auth "Admin"): every route here needs an unlocked admin session.

/admin/passkey and /admin/unlock are NOT here: they live on admin_session.py (admin role only),
because an admin must reach them before having a session.

Register routes only with `@router.<method>` / `include_router`; `add_route`,
`add_websocket_route`, `mount` and `host` get neither the /admin prefix nor require_admin_session.
"""

from fastapi import APIRouter, Depends

from app.core.deps import AdminServiceDep, AdminSessionDep, require_admin_session
from app.schemas.admin import InviteIn, InviteOut

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin_session)])


@router.post("/invites", status_code=201, response_model=InviteOut)
async def create_invite(
    body: InviteIn, admin: AdminSessionDep, service: AdminServiceDep
) -> InviteOut:
    return await service.create_invite(admin, body.expires_in_days)
