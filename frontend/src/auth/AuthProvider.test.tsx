import { StrictMode, useEffect, type ReactNode } from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createFakeLocks } from "../test/fakeLocks";
import { createApiClient } from "../api/client";
import type { ApiClient } from "../api/client";
import { createTokenStore } from "./tokenStore";
import { createRefresher } from "./refresh";
import { AuthProvider } from "./AuthProvider";
import { useAuth } from "./useAuth";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status });
}
const errBody = (code: string, message: string) => ({
  error: { code, message, request_id: "r", details: {} },
});
const ME = {
  id: "u1",
  email: "admin@example.com",
  role: "admin",
  organization_id: "o1",
  organization_name: "Org",
  passkey_set: true,
  must_change_password: false,
};
const refreshOk = (t = "A1") => json(200, { access_token: t, expires_in: 900 });
const refresh401 = () =>
  json(
    401,
    errBody("unauthorized", "Your session has ended. Please log in again."),
  );

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

function setup(handler: Handler) {
  const locks = createFakeLocks();
  const store = createTokenStore();
  const calls: { url: string; headers: Headers }[] = [];
  const fetchImpl = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push({ url, headers: new Headers(init.headers) });
    return handler(url, init);
  }) as unknown as typeof fetch;
  const refresher = createRefresher({ fetchImpl, locks, store });
  const client = createApiClient({ fetchImpl, store, refresher });
  const queryClient = new QueryClient();
  return { locks, store, calls, refresher, client, queryClient };
}

let captured: ReturnType<typeof useAuth> | null = null;
let clientForProbe: ApiClient | null = null;

function Probe() {
  const auth = useAuth();
  const loc = useLocation();
  useEffect(() => {
    captured = auth;
  });
  const state = loc.state as { notice?: string } | null;
  return (
    <div>
      <span data-testid="status">{auth.status}</span>
      <span data-testid="email">{auth.user?.email ?? ""}</span>
      <span data-testid="path">{loc.pathname}</span>
      <span data-testid="notice">{state?.notice ?? ""}</span>
    </div>
  );
}

function renderApp(
  s: ReturnType<typeof setup>,
  { route = "/knowledge", strict = false } = {},
) {
  clientForProbe = s.client;
  const Wrap = ({ children }: { children: ReactNode }) =>
    strict ? <StrictMode>{children}</StrictMode> : <>{children}</>;
  return render(
    <Wrap>
      <QueryClientProvider client={s.queryClient}>
        <MemoryRouter initialEntries={[route]}>
          <AuthProvider
            client={s.client}
            store={s.store}
            refresher={s.refresher}
          >
            <Routes>
              <Route path="*" element={<Probe />} />
            </Routes>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    </Wrap>,
  );
}

const status = () => screen.getByTestId("status").textContent;

