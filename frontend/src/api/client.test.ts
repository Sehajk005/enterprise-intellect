import { afterEach, describe, expect, it, vi } from "vitest";
import { createFakeLocks } from "../test/fakeLocks";
import { createTokenStore } from "../auth/tokenStore";
import { createRefresher } from "../auth/refresh";
import { createApiClient } from "./client";
import { ApiError } from "./errors";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status });
}
function errBody(code: string, message: string, details = {}) {
  return { error: { code, message, request_id: "r", details } };
}
const unauthorized = () =>
  json(401, errBody("unauthorized", "Please log in to continue."));
const refreshOk = (token = "new") =>
  json(200, { access_token: token, expires_in: 900 });

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

function setup(handler: Handler, initialToken: string | null = "old") {
  const locks = createFakeLocks();
  const store = createTokenStore();
  if (initialToken) store.setAccessToken(initialToken);
  const calls: { url: string; init: RequestInit; headers: Headers }[] = [];
  const fetchImpl = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push({ url, init, headers: new Headers(init.headers) });
    return handler(url, init);
  }) as unknown as typeof fetch;
  const refresher = createRefresher({ fetchImpl, locks, store });
  const client = createApiClient({ fetchImpl, store, refresher });
  const refreshCalls = () =>
    calls.filter((c) => c.url === "/api/v1/auth/refresh");
  return { client, store, calls, locks, refreshCalls, fetchImpl };
}

function bearer(init: RequestInit) {
  return new Headers(init.headers).get("Authorization");
}

