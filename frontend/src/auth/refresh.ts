import {
  API_BASE,
  ApiError,
  GENERIC_ERROR_MESSAGE,
  SESSION_ENDED_MESSAGE,
  fetchOrNetworkError,
  parseApiError,
} from "../api/errors";
import type { TokenOut } from "../api/types";
import { subOf } from "./jwt";
import { tokenStore, type TokenStore } from "./tokenStore";

export const REFRESH_LOCK_NAME = "ei-auth-refresh";

export interface LockLike {
  request<T>(name: string, cb: () => Promise<T>): Promise<T>;
}

export interface RefresherDeps {
  fetchImpl?: typeof fetch;
  locks?: LockLike | null;
  store: TokenStore;
}

export interface Refresher {
  refresh(): Promise<string>;
}

export function createRefresher(deps: RefresherDeps): Refresher {
  const { store } = deps;
  let pending: Promise<string> | null = null;

  // The session was cleared (logout, session end) after this refresh started: its result belongs
  // to a session that no longer exists. Not an ApiError, so freshToken() rethrows it without
  // calling endSession(), which would otherwise end a different user's new session.
  const sessionChanged = () =>
    new DOMException("Session changed during refresh", "AbortError");

  const call = async (): Promise<string> => {
    const startedAt = store.epoch();
    const res = await fetchOrNetworkError(
      deps.fetchImpl,
      `${API_BASE}/auth/refresh`,
      {
        method: "POST",
        credentials: "same-origin",
      },
    );
    if (store.epoch() !== startedAt) throw sessionChanged();
    if (!res.ok) throw await parseApiError(res);
    let body: unknown;
    try {
      body = await res.json();
    } catch {
      throw new ApiError(502, "http_error", GENERIC_ERROR_MESSAGE);
    }
    const token = (body as Partial<TokenOut> | null)?.access_token;
    if (typeof token !== "string" || !token) {
      throw new ApiError(502, "http_error", GENERIC_ERROR_MESSAGE);
    }
    if (store.epoch() !== startedAt) throw sessionChanged();
    const prev = store.getAccessToken();
    if (prev !== null && subOf(prev) !== subOf(token)) {
      // The refresh cookie is shared by all tabs: another user logged in elsewhere.
      throw new ApiError(401, "unauthorized", SESSION_ENDED_MESSAGE);
    }
    store.setAccessToken(token);
    return token;
  };

  return {
    refresh() {
      if (pending) return pending;
      const locks = deps.locks ?? null;
      const run = locks ? locks.request(REFRESH_LOCK_NAME, call) : call();
      const p = run.finally(() => {
        if (pending === p) pending = null;
      });
      pending = p;
      return p;
    },
  };
}

function browserLocks(): LockLike | null {
  if (typeof navigator !== "undefined" && "locks" in navigator) {
    const lm = navigator.locks;
    return { request: (name, cb) => lm.request(name, cb) };
  }
  return null;
}

export const refresher: Refresher = createRefresher({
  locks: browserLocks(),
  store: tokenStore,
});
