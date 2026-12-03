import { useEffect } from "react";
import { Navigate, Outlet } from "react-router";
import { AdminSessionBanner } from "@/components/admin/AdminSessionBanner";
import { FullPageLoader } from "@/components/layout/FullPageLoader";
import { ServerUnreachablePage } from "@/pages/ServerUnreachablePage";
import { useAdminMode } from "./useAdminMode";
import { useAuth } from "./useAuth";
import type { AuthStatus } from "./AuthContext";

/** Full page shown by both guards while the session is not yet known. */
function sessionGate(status: AuthStatus) {
  if (status === "loading") return <FullPageLoader />;
  if (status === "unreachable") return <ServerUnreachablePage />;
  return null;
}

/** Logged-in routes. Waits while the app-load refresh runs so a reload keeps its page. */
export function RequireAuth() {
  const { status } = useAuth();
  const gate = sessionGate(status);
  if (gate) return gate;
  return status === "anonymous" ? <Navigate to="/login" replace /> : <Outlet />;
}

/** Login and signup: a logged-in user is sent on to the app. */
export function PublicOnlyRoute() {
  const { status } = useAuth();
  const gate = sessionGate(status);
  if (gate) return gate;
  return status === "authenticated" ? (
    <Navigate to="/knowledge" replace />
  ) : (
    <Outlet />
  );
}

/** `/admin/*`: admin role plus an Admin Mode session, else the passkey dialog. Cosmetic: the server enforces. */
export function RequireAdmin() {
  const { user } = useAuth();
  const { active, requestUnlock } = useAdminMode();
  const isAdmin = user?.role === "admin";
  const needsUnlock = isAdmin && !active;
  useEffect(() => {
    if (needsUnlock) requestUnlock();
  }, [needsUnlock, requestUnlock]);
  if (!isAdmin) return <Navigate to="/knowledge" replace />;
  if (!active) return null;
  return (
    <div className="flex min-h-full flex-col">
      <AdminSessionBanner />
      <Outlet />
    </div>
  );
}
