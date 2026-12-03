import {
  startTransition,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useNavigate } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { logout as logoutRequest } from "../api/auth";
import { apiClient, type ApiClient } from "../api/client";
import { SESSION_ENDED_MESSAGE, isApiError } from "../api/errors";
import type { Me } from "../api/types";
import {
  AuthContext,
  type AuthContextValue,
  type AuthStatus,
  type LoginLocationState,
} from "./AuthContext";
import { refresher as defaultRefresher, type Refresher } from "./refresh";
import { tokenStore, type TokenStore } from "./tokenStore";

const LOGOUT_TIMEOUT_MS = 5_000;

interface Props {
  children: ReactNode;
  client?: ApiClient;
  store?: TokenStore;
  refresher?: Refresher;
}

export function AuthProvider({
  children,
  client = apiClient,
  store = tokenStore,
  refresher = defaultRefresher,
}: Props) {
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<Me | null>(null);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const bootstrapped = useRef(false);

  const failure = useCallback(
    (e: unknown) => {
      if (isApiError(e) && (e.status === 0 || e.status >= 500)) {
        setStatus("unreachable");
      } else {
        store.clear();
        setUser(null);
        setStatus("anonymous");
      }
    },
    [store],
  );

  const loadMe = useCallback(async () => {
    const me = await client.request<Me>("/auth/me");
    setUser(me);
    setStatus("authenticated");
  }, [client]);

  const startSession = useCallback(
    async (accessToken: string) => {
      store.setAccessToken(accessToken);
      try {
        await loadMe();
      } catch (e) {
        // Do not leave a live token in memory for a UI that is not authenticated.
        store.clear();
        throw e;
      }
    },
    [store, loadMe],
  );

  useEffect(() => {
    if (bootstrapped.current) return;
    bootstrapped.current = true;
    void (async () => {
      try {
        const token = await refresher.refresh();
        await startSession(token);
      } catch (e) {
        failure(e);
      }
    })();
  }, [refresher, startSession, failure]);

  useEffect(() => {
    return store.subscribe((event) => {
      if (event.type !== "session_ended") return;
      // Same (transition) priority as the router update below, so the route guard never renders
      // an anonymous user on a guarded URL and redirects without the notice.
      startTransition(() => {
        setUser(null);
        setStatus("anonymous");
      });
      queryClient.clear();
      navigate("/login", {
        replace: true,
        state: {
          notice: SESSION_ENDED_MESSAGE,
        } satisfies LoginLocationState,
      });
    });
  }, [store, queryClient, navigate]);

  const logout = useCallback(async () => {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), LOGOUT_TIMEOUT_MS);
    try {
      await Promise.race([
        logoutRequest(client, ctrl.signal),
        new Promise<never>((_, reject) =>
          ctrl.signal.addEventListener(
            "abort",
            () => reject(ctrl.signal.reason),
            { once: true },
          ),
        ),
      ]);
    } catch {
      // Best effort (Q3): local state is cleared even if the server call fails or hangs.
    } finally {
      clearTimeout(timer);
    }
    store.clear();
    setUser(null);
    setStatus("anonymous");
    queryClient.clear();
    navigate("/login", { replace: true });
  }, [client, store, queryClient, navigate]);

  const value = useMemo<AuthContextValue>(
    () => ({ status, user, startSession, logout }),
    [status, user, startSession, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
