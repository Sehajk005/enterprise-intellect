import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useLocation, useNavigate } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { setPasskey, unlockAdmin } from "../api/admin";
import { apiClient, type ApiClient } from "../api/client";
import { isApiError } from "../api/errors";
import { PasskeyDialog } from "../components/admin/PasskeyDialog";
import {
  AdminModeContext,
  type AdminModeContextValue,
  type UnlockReason,
} from "./AdminModeContext";
import { minutesLeft as toMinutesLeft } from "./passkey";
import { tokenStore, type TokenStore } from "./tokenStore";
import { useAuth } from "./useAuth";

interface Props {
  children: ReactNode;
  client?: ApiClient;
  store?: TokenStore;
}

export function AdminModeProvider({
  children,
  client = apiClient,
  store = tokenStore,
}: Props) {
  const { status, user } = useAuth();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  // Set by Exit: the guard must not reopen the dialog while the route change to /knowledge lands.
  const exiting = useRef(false);
  const queryClient = useQueryClient();

  const [active, setActive] = useState(false);
  const [expiresAt, setExpiresAt] = useState<number | null>(null);
  const [minutes, setMinutes] = useState<number | null>(null);
  const [dialog, setDialog] = useState<{ open: boolean; reason: UnlockReason }>(
    {
      open: false,
      reason: "button",
    },
  );
  const [passkeySet, setPasskeySet] = useState<boolean | null>(null);

  // Latest values for the store listener and callbacks without re-subscribing.
  const live = useRef({ status, user, dialogOpen: dialog.open });
  useEffect(() => {
    live.current = { status, user, dialogOpen: dialog.open };
  });

  const closeDialog = useCallback(
    () => setDialog((d) => ({ ...d, open: false })),
    [],
  );

  /** The admin token is gone (expired or rejected): stop the countdown and forget it. */
  const dropAdminToken = useCallback(() => {
    store.setAdminToken(null);
    setExpiresAt(null);
    setMinutes(null);
  }, [store]);

  const reset = useCallback(() => {
    setActive(false);
    setExpiresAt(null);
    setMinutes(null);
    closeDialog();
  }, [closeDialog]);

  useEffect(() => {
    return store.subscribe((event) => {
      if (event.type === "admin_session_required") {
        // A newer unlock already replaced the token this rejected request was sent with: ignore it.
        const current = store.getAdminToken();
        if (current !== null && current !== event.sentAdminToken) return;
        dropAdminToken();
        const { status: s, user: u, dialogOpen } = live.current;
        if (s === "authenticated" && u?.role === "admin" && !dialogOpen) {
          setDialog({ open: true, reason: "expired" });
        }
        return;
      }
      reset();
      setPasskeySet(null);
    });
  }, [store, reset, dropAdminToken]);

  // Countdown: one tick a second; React skips equal values so the tree re-renders once a minute.
  useEffect(() => {
    if (expiresAt === null) return;
    const id = setInterval(() => {
      const remaining = expiresAt - Date.now();
      if (remaining <= 0) {
        dropAdminToken();
      } else {
        // Same offset as at unlock (900 s shows 14), so exactly 60 s later it shows 13.
        setMinutes(toMinutesLeft(remaining - 1));
      }
    }, 1000);
    return () => clearInterval(id);
  }, [expiresAt, dropAdminToken]);

  useEffect(() => {
    if (!pathname.startsWith("/admin")) exiting.current = false;
  }, [pathname]);

  const enterAdminMode = useCallback(() => {
    exiting.current = false;
    if (
      store.getAdminToken() !== null &&
      expiresAt !== null &&
      expiresAt > Date.now()
    ) {
      navigate("/admin/documents");
      return;
    }
    setDialog({ open: true, reason: "button" });
  }, [store, expiresAt, navigate]);

  const requestUnlock = useCallback(() => {
    // Session ended or cleared: the guard is only re-rendering on its way to /login.
    if (exiting.current || store.getAccessToken() === null) return;
    setDialog((d) => (d.open ? d : { open: true, reason: "route" }));
  }, [store]);

  const exitAdminMode = useCallback(() => {
    exiting.current = true;
    store.setAdminToken(null);
    reset();
    navigate("/knowledge");
  }, [store, reset, navigate]);

  const mode = (passkeySet ?? user?.passkey_set ?? false) ? "unlock" : "set";
  const reason = dialog.reason;

  const submit = useCallback(
    async (passkey: string) => {
      const epoch = store.epoch();
      // Logout or session end while a call was in flight: touch no state, make no further call.
      const stale = () => store.epoch() !== epoch;
      if (mode === "set") {
        try {
          await setPasskey(passkey, client);
        } catch (e) {
          if (!stale() && isApiError(e) && e.status === 409)
            setPasskeySet(true);
          throw e;
        }
        if (stale()) return;
        setPasskeySet(true);
      }
      let out;
      try {
        out = await unlockAdmin(passkey, client);
      } catch (e) {
        if (!stale() && isApiError(e) && e.status === 409) setPasskeySet(false);
        throw e;
      }
      if (stale()) return;
      store.setAdminToken(out.admin_token);
      setExpiresAt(Date.now() + out.expires_in * 1000);
      setMinutes(toMinutesLeft(out.expires_in * 1000 - 1));
      setActive(true);
      closeDialog();
      if (reason === "button") navigate("/admin/documents");
      else if (reason === "expired")
        void queryClient.invalidateQueries({ queryKey: ["admin"] });
    },
    [store, client, mode, reason, navigate, queryClient, closeDialog],
  );

  const cancel = useCallback(() => {
    closeDialog();
    if (reason === "route") navigate("/knowledge", { replace: true });
  }, [reason, navigate, closeDialog]);

  const value = useMemo<AdminModeContextValue>(
    () => ({
      active,
      minutesLeft: minutes,
      enterAdminMode,
      requestUnlock,
      exitAdminMode,
    }),
    [active, minutes, enterAdminMode, requestUnlock, exitAdminMode],
  );

  return (
    <AdminModeContext.Provider value={value}>
      {children}
      {status === "authenticated" && user?.role === "admin" && (
        <PasskeyDialog
          open={dialog.open}
          mode={mode}
          onSubmit={submit}
          onCancel={cancel}
        />
      )}
    </AdminModeContext.Provider>
  );
}
