export const API_BASE = "/api/v1";

export const SESSION_ENDED_MESSAGE =
  "Your session has ended. Please log in again.";
export const SERVER_UNREACHABLE_MESSAGE = "Can't reach the server.";
export const GENERIC_ERROR_MESSAGE =
  "Something went wrong on our side. Please try again.";

/** An API failure in the TRD §9 shape. `message` is always a user-facing sentence. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | null;
  readonly details: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    requestId: string | null = null,
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

export async function parseApiError(res: Response): Promise<ApiError> {
  const headerId = res.headers.get("X-Request-ID");
  let parsed: unknown;
  try {
    parsed = JSON.parse(await res.text());
  } catch {
    parsed = undefined;
  }
  if (isRecord(parsed) && isRecord(parsed.error)) {
    const e = parsed.error;
    if (typeof e.code === "string" && typeof e.message === "string") {
      return new ApiError(
        res.status,
        e.code,
        e.message,
        typeof e.request_id === "string" ? e.request_id : headerId,
        isRecord(e.details) ? e.details : {},
      );
    }
  }
  return new ApiError(
    res.status,
    "http_error",
    GENERIC_ERROR_MESSAGE,
    headerId,
    {},
  );
}

export function networkError(): ApiError {
  return new ApiError(0, "network_error", SERVER_UNREACHABLE_MESSAGE);
}

/** Runs fetch; a rejected request (offline, DNS, CORS) becomes the `network_error` ApiError. */
export async function fetchOrNetworkError(
  fetchImpl: typeof fetch | undefined,
  url: string,
  init: RequestInit,
): Promise<Response> {
  const doFetch = fetchImpl ?? globalThis.fetch.bind(globalThis);
  try {
    return await doFetch(url, init);
  } catch (e) {
    // A caller-initiated abort is a cancel, not an outage: let it through unchanged.
    if (
      init.signal?.aborted ||
      (e instanceof DOMException && e.name === "AbortError")
    )
      throw e;
    throw networkError();
  }
}

export function isApiError(e: unknown): e is ApiError {
  return e instanceof ApiError;
}