describe("AuthProvider", () => {
  it("useAuth outside AuthProvider throws a clear error", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    expect(() => render(<Probe />)).toThrow(
      "useAuth must be used inside AuthProvider",
    );
  });

  it("FR-1.7-02 / FR-1.7-08 app load restores the session through the lock", async () => {
    const s = setup((url) =>
      url === "/api/v1/auth/refresh" ? refreshOk("A1") : json(200, ME),
    );
    renderApp(s);
    expect(status()).toBe("loading");
    await waitFor(() => expect(status()).toBe("authenticated"));
    expect(screen.getByTestId("email").textContent).toBe("admin@example.com");
    const me = s.calls.find((c) => c.url === "/api/v1/auth/me");
    expect(me?.headers.get("Authorization")).toBe("Bearer A1");
    expect(s.locks.requested[0]).toBe("ei-auth-refresh");
  });

  it("app load with no valid cookie becomes anonymous without navigating or showing a notice", async () => {
    const s = setup(() => refresh401());
    renderApp(s, { route: "/knowledge" });
    await waitFor(() => expect(status()).toBe("anonymous"));
    expect(screen.getByTestId("email").textContent).toBe("");
    expect(screen.getByTestId("path").textContent).toBe("/knowledge");
    expect(screen.getByTestId("notice").textContent).toBe("");
    expect(s.calls.some((c) => c.url === "/api/v1/auth/me")).toBe(false);
  });

  it("Edge: backend unreachable on load sets status unreachable", async () => {
    const a = setup(() => {
      throw new TypeError("down");
    });
    const first = renderApp(a);
    await waitFor(() => expect(status()).toBe("unreachable"));
    expect(screen.getByTestId("email").textContent).toBe("");
    first.unmount();
    const b = setup(
      () => new Response("<html>Bad Gateway</html>", { status: 502 }),
    );
    renderApp(b);
    await waitFor(() => expect(status()).toBe("unreachable"));
    expect(screen.getByTestId("email").textContent).toBe("");
  });

  it("AC-1.7-01 failed refresh mid-session clears state and goes to /login with the notice (error row 1)", async () => {
    let refreshes = 0;
    const s = setup((url) => {
      if (url === "/api/v1/auth/refresh") {
        refreshes++;
        return refreshes === 1 ? refreshOk("A1") : refresh401();
      }
      if (url === "/api/v1/auth/me") return json(200, ME);
      return json(401, errBody("unauthorized", "Please log in to continue."));
    });
    renderApp(s, { route: "/knowledge" });
    await waitFor(() => expect(status()).toBe("authenticated"));
    s.queryClient.setQueryData(["chats", "kb"], [{ id: 1 }]);
    await act(async () => {
      await clientForProbe!.request("/chats").catch(() => undefined);
    });
    await waitFor(() => expect(status()).toBe("anonymous"));
    expect(screen.getByTestId("email").textContent).toBe("");
    expect(s.store.getAccessToken()).toBeNull();
    expect(s.store.getAdminToken()).toBeNull();
    expect(s.queryClient.getQueryData(["chats", "kb"])).toBeUndefined();
    expect(screen.getByTestId("path").textContent).toBe("/login");
    expect(screen.getByTestId("notice").textContent).toBe(
      "Your session has ended. Please log in again.",
    );
  });

  it("StrictMode app load makes exactly one refresh call", async () => {
    let release!: (r: Response) => void;
    const s = setup((url) => {
      if (url === "/api/v1/auth/refresh")
        return new Promise<Response>((r) => (release = r));
      return json(200, ME);
    });
    renderApp(s, { strict: true });
    await waitFor(() => expect(release).toBeDefined());
    await act(async () => {
      release(refreshOk("A1"));
    });
    await waitFor(() => expect(status()).toBe("authenticated"));
    expect(
      s.calls.filter((c) => c.url === "/api/v1/auth/refresh"),
    ).toHaveLength(1);
  });

  it("NFR-1.7-01 no token ever reaches Web Storage or document.cookie", async () => {
    const spy = vi.spyOn(Storage.prototype, "setItem");
    let refreshes = 0;
    const s = setup((url, init) => {
      if (url === "/api/v1/auth/refresh") {
        refreshes++;
        return refreshOk(refreshes === 1 ? "A1" : "A2");
      }
      if (url === "/api/v1/auth/me") return json(200, ME);
      return new Headers(init.headers).get("Authorization") === "Bearer A2"
        ? json(200, {})
        : json(401, errBody("unauthorized", "Please log in to continue."));
    });
    renderApp(s);
    await waitFor(() => expect(status()).toBe("authenticated"));
    s.store.setAdminToken("T");
    await act(async () => {
      await clientForProbe!.request("/admin/documents");
    });
    expect(refreshes).toBe(2);
    expect(spy).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    expect(document.cookie).not.toContain("A1");
    expect(document.cookie).not.toContain("T");
  });

  it("/auth/me failing after a good refresh leaves the app anonymous", async () => {
    let refreshes = 0;
    const s = setup((url) => {
      if (url === "/api/v1/auth/refresh") {
        refreshes++;
        return refreshes === 1 ? refreshOk("A1") : refresh401();
      }
      return json(401, errBody("unauthorized", "Please log in to continue."));
    });
    renderApp(s);
    await waitFor(() => expect(status()).toBe("anonymous"));
    expect(s.store.getAccessToken()).toBeNull();
  });

  it("a 200 /auth/me with a non-JSON body on load is unreachable, not a logout", async () => {
    const s = setup((url) =>
      url === "/api/v1/auth/refresh"
        ? refreshOk("A1")
        : new Response("<html>oops</html>", { status: 200 }),
    );
    renderApp(s);
    await waitFor(() => expect(status()).toBe("unreachable"));
    expect(screen.getByTestId("email").textContent).toBe("");
    expect(screen.getByTestId("path").textContent).toBe("/knowledge");
  });

  it("startSession stores the token and loads /auth/me (used by login in 1.7.2)", async () => {
    const s = setup((url) =>
      url === "/api/v1/auth/refresh" ? refresh401() : json(200, ME),
    );
    renderApp(s);
    await waitFor(() => expect(status()).toBe("anonymous"));
    await act(async () => {
      await captured!.startSession("L1");
    });
    await waitFor(() => expect(status()).toBe("authenticated"));
    const me = s.calls.filter((c) => c.url === "/api/v1/auth/me");
    expect(me[me.length - 1].headers.get("Authorization")).toBe("Bearer L1");
    expect(s.store.getAccessToken()).toBe("L1");
  });

  it("startSession clears the in-memory token when /auth/me fails (WR-04)", async () => {
    const s = setup((url) =>
      url === "/api/v1/auth/refresh"
        ? refresh401()
        : json(500, errBody("internal_error", "Something went wrong.")),
    );
    renderApp(s);
    await waitFor(() => expect(status()).toBe("anonymous"));
    let thrown: unknown = null;
    await act(async () => {
      await captured!.startSession("L1").catch((e: unknown) => {
        thrown = e;
      });
    });
    expect(thrown).not.toBeNull();
    expect(s.store.getAccessToken()).toBeNull();
    expect(status()).toBe("anonymous");
  });

  it("FR-1.7-07 logout calls POST /auth/logout, clears both tokens and the query cache, and shows /login", async () => {
    const s = setup((url) => {
      if (url === "/api/v1/auth/refresh") return refreshOk("A1");
      if (url === "/api/v1/auth/me") return json(200, ME);
      if (url === "/api/v1/auth/logout")
        return new Response(null, { status: 204 });
      return json(404, {});
    });
    renderApp(s, { route: "/knowledge" });
    await waitFor(() => expect(status()).toBe("authenticated"));
    s.store.setAdminToken("ADM");
    s.queryClient.setQueryData(["x"], 1);
    await act(async () => {
      await captured!.logout();
    });
    const outs = s.calls.filter((c) => c.url === "/api/v1/auth/logout");
    expect(outs).toHaveLength(1);
    expect(outs[0].headers.get("Authorization")).toBe("Bearer A1");
    expect(s.store.getAccessToken()).toBeNull();
    expect(s.store.getAdminToken()).toBeNull();
    expect(status()).toBe("anonymous");
    expect(screen.getByTestId("email").textContent).toBe("");
    expect(s.queryClient.getQueryCache().getAll().length).toBe(0);
    expect(screen.getByTestId("path").textContent).toBe("/login");
    expect(screen.getByTestId("notice").textContent).toBe("");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it.each([
    ["network error", () => Promise.reject(new TypeError("down"))],
    ["500 html", () => new Response("<html>Bad</html>", { status: 500 })],
  ])(
    "logout still clears local state when the server call fails (%s)",
    async (_n, failing) => {
      const s = setup((url) => {
        if (url === "/api/v1/auth/refresh") return refreshOk("A1");
        if (url === "/api/v1/auth/me") return json(200, ME);
        return failing();
      });
      renderApp(s, { route: "/knowledge" });
      await waitFor(() => expect(status()).toBe("authenticated"));
      s.store.setAdminToken("ADM");
      s.queryClient.setQueryData(["x"], 1);
      await act(async () => {
        await expect(captured!.logout()).resolves.toBeUndefined();
      });
      expect(s.store.getAccessToken()).toBeNull();
      expect(s.store.getAdminToken()).toBeNull();
      expect(status()).toBe("anonymous");
      expect(s.queryClient.getQueryCache().getAll().length).toBe(0);
      expect(screen.getByTestId("path").textContent).toBe("/login");
      expect(screen.getByTestId("notice").textContent).toBe("");
    },
  );
  it("WR-01 logout clears local state after the timeout when the server call hangs", async () => {
    const s = setup((url) => {
      if (url === "/api/v1/auth/refresh") return refreshOk("A1");
      if (url === "/api/v1/auth/me") return json(200, ME);
      return new Promise<Response>(() => undefined);
    });
    renderApp(s, { route: "/knowledge" });
    await waitFor(() => expect(status()).toBe("authenticated"));
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      let done = false;
      let p: Promise<void> = Promise.resolve();
      await act(async () => {
        p = captured!.logout().then(() => {
          done = true;
        });
        await vi.advanceTimersByTimeAsync(4_900);
      });
      expect(done).toBe(false);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200);
        await p;
      });
    } finally {
      vi.useRealTimers();
    }
    expect(s.store.getAccessToken()).toBeNull();
    expect(status()).toBe("anonymous");
    expect(screen.getByTestId("path").textContent).toBe("/login");
  });
});
