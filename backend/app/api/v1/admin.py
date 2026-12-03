"""Admin console routes (TRD 9 Auth "Admin"): every route here needs an unlocked admin session.

/admin/passkey and /admin/unlock are NOT here: they live on admin_session.py (admin role only),
because an admin must reach them before having a session.

Register routes only with `@router.<method>` / `include_router`; `add_route`,
`add_websocket_route`, `mount` and `host` get neither the /admin prefix nor require_admin_session.
"""

from fastapi import APIRouter, Depends

from app.core.deps import require_admin_session

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin_session)])