describe("api client", () => {
  it("FR-1.7-01 adds Authorization when a token is in memory, omits it when none", async () => {
    const a = setup(() => json(200, {}), "A1");
    await a.client.request("/chats");
    expect(a.calls[0].url).toBe("/api/v1/chats");
    expect(a.calls[0].headers.get("Authorization")).toBe("Bearer A1");
    const b = setup(() => json(200, {}), null);
    await b.client.request("/chats");
    expect(b.calls[0].headers.get("Authorization")).toBeNull();
  });

  it("FR-1.7-01 adds X-Admin-Token only on /admin paths with an admin token", async () => {
    const a = setup(() => json(200, {}));
    a.store.setAdminToken("T");
    await a.client.request("/admin/documents");
    await a.client.request("/chats");
    expect(a.calls[0].headers.get("X-Admin-Token")).toBe("T");
    expect(a.calls[1].headers.get("X-Admin-Token")).toBeNull();
    const b = setup(() => json(200, {}));
    await b.client.request("/admin/documents");
    expect(b.calls[0].headers.get("X-Admin-Token")).toBeNull();
  });

  it("AC-1.7-01 two parallel 401s trigger exactly one refresh and both retry", async () => {
    const s = setup((url, init) => {
      if (url === "/api/v1/auth/refresh") return refreshOk("new");
      if (bearer(init) === "Bearer new") return json(200, { ok: url });
      return unauthorized();
    });
    const [r1, r2] = await Promise.all([
      s.client.request("/chats"),
      s.client.request("/documents/1"),
    ]);
    expect(r1).toEqual({ ok: "/api/v1/chats" });
    expect(r2).toEqual({ ok: "/api/v1/documents/1" });
    expect(s.refreshCalls()).toHaveLength(1);
    expect(s.calls).toHaveLength(5);
    const retries = s.calls.filter((c) => c.url !== "/api/v1/auth/refresh");
    expect(
      retries.filter((c) => c.headers.get("Authorization") === "Bearer new"),
    ).toHaveLength(2);
    expect(s.locks.requested).toContain("ei-auth-refresh");
  });

  it("retries only once: 401 after a successful refresh is thrown, not refreshed again", async () => {
    const s = setup((url) =>
      url === "/api/v1/auth/refresh" ? refreshOk() : unauthorized(),
    );
    const err = (await s.client
      .request("/chats")
      .catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(401);
    expect(s.refreshCalls()).toHaveLength(1);
  });

  it("AC-1.7-01 failed refresh ends the session once and rejects with the session-ended message (error row 1)", async () => {
    const s = setup((url) =>
      url === "/api/v1/auth/refresh"
        ? json(
            401,
            errBody(
              "unauthorized",
              "Your session has ended. Please log in again.",
            ),
          )
        : unauthorized(),
    );
    s.store.setAdminToken("T");
    const events: string[] = [];
    s.store.subscribe((e) => events.push(e.type));
    const results = await Promise.all([
      s.client.request("/chats").catch((e: unknown) => e),
      s.client.request("/documents/1").catch((e: unknown) => e),
    ]);
    for (const err of results) {
      expect(err).toBeInstanceOf(ApiError);
      expect((err as ApiError).status).toBe(401);
      expect((err as ApiError).code).toBe("unauthorized");
      expect((err as ApiError).message).toBe(
        "Your session has ended. Please log in again.",
      );
    }
    expect(s.store.getAccessToken()).toBeNull();
    expect(s.store.getAdminToken()).toBeNull();
    expect(events.filter((e) => e === "session_ended")).toHaveLength(1);
  });

  it("wrong passkey 401 invalid_credentials is not refreshed and keeps the message (error row 2)", async () => {
    const s = setup(() =>
      json(
        401,
        errBody("invalid_credentials", "Incorrect passkey (3 attempts left)", {
          attempts_left: 3,
        }),
      ),
    );
    const err = (await s.client
      .request("/admin/unlock", { method: "POST", json: { passkey: "x" } })
      .catch((e: unknown) => e)) as ApiError;
    expect(s.refreshCalls()).toHaveLength(0);
    expect(s.calls).toHaveLength(1);
    expect(err.message).toBe("Incorrect passkey (3 attempts left)");
    expect(err.details.attempts_left).toBe(3);
  });

  it("auth:false requests send no Authorization and do not refresh on 401", async () => {
    const s = setup(() =>
      json(
        401,
        errBody("invalid_credentials", "Email or password is incorrect"),
      ),
    );
    const body = { email: "a@b.c", password: "pw" }; // pragma: allowlist secret
    const err = (await s.client
      .request("/auth/login", { method: "POST", json: body, auth: false })
      .catch((e: unknown) => e)) as ApiError;
    expect(s.calls[0].headers.get("Authorization")).toBeNull();
    expect(s.calls[0].headers.get("Content-Type")).toBe("application/json");
    expect(s.calls[0].init.body).toBe(JSON.stringify(body));
    expect(s.refreshCalls()).toHaveLength(0);
    expect(err.message).toBe("Email or password is incorrect");
  });

  it("a 401 for a stale token retries with the already-refreshed token without a new refresh", async () => {
    let release!: (r: Response) => void;
    let first = true;
    const s = setup((_url, init) => {
      if (first) {
        first = false;
        return new Promise<Response>((r) => (release = r));
      }
      return bearer(init) === "Bearer new"
        ? json(200, { done: true })
        : unauthorized();
    });
    const p = s.client.request("/chats");
    await new Promise<void>((r) => setTimeout(r, 0));
    s.store.setAccessToken("new");
    release(unauthorized());
    await expect(p).resolves.toEqual({ done: true });
    expect(s.refreshCalls()).toHaveLength(0);
    expect(s.calls[1].headers.get("Authorization")).toBe("Bearer new");
  });

  it("server 403 admin_session_required and 423 admin_locked pass through unchanged (error row 3, NFR-1.7-03)", async () => {
    const s = setup((url) =>
      url === "/api/v1/admin/documents"
        ? json(
            403,
            errBody("admin_session_required", "Unlock Admin Mode to continue."),
          )
        : json(
            423,
            errBody("admin_locked", "Admin Mode is locked for 15 minutes."),
          ),
    );
    s.store.setAdminToken("T");
    const e1 = (await s.client
      .request("/admin/documents")
      .catch((e: unknown) => e)) as ApiError;
    const e2 = (await s.client
      .request("/admin/unlock", { method: "POST", json: {} })
      .catch((e: unknown) => e)) as ApiError;
    expect(e1.code).toBe("admin_session_required");
    expect(e1.message).toBe("Unlock Admin Mode to continue.");
    expect(e2.code).toBe("admin_locked");
    expect(e2.message).toBe("Admin Mode is locked for 15 minutes.");
    expect(s.refreshCalls()).toHaveLength(0);
    expect(s.store.getAccessToken()).toBe("old");
    expect(s.store.getAdminToken()).toBe("T");
  });

  it("network failure on a request rejects with network_error and keeps the session", async () => {
    const s = setup(() => {
      throw new TypeError("Failed to fetch");
    });
    const err = (await s.client
      .request("/chats")
      .catch((e: unknown) => e)) as ApiError;
    expect(err.status).toBe(0);
    expect(err.message).toBe("Can't reach the server.");
    expect(s.store.getAccessToken()).toBe("old");
  });

  it("network failure of the refresh after a 401 keeps the session", async () => {
    const s = setup((url) => {
      if (url === "/api/v1/auth/refresh") throw new TypeError("down");
      return unauthorized();
    });
    const events: string[] = [];
    s.store.subscribe((e) => events.push(e.type));
    const err = (await s.client
      .request("/chats")
      .catch((e: unknown) => e)) as ApiError;
    expect(err.code).toBe("network_error");
    expect(s.store.getAccessToken()).toBe("old");
    expect(events).not.toContain("session_ended");
  });

  it("JSON body, 204 and base path", async () => {
    const s = setup((_url, init) =>
      init.method === "DELETE"
        ? new Response(null, { status: 204 })
        : json(200, { id: 1 }),
    );
    await expect(
      s.client.request("/chats/1", { method: "DELETE" }),
    ).resolves.toBeUndefined();
    await expect(s.client.request("/chats/1")).resolves.toEqual({ id: 1 });
    expect(s.calls.every((c) => c.url.startsWith("/api/v1"))).toBe(true);
  });

  it("an aborted request rejects with AbortError, not network_error", async () => {
    const ac = new AbortController();
    const s = setup(() => {
      ac.abort();
      throw new DOMException("aborted", "AbortError");
    });
    const err = await s.client
      .request("/chats", { signal: ac.signal })
      .catch((e: unknown) => e);
    expect(err).not.toBeInstanceOf(ApiError);
    expect((err as DOMException).name).toBe("AbortError");
  });

  it("an abort while the body is being read rejects with AbortError, not network_error", async () => {
    const ac = new AbortController();
    const s = setup(() => {
      const body = new ReadableStream({
        start(c) {
          ac.abort();
          c.error(new DOMException("aborted", "AbortError"));
        },
      });
      return new Response(body, { status: 200 });
    });
    const err = await s.client
      .request("/chats", { signal: ac.signal })
      .catch((e: unknown) => e);
    expect(err).not.toBeInstanceOf(ApiError);
    expect((err as DOMException).name).toBe("AbortError");
  });

  it("a 200 with a non-JSON body rejects with a generic ApiError, not SyntaxError", async () => {
    const s = setup(() => new Response("<!doctype html>", { status: 200 }));
    const err = await s.client.request("/chats").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).code).toBe("http_error");
    expect((err as ApiError).status).toBe(502);
  });

  it("a refresh that returns a different user's token ends the session and does not retry", async () => {
    const jwt = (sub: string) => `h.${btoa(JSON.stringify({ sub }))}.s`;
    const s = setup(
      (url) =>
        url === "/api/v1/auth/refresh" ? refreshOk(jwt("2")) : unauthorized(),
      jwt("1"),
    );
    const err = (await s.client
      .request("/chats")
      .catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(401);
    expect(s.store.getAccessToken()).toBeNull();
    expect(s.calls).toHaveLength(2);
  });

  it("two parallel 401s with a different user's refresh end the session once and never publish that token", async () => {
    const jwt = (sub: string) => `h.${btoa(JSON.stringify({ sub }))}.s`;
    const s = setup(
      (url) =>
        url === "/api/v1/auth/refresh" ? refreshOk(jwt("2")) : unauthorized(),
      jwt("1"),
    );
    const events: string[] = [];
    s.store.subscribe((e) => events.push(e.type));
    const results = await Promise.all([
      s.client.request("/a").catch((e: unknown) => e),
      s.client.request("/b").catch((e: unknown) => e),
    ]);
    results.forEach((r) => expect(r).toBeInstanceOf(ApiError));
    expect(events.filter((t) => t === "session_ended")).toHaveLength(1);
    expect(s.calls.some((c) => bearer(c.init)?.includes(jwt("2")))).toBe(false);
  });

  it("a 401 arriving after the session ended starts no refresh", async () => {
    const s = setup(() => unauthorized());
    const events: string[] = [];
    s.store.subscribe((e) => events.push(e.type));
    const p = s.client.request("/a").catch((e: unknown) => e);
    s.store.endSession();
    const err = await p;
    expect(err).toBeInstanceOf(ApiError);
    expect(s.refreshCalls()).toHaveLength(0);
    expect(events.filter((t) => t === "session_ended")).toHaveLength(1);
  });

  it("7 FR-1.7-05 an admin 403 admin_session_required signals the store once and still rejects", async () => {
    const forbidden = (code: string) => () =>
      json(403, errBody(code, "Unlock Admin Mode to continue."));
    // (a)
    const a = setup(forbidden("admin_session_required"));
    const evA: string[] = [];
    a.store.subscribe((e) => evA.push(e.type));
    const errA = await a.client
      .request("/admin/documents")
      .catch((e: unknown) => e);
    expect(errA).toMatchObject({
      status: 403,
      code: "admin_session_required",
      message: "Unlock Admin Mode to continue.",
    });
    expect(evA).toEqual(["admin_session_required"]);
    // (b)
    const b = setup(forbidden("forbidden"));
    const evB: string[] = [];
    b.store.subscribe((e) => evB.push(e.type));
    await b.client.request("/admin/documents").catch(() => undefined);
    expect(evB).toEqual([]);
    // (c)
    const c = setup(forbidden("admin_session_required"));
    const evC: string[] = [];
    c.store.subscribe((e) => evC.push(e.type));
    await c.client.request("/chats").catch(() => undefined);
    expect(evC).toEqual([]);
    // (d)
    let n = 0;
    const d = setup((url) => {
      if (url === "/api/v1/auth/refresh") return refreshOk();
      n += 1;
      return n === 1 ? unauthorized() : forbidden("admin_session_required")();
    });
    const evD: string[] = [];
    d.store.subscribe((e) => evD.push(e.type));
    await d.client.request("/admin/documents").catch(() => undefined);
    expect(evD).toEqual(["admin_session_required"]);
    const e = setup(forbidden("admin_session_required"));
    e.store.setAccessToken("A");
    e.store.setAdminToken("ADM1");
    const seen: unknown[] = [];
    e.store.subscribe((ev) => seen.push(ev));
    await e.client.request("/admin/documents").catch(() => undefined);
    expect(seen).toEqual([
      { type: "admin_session_required", sentAdminToken: "ADM1" },
    ]);
  });

  it("C1 FR-2.5-03 a formData body is sent as-is with no JSON Content-Type, plus Authorization and X-Admin-Token", async () => {
    const s = setup(() => json(202, {}));
    s.store.setAdminToken("T");
    const fd = new FormData();
    fd.append("category", "HR");
    await s.client.request("/admin/documents", {
      method: "POST",
      formData: fd,
    });
    expect(s.calls[0].init.body).toBe(fd);
    expect(s.calls[0].headers.get("Content-Type")).toBeNull();
    expect(s.calls[0].headers.get("Authorization")).toBe("Bearer old");
    expect(s.calls[0].headers.get("X-Admin-Token")).toBe("T");
    expect(s.calls[0].init.method).toBe("POST");
  });

  it("C2 formData is re-sent unchanged on the single retry after a 401 refresh", async () => {
    let n = 0;
    const s = setup((url) => {
      if (url === "/api/v1/auth/refresh") return refreshOk("new");
      n += 1;
      return n === 1 ? unauthorized() : json(200, {});
    });
    const fd = new FormData();
    fd.append("category", "HR");
    await s.client.request("/admin/documents", {
      method: "POST",
      formData: fd,
    });
    expect(s.refreshCalls()).toHaveLength(1);
    const sent = s.calls.filter((c) => c.url === "/api/v1/admin/documents");
    expect(sent).toHaveLength(2);
    expect(sent[1].init.body).toBe(fd);
    expect(sent[1].headers.get("Authorization")).toBe("Bearer new");
    expect(sent[1].headers.get("Content-Type")).toBeNull();
  });

  it("C3 Edge AC: a 403 admin_session_required on a multipart admin POST signals the store and rejects", async () => {
    const s = setup(() =>
      json(
        403,
        errBody("admin_session_required", "Unlock Admin Mode to continue."),
      ),
    );
    s.store.setAdminToken("ADM1");
    const seen: unknown[] = [];
    s.store.subscribe((ev) => seen.push(ev));
    const fd = new FormData();
    fd.append("category", "HR");
    const err = await s.client
      .request("/admin/documents", { method: "POST", formData: fd })
      .catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).code).toBe("admin_session_required");
    expect(seen).toEqual([
      { type: "admin_session_required", sentAdminToken: "ADM1" },
    ]);
  });
});

