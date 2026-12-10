import { refresher as defaultRefresher, type Refresher } from "../auth/refresh";
import { tokenStore, type TokenStore } from "../auth/tokenStore";
import {
  API_BASE,
  ApiError,
  GENERIC_ERROR_MESSAGE,
  networkError,
  SESSION_ENDED_MESSAGE,
  fetchOrNetworkError,
  isApiError,
  parseApiError,
} from "./errors";

export interface ApiRequestInit {
  method?: "GET" | "POST" | "PATCH" | "DELETE";
  json?: unknown;
  /** Multipart body (uploads). Sent as-is; never combined with `json`. */
  formData?: FormData;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  /** Default true. False for login and signup: no Authorization, no refresh on 401. */
  auth?: boolean;
}

export interface ApiClient {
  request<T>(path: string, init?: ApiRequestInit): Promise<T>;
  /** Like request(), but returns the ok Response with its body unread (SSE). */
  stream(path: string, init?: ApiRequestInit): Promise<Response>;
}

export function createApiClient(deps: {
  fetchImpl?: typeof fetch;
  store: TokenStore;
  refresher: Refresher;
}): ApiClient {
  const { store, refresher } = deps;

  const isAdminPath = (path: string) =>
    path === "/admin" || path.startsWith("/admin/");
  const adminTokenFor = (path: string) =>
    isAdminPath(path) ? store.getAdminToken() : null;

  async function send(
    path: string,
    init: ApiRequestInit,
    token: string | null,
  ): Promise<Response> {
    const headers: Record<string, string> = { ...init.headers };
    if (init.auth !== false && token)
      headers["Authorization"] = `Bearer ${token}`;
    const admin = adminTokenFor(path);
    if (admin) headers["X-Admin-Token"] = admin;
    const useJson = init.formData === undefined && init.json !== undefined;
    // With formData no Content-Type is set: fetch adds the multipart boundary itself.
    if (useJson) headers["Content-Type"] = "application/json";
    return fetchOrNetworkError(deps.fetchImpl, `${API_BASE}${path}`, {
      method: init.method ?? "GET",
      headers,
      body: init.formData ?? (useJson ? JSON.stringify(init.json) : undefined),
      signal: init.signal,
      credentials: "same-origin",
    });
  }

  /** An admin route said the Admin Mode session is missing: tell the store (once per failure). */
  function signalAdmin(
    path: string,
    err: ApiError,
    sentAdmin: string | null,
  ): void {
    if (
      err.status === 403 &&
      err.code === "admin_session_required" &&
      isAdminPath(path)
    ) {
      store.notifyAdminSessionRequired(sentAdmin);
    }
  }

  async function readBody<T>(res: Response, signal?: AbortSignal): Promise<T> {
    if (res.status === 204) return undefined as T;
    let text: string;
    try {
      text = await res.text();
    } catch {
      signal?.throwIfAborted();
      throw networkError();
    }
    if (!text) return undefined as T;
    try {
      return JSON.parse(text) as T;
    } catch {
      throw new ApiError(
        502,
        "http_error",
        GENERIC_ERROR_MESSAGE,
        res.headers.get("X-Request-ID"),
      );
    }
  }

  /** Reuses a token another request already refreshed, else runs the shared refresh. */
  async function freshToken(sentToken: string | null): Promise<string> {
    const current = store.getAccessToken();
    if (current !== null && current !== sentToken) return current;
    // The session already ended: do not start a new refresh (and a second session_ended).
    if (sentToken !== null && current === null) {
      throw new ApiError(401, "unauthorized", SESSION_ENDED_MESSAGE);
    }
    try {
      return await refresher.refresh();
    } catch (e) {
      if (isApiError(e) && e.status >= 400 && e.status < 500) {
        store.endSession();
        throw new ApiError(
          401,
          "unauthorized",
          SESSION_ENDED_MESSAGE,
          e.requestId,
          {},
        );
      }
      throw e;
    }
  }

  /** Sends the request, refreshes once on 401, and returns an ok response or throws. */
  async function fetchOk(
    path: string,
    init: ApiRequestInit,
  ): Promise<Response> {
    const sentToken = init.auth === false ? null : store.getAccessToken();
    const sentAdmin = adminTokenFor(path);
    const res = await send(path, init, sentToken);
    if (res.ok) return res;

    const err = await parseApiError(res);
    init.signal?.throwIfAborted();
    signalAdmin(path, err, sentAdmin);
    if (
      res.status !== 401 ||
      init.auth === false ||
      err.code === "invalid_credentials"
    ) {
      throw err;
    }

    // First 401: get a fresh token (shared refresh) and retry exactly once.
    const token = await freshToken(sentToken);
    init.signal?.throwIfAborted();
    const retrySentAdmin = adminTokenFor(path);
    const retry = await send(path, init, token);
    if (retry.ok) return retry;
    const retryErr = await parseApiError(retry);
    init.signal?.throwIfAborted();
    signalAdmin(path, retryErr, retrySentAdmin);
    throw retryErr;
  }

  async function request<T>(
    path: string,
    init: ApiRequestInit = {},
  ): Promise<T> {
    return readBody<T>(await fetchOk(path, init), init.signal);
  }

  async function stream(
    path: string,
    init: ApiRequestInit = {},
  ): Promise<Response> {
    return fetchOk(path, init);
  }

  return { request, stream };
}

export const apiClient: ApiClient = createApiClient({
  store: tokenStore,
  refresher: defaultRefresher,
});
export const apiFetch: ApiClient["request"] = apiClient.request;
