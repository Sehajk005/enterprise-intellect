import { afterEach, describe, expect, it, vi } from "vitest";
import { createFakeLocks, passThroughLocks } from "../test/fakeLocks";
import { ApiError } from "../api/errors";
import { createTokenStore } from "./tokenStore";
import { createRefresher, REFRESH_LOCK_NAME } from "./refresh";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status });
}
const tick = () => new Promise<void>((r) => setTimeout(r, 0));

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

describe("refresher", () => {
  it("refresh posts with the cookie only and stores the new token", async () => {
    const store = createTokenStore();
    const fetchImpl = vi.fn(async () =>
      json(200, { access_token: "A2", expires_in: 900 }),
    );
    const r = createRefresher({
      fetchImpl: fetchImpl as unknown as typeof fetch,
      locks: createFakeLocks(),
      store,
    });
    await expect(r.refresh()).resolves.toBe("A2");
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [
      string,
      RequestInit,
    ];
    expect(url).toBe("/api/v1/auth/refresh");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("same-origin");
    expect(new Headers(init.headers).get("Authorization")).toBeNull();
    expect(store.getAccessToken()).toBe("A2");
  });

  it("FR-1.7-08 refresh runs inside navigator.locks 'ei-auth-refresh'", async () => {
    const locks = createFakeLocks({ manual: true });
    const fetchImpl = vi.fn(async () =>
      json(200, { access_token: "A2", expires_in: 900 }),
    );
    const r = createRefresher({
      fetchImpl: fetchImpl as unknown as typeof fetch,
      locks,
      store: createTokenStore(),
    });
    const p = r.refresh();
    await tick();
    expect(locks.requested).toEqual([REFRESH_LOCK_NAME]);
    expect(REFRESH_LOCK_NAME).toBe("ei-auth-refresh");
    expect(fetchImpl).not.toHaveBeenCalled();
    locks.grant();
    await expect(p).resolves.toBe("A2");
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("AC-1.7-01 concurrent refresh calls in one tab share one request", async () => {
    const d = deferred<Response>();
    const fetchImpl = vi.fn(() => d.promise);
    const r = createRefresher({
      fetchImpl: fetchImpl as unknown as typeof fetch,
      locks: createFakeLocks(),
      store: createTokenStore(),
    });
    const ps = [r.refresh(), r.refresh(), r.refresh()];
    await tick();
    d.resolve(json(200, { access_token: "A2", expires_in: 900 }));
    expect(await Promise.all(ps)).toEqual(["A2", "A2", "A2"]);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    fetchImpl.mockImplementation(async () =>
      json(200, { access_token: "A3", expires_in: 900 }),
    );
    await expect(r.refresh()).resolves.toBe("A3");
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("failed refresh rejects with the server error and does not clear the store", async () => {
    const store = createTokenStore();
    store.setAccessToken("A1");
    const fetchImpl = vi.fn(async () =>
      json(401, {
        error: {
          code: "unauthorized",
          message: "Your session has ended. Please log in again.",
          request_id: "r",
          details: {},
        },
      }),
    );
    const r = createRefresher({
      fetchImpl: fetchImpl as unknown as typeof fetch,
      locks: createFakeLocks(),
      store,
    });
    const err = await r.refresh().catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(401);
    expect((err as ApiError).message).toBe(
      "Your session has ended. Please log in again.",
    );
    expect(store.getAccessToken()).toBe("A1");
    await r.refresh().catch(() => undefined);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("network failure during refresh rejects with network_error", async () => {
    const fetchImpl = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    });
    const r = createRefresher({
      fetchImpl: fetchImpl as unknown as typeof fetch,
      locks: createFakeLocks(),
      store: createTokenStore(),
    });
    const err = (await r.refresh().catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(0);
    expect(err.code).toBe("network_error");
    expect(err.message).toBe("Can't reach the server.");
  });

  it("without navigator.locks the refresh still runs, single-flight", async () => {
    const fetchImpl = vi.fn(async () =>
      json(200, { access_token: "A2", expires_in: 900 }),
    );
    const r = createRefresher({
      fetchImpl: fetchImpl as unknown as typeof fetch,
      locks: null,
      store: createTokenStore(),
    });
    expect(await Promise.all([r.refresh(), r.refresh()])).toEqual(["A2", "A2"]);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("AC-1.7-06 two tabs whose tokens expire together refresh one after another and both stay logged in", async () => {
    function build(locks: {
      request<T>(name: string, cb: () => Promise<T>): Promise<T>;
    }) {
      let validCookie = "c1";
      let jar = "c1";
      let n = 1;
      let inFlight = 0;
      let maxInFlight = 0;
      const cookiesRead: string[] = [];
      const fetchImpl = async () => {
        inFlight++;
        maxInFlight = Math.max(maxInFlight, inFlight);
        const cookie = jar;
        cookiesRead.push(cookie);
        await tick();
        await tick();
        inFlight--;
        if (cookie === validCookie) {
          n++;
          validCookie = `c${n}`;
          jar = `c${n}`;
          return json(200, { access_token: `tok-${n}`, expires_in: 900 });
        }
        return json(401, {
          error: {
            code: "unauthorized",
            message: "Your session has ended. Please log in again.",
            request_id: "r",
            details: {},
          },
        });
      };
      const mk = () =>
        createRefresher({
          fetchImpl: fetchImpl as unknown as typeof fetch,
          locks,
          store: createTokenStore(),
        });
      return { a: mk(), b: mk(), cookiesRead, max: () => maxInFlight };
    }

    const serial = build(createFakeLocks());
    const [ta, tb] = await Promise.all([
      serial.a.refresh(),
      serial.b.refresh(),
    ]);
    expect(ta).not.toBe(tb);
    expect(serial.max()).toBe(1);
    expect(serial.cookiesRead[1]).toBe("c2");

    const racy = build(passThroughLocks);
    const results = await Promise.allSettled([
      racy.a.refresh(),
      racy.b.refresh(),
    ]);
    const rejected = results.filter((r) => r.status === "rejected");
    expect(rejected).toHaveLength(1);
    expect(
      ((rejected[0] as PromiseRejectedResult).reason as ApiError).status,
    ).toBe(401);
  });
});

describe("refresher: session cleared while a refresh is in flight (WR-02)", () => {
  async function inFlight(store: ReturnType<typeof createTokenStore>) {
    const gate = deferred<Response>();
    const fetchImpl = vi.fn(() => gate.promise);
    const r = createRefresher({
      fetchImpl: fetchImpl as unknown as typeof fetch,
      locks: null,
      store,
    });
    const p = r.refresh();
    p.catch(() => undefined); // asserted below; avoid an unhandled-rejection warning in between
    await tick();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    return { gate, p };
  }

  it("a 200 that lands after the store was cleared is dropped, not written back", async () => {
    const store = createTokenStore();
    const { gate, p } = await inFlight(store);
    store.clear(); // logout (for example after its 5 s timeout)
    gate.resolve(json(200, { access_token: "LATE", expires_in: 900 }));
    await expect(p).rejects.toMatchObject({ name: "AbortError" });
    expect(store.getAccessToken()).toBeNull();
  });

  it("a late 401 after a clear is an abort, not an ApiError that would end the next session", async () => {
    const store = createTokenStore();
    const { gate, p } = await inFlight(store);
    store.clear();
    store.setAccessToken("B"); // another user logs in before the stale refresh settles
    gate.resolve(json(401, { error: { code: "unauthorized", message: "no" } }));
    const err: unknown = await p.catch((e: unknown) => e);
    expect(err).not.toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ name: "AbortError" });
    expect(store.getAccessToken()).toBe("B");
  });

  it("a refresh that finishes with no session change still stores its token", async () => {
    const store = createTokenStore();
    const { gate, p } = await inFlight(store);
    gate.resolve(json(200, { access_token: "A2", expires_in: 900 }));
    await expect(p).resolves.toBe("A2");
    expect(store.getAccessToken()).toBe("A2");
  });
});