describe("api client stream()", () => {
  const sseOk = () =>
    new Response("event: done\ndata: {}\n\n", {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    });

  it("NFR-3.3-02 stream() POSTs with Authorization and returns the unread body", async () => {
    const s = setup(() => sseOk());
    const res = await s.client.stream("/chats/c1/messages", {
      method: "POST",
      json: { content: "hi" },
    });
    expect(s.calls[0].init.method).toBe("POST");
    expect(s.calls[0].headers.get("Authorization")).toBe("Bearer old");
    expect(s.calls[0].headers.get("Content-Type")).toBe("application/json");
    expect(s.calls[0].init.body).toBe('{"content":"hi"}');
    expect(res.bodyUsed).toBe(false);
  });

  it("stream() refreshes once on 401 and retries with the new token", async () => {
    let n = 0;
    const s = setup((url) => {
      if (url === "/api/v1/auth/refresh") return refreshOk("new");
      n += 1;
      return n === 1 ? unauthorized() : sseOk();
    });
    const res = await s.client.stream("/chats/c1/messages", {
      method: "POST",
      json: { content: "hi" },
    });
    expect(s.refreshCalls()).toHaveLength(1);
    const msgCalls = s.calls.filter((c) => c.url.endsWith("/messages"));
    expect(msgCalls).toHaveLength(2);
    expect(msgCalls[1].headers.get("Authorization")).toBe("Bearer new");
    expect(msgCalls[1].init.body).toBe('{"content":"hi"}');
    expect(res.status).toBe(200);
    expect(res.bodyUsed).toBe(false);
  });

  it("stream() throws the TRD 9 ApiError on a non-ok response", async () => {
    const msg = "This chat doesn't exist or you don't have access.";
    const s = setup(() => json(404, errBody("not_found", msg)));
    const err = await s.client
      .stream("/chats/c1/messages", { method: "POST", json: { content: "x" } })
      .catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(404);
    expect((err as ApiError).code).toBe("not_found");
    expect((err as ApiError).message).toBe(msg);
  });
});
