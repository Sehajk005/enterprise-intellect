import { useEffect } from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createApiClient } from "@/api/client";
import { createFakeLocks } from "@/test/fakeLocks";
import App from "@/App";
import { AuthProvider } from "./AuthProvider";
import { AdminModeProvider } from "./AdminModeProvider";
import { createRefresher } from "./refresh";
import { createTokenStore } from "./tokenStore";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status });
const errBody = (code: string, message: string, details = {}) => ({
  error: { code, message, request_id: "r", details },
});
const ME_ADMIN = {
  id: "u1",
  email: "admin@example.com",
  role: "admin",
  organization_id: "o1",
  organization_name: "Org",
  passkey_set: true,
  must_change_password: false,
};
const ME_ADMIN_NEW = { ...ME_ADMIN, passkey_set: false };
const ME_USER = { ...ME_ADMIN, role: "user", email: "user@example.com" };

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;
type Calls = { url: string; init: RequestInit }[];

let nav: ReturnType<typeof useNavigate> | null = null;
const paths: string[] = [];

function Probe() {
  const loc = useLocation();
  const navigate = useNavigate();
  useEffect(() => {
    nav = navigate;
    paths.push(loc.pathname);
  });
  const state = loc.state as { notice?: string } | null;
  return (
    <div>
      <span data-testid="path">{loc.pathname}</span>
      <span data-testid="notice">{state?.notice ?? ""}</span>
    </div>
  );
}

function adminHandler(
  me: unknown,
  over: Record<string, Handler> = {},
): Handler {
  const base: Record<string, Handler> = {
    "/api/v1/auth/refresh": () =>
      json(200, { access_token: "A1", expires_in: 900 }),
    "/api/v1/auth/me": () => json(200, me),
    "/api/v1/auth/logout": () => new Response(null, { status: 204 }),
    "/api/v1/auth/login": () =>
      json(200, { access_token: "A2", expires_in: 900 }),
    "/api/v1/admin/unlock": () =>
      json(200, { admin_token: "ADM1", expires_in: 900 }),
    "/api/v1/admin/passkey": () => new Response(null, { status: 201 }),
    "/api/v1/admin/documents": () => json(200, {}),
    ...over,
  };
  return (url, init) => (base[url] ?? (() => json(404, {})))(url, init);
}

function setup(handler: Handler, route: string) {
  const store = createTokenStore();
  const calls: Calls = [];
  const fetchImpl = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push({ url, init });
    return handler(url, init);
  }) as unknown as typeof fetch;
  vi.stubGlobal("fetch", fetchImpl);
  const refresher = createRefresher({
    fetchImpl,
    locks: createFakeLocks(),
    store,
  });
  const client = createApiClient({ fetchImpl, store, refresher });
  const queryClient = new QueryClient();
  const user = userEvent.setup(
    vi.isFakeTimers() ? { advanceTimers: vi.advanceTimersByTime } : undefined,
  );
  const utils = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[route]}>
        <AuthProvider client={client} store={store} refresher={refresher}>
          <AdminModeProvider client={client} store={store}>
            <Probe />
            <App />
          </AdminModeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const count = (url: string) => calls.filter((c) => c.url === url).length;
  return { store, client, calls, queryClient, user, count, ...utils };
}

type S = ReturnType<typeof setup>;
const path = () => screen.getByTestId("path").textContent;
const field = () => screen.findByLabelText("Passkey");

async function openAdminMode(s: S) {
  await s.user.click(
    await screen.findByRole("button", { name: /@example\.com/ }),
  );
  await s.user.click(screen.getByRole("menuitem", { name: "Admin Mode" }));
}
async function typeAndUnlock(s: S, passkey = "pk-12345") {
  await s.user.type(await field(), passkey);
  await s.user.click(screen.getByRole("button", { name: "Unlock" }));
}
async function unlockFromButton(s: S) {
  await openAdminMode(s);
  await typeAndUnlock(s);
  await screen.findByRole("heading", { name: "Company documents" });
}

beforeEach(() => {
  paths.length = 0;
  localStorage.clear();
  sessionStorage.clear();
  document.documentElement.classList.remove("dark");
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("Admin Mode flows", () => {
  it("17 Behaviour 3 / FR-1.7-05: unlock from Admin Mode opens /admin/documents with 'Admin session · 14 min left'", async () => {
    const s = setup(adminHandler(ME_ADMIN), "/knowledge");
    await unlockFromButton(s);
    const unlockCalls = s.calls.filter((c) => c.url === "/api/v1/admin/unlock");
    expect(unlockCalls).toHaveLength(1);
    expect(unlockCalls[0].init.body).toBe('{"passkey":"pk-12345"}');
    expect(path()).toBe("/admin/documents");
    const banner = screen.getByRole("region", { name: "Admin session" });
    expect(
      within(banner).getByText("Admin session · 14 min left"),
    ).toBeInTheDocument();
    expect(
      within(banner).getByRole("button", { name: "Exit Admin Mode" }),
    ).toHaveTextContent("Exit");
    const group = screen.getByRole("group", { name: "Admin" });
    expect(
      within(group).getByRole("link", { name: "Documents" }),
    ).toBeInTheDocument();
    expect(
      within(group).getByRole("button", { name: "Exit Admin Mode" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "Company Knowledge chats" }),
    ).toBeNull();
    expect(s.store.getAdminToken()).toBe("ADM1");
    await s.client.request("/admin/documents");
    const last = s.calls[s.calls.length - 1];
    expect(new Headers(last.init.headers).get("X-Admin-Token")).toBe("ADM1");
    const dump = JSON.stringify([
      ...Object.entries(localStorage),
      ...Object.entries(sessionStorage),
    ]);
    for (const secret of ["ADM1", "A1", "pk-12345"]) {
      expect(dump).not.toContain(secret);
    }
  });

  it("18 FR-1.7-05 set on first use, then unlock next time", async () => {
    const s = setup(adminHandler(ME_ADMIN_NEW), "/knowledge");
    await openAdminMode(s);
    expect(
      await screen.findByRole("dialog", { name: "Set your admin passkey" }),
    ).toBeInTheDocument();
    await s.user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await s.user.type(screen.getByLabelText("Confirm passkey"), "pk-12345");
    await s.user.click(screen.getByRole("button", { name: "Set passkey" }));
    await screen.findByRole("heading", { name: "Company documents" });
    const admin = s.calls.filter(
      (c) => c.url.startsWith("/api/v1/admin/") && c.init.method === "POST",
    );
    expect(admin.map((c) => c.url)).toEqual([
      "/api/v1/admin/passkey",
      "/api/v1/admin/unlock",
    ]);
    expect(admin[0].init.body).toBe('{"passkey":"pk-12345"}');
    expect(admin[1].init.body).toBe('{"passkey":"pk-12345"}');
    expect(path()).toBe("/admin/documents");
    expect(
      screen.getByRole("region", { name: "Admin session" }),
    ).toBeInTheDocument();
    await s.user.click(
      within(screen.getByRole("group", { name: "Admin" })).getByRole("button", {
        name: "Exit Admin Mode",
      }),
    );
    await openAdminMode(s);
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(JSON.stringify(Object.entries(localStorage))).not.toContain(
      "pk-12345",
    );
    expect(JSON.stringify(Object.entries(sessionStorage))).not.toContain(
      "pk-12345",
    );
  });

  it("19 409 switches the dialog mode and shows the server message", async () => {
    const a = setup(
      adminHandler(ME_ADMIN_NEW, {
        "/api/v1/admin/passkey": () =>
          json(409, errBody("conflict", "An admin passkey is already set.")),
      }),
      "/knowledge",
    );
    await openAdminMode(a);
    await a.user.type(await field(), "pk-12345");
    await a.user.type(screen.getByLabelText("Confirm passkey"), "pk-12345");
    await a.user.click(screen.getByRole("button", { name: "Set passkey" }));
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "An admin passkey is already set.",
    );
    expect(a.count("/api/v1/admin/unlock")).toBe(0);
    a.unmount();

    const b = setup(
      adminHandler(ME_ADMIN, {
        "/api/v1/admin/unlock": () =>
          json(409, errBody("conflict", "No admin passkey is set yet.")),
      }),
      "/knowledge",
    );
    await openAdminMode(b);
    await typeAndUnlock(b);
    expect(
      await screen.findByRole("dialog", { name: "Set your admin passkey" }),
    ).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No admin passkey is set yet.",
    );
  });

  it("20 AC-1.7-04 admin_locked from the server renders the lockout message", async () => {
    const s = setup(
      adminHandler(ME_ADMIN, {
        "/api/v1/admin/unlock": () =>
          json(
            423,
            errBody("admin_locked", "Admin Mode is locked for 15 minutes."),
          ),
      }),
      "/knowledge",
    );
    await openAdminMode(s);
    await typeAndUnlock(s);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^Admin Mode is locked for 15 minutes\.$/,
    );
    expect(
      screen.getByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(path()).toBe("/knowledge");
    expect(s.store.getAdminToken()).toBeNull();
    expect(s.count("/api/v1/auth/refresh")).toBe(1);
  });

  it("21 Error row: wrong passkey keeps the session and shows attempts left", async () => {
    const s = setup(
      adminHandler(ME_ADMIN, {
        "/api/v1/admin/unlock": () =>
          json(
            401,
            errBody(
              "invalid_credentials",
              "Incorrect passkey (4 attempts left)",
              {
                attempts_left: 4,
              },
            ),
          ),
      }),
      "/knowledge",
    );
    await openAdminMode(s);
    await typeAndUnlock(s);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^Incorrect passkey \(4 attempts left\)$/,
    );
    expect(s.count("/api/v1/admin/unlock")).toBe(1);
    expect(s.count("/api/v1/auth/refresh")).toBe(1);
    expect(path()).toBe("/knowledge");
    expect(screen.getByTestId("notice").textContent).toBe("");
    expect(s.store.getAccessToken()).toBe("A1");
  });

  it.each(["banner", "sidebar"])(
    "22 Behaviour 4: Exit Admin Mode (%s) clears the admin token and returns to /knowledge",
    async (where) => {
      const s = setup(adminHandler(ME_ADMIN), "/knowledge");
      await unlockFromButton(s);
      const scope =
        where === "banner"
          ? screen.getByRole("region", { name: "Admin session" })
          : screen.getByRole("group", { name: "Admin" });
      await s.user.click(
        within(scope).getByRole("button", { name: "Exit Admin Mode" }),
      );
      expect(path()).toBe("/knowledge");
      expect(s.store.getAdminToken()).toBeNull();
      expect(
        screen.queryByRole("region", { name: "Admin session" }),
      ).toBeNull();
      expect(
        screen.getByRole("region", { name: "Company Knowledge chats" }),
      ).toBeInTheDocument();
      await openAdminMode(s);
      expect(
        await screen.findByRole("dialog", { name: "Enter admin passkey" }),
      ).toBeInTheDocument();
      expect(path()).toBe("/knowledge");
    },
  );

  it("23 FR-1.7-05 the countdown badge counts down", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup(adminHandler(ME_ADMIN), "/knowledge");
    await unlockFromButton(s);
    expect(screen.getByText("Admin session · 14 min left")).toBeInTheDocument();
    act(() => void vi.advanceTimersByTime(60_000));
    expect(screen.getByText("Admin session · 13 min left")).toBeInTheDocument();
    act(() => void vi.advanceTimersByTime(14 * 60_000 + 30_000 - 60_000));
    expect(
      screen.getByText("Admin session · less than 1 min left"),
    ).toBeInTheDocument();
  });

  it("24 Edge: countdown reaching zero hides the badge and the next admin call reopens the dialog", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup(
      adminHandler(ME_ADMIN, {
        "/api/v1/admin/unlock": () =>
          json(200, { admin_token: "ADM1", expires_in: 120 }),
        "/api/v1/admin/documents": (_u, init) =>
          new Headers(init.headers).get("X-Admin-Token")
            ? json(200, {})
            : json(
                403,
                errBody(
                  "admin_session_required",
                  "Unlock Admin Mode to continue.",
                ),
              ),
      }),
      "/knowledge",
    );
    await unlockFromButton(s);
    act(() => void vi.advanceTimersByTime(121_000));
    expect(screen.queryByRole("region", { name: "Admin session" })).toBeNull();
    expect(s.store.getAdminToken()).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(path()).toBe("/admin/documents");
    expect(
      screen.getByRole("heading", { name: "Company documents" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Exit Admin Mode" }),
    ).toBeInTheDocument();
    await act(() => s.client.request("/admin/documents").catch(() => {}));
    const last = s.calls[s.calls.length - 1];
    expect(new Headers(last.init.headers).get("X-Admin-Token")).toBeNull();
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
  });

  it("25 FR-1.7-05 an admin 403 reopens the dialog, keeps the page and resumes after unlock", async () => {
    let n = 0;
    const s = setup(
      adminHandler(ME_ADMIN, {
        "/api/v1/admin/unlock": () => {
          n += 1;
          return json(200, {
            admin_token: n === 1 ? "ADM1" : "ADM2",
            expires_in: 900,
          });
        },
        "/api/v1/admin/documents": () =>
          json(
            403,
            errBody("admin_session_required", "Unlock Admin Mode to continue."),
          ),
      }),
      "/knowledge",
    );
    await unlockFromButton(s);
    s.queryClient.setQueryData(["admin", "probe"], 1);
    s.queryClient.setQueryData(["chats"], 1);
    const heading = screen.getByRole("heading", { name: "Company documents" });
    await act(() => s.client.request("/admin/documents").catch(() => {}));
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(s.store.getAdminToken()).toBeNull();
    expect(screen.queryByRole("region", { name: "Admin session" })).toBeNull();
    expect(heading).toBeInTheDocument();
    const pathsBefore = paths.length;
    await typeAndUnlock(s);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(path()).toBe("/admin/documents");
    expect(
      paths.slice(pathsBefore).every((p) => p === "/admin/documents"),
    ).toBe(true);
    expect(
      screen.getByRole("region", { name: "Admin session" }),
    ).toBeInTheDocument();
    expect(s.store.getAdminToken()).toBe("ADM2");
    expect(heading).toBeInTheDocument();
    expect(s.queryClient.getQueryState(["admin", "probe"])?.isInvalidated).toBe(
      true,
    );
    expect(s.queryClient.getQueryState(["chats"])?.isInvalidated).toBe(false);
  });

  it.each(["/admin/documents", "/admin"])(
    "26 NFR-1.7-03 / AC-1.7-04 a user who opens %s is sent to /knowledge",
    async (route) => {
      const s = setup(adminHandler(ME_USER), route);
      await screen.findByRole("heading", { name: "Company Knowledge" });
      expect(path()).toBe("/knowledge");
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(
        s.calls.filter((c) => c.url.startsWith("/api/v1/admin/")),
      ).toHaveLength(0);
    },
  );

  it("27 TRD §11 guard: an admin opening /admin/documents without a session gets the passkey dialog", async () => {
    const a = setup(adminHandler(ME_ADMIN), "/admin/documents");
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Company documents" }),
    ).toBeNull();
    expect(
      a.calls.filter((c) => c.url.startsWith("/api/v1/admin/")),
    ).toHaveLength(0);
    await a.user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(path()).toBe("/knowledge"));
    expect(screen.queryByRole("dialog")).toBeNull();
    a.unmount();

    const b = setup(adminHandler(ME_ADMIN), "/admin/documents");
    await typeAndUnlock(b);
    expect(
      await screen.findByRole("heading", { name: "Company documents" }),
    ).toBeInTheDocument();
    expect(path()).toBe("/admin/documents");
    expect(
      screen.getByRole("region", { name: "Admin session" }),
    ).toBeInTheDocument();
    b.unmount();

    const c = setup(adminHandler(ME_ADMIN), "/admin");
    await typeAndUnlock(c);
    await waitFor(() => expect(path()).toBe("/admin/documents"));
    expect(
      await screen.findByRole("heading", { name: "Company documents" }),
    ).toBeInTheDocument();
  });

  it("28 Admin Mode while already unlocked goes straight to /admin/documents", async () => {
    const s = setup(adminHandler(ME_ADMIN), "/knowledge");
    await unlockFromButton(s);
    await s.user.click(screen.getByRole("link", { name: "Knowledge" }));
    expect(path()).toBe("/knowledge");
    await openAdminMode(s);
    await waitFor(() => expect(path()).toBe("/admin/documents"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(s.count("/api/v1/admin/unlock")).toBe(1);
  });

  it("29 Cancelling the dialog from the button leaves the app usable", async () => {
    const s = setup(adminHandler(ME_ADMIN), "/knowledge");
    await openAdminMode(s);
    await screen.findByRole("dialog", { name: "Enter admin passkey" });
    await s.user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(path()).toBe("/knowledge");
    expect(s.store.getAdminToken()).toBeNull();
    expect(
      s.calls.filter((c) => c.url.startsWith("/api/v1/admin/")),
    ).toHaveLength(0);
    expect(document.body.style.pointerEvents).not.toBe("none");
    await s.user.click(
      screen.getByRole("button", { name: /admin@example\.com/ }),
    );
    expect(
      screen.getByRole("menuitem", { name: "Log out" }),
    ).toBeInTheDocument();
  });

  it("30 Logout and session end reset Admin Mode", async () => {
    const a = setup(adminHandler(ME_ADMIN), "/knowledge");
    await unlockFromButton(a);
    await a.user.click(
      screen.getByRole("button", { name: /admin@example\.com/ }),
    );
    await a.user.click(screen.getByRole("menuitem", { name: "Log out" }));
    expect(
      await screen.findByRole("button", { name: "Log in" }),
    ).toBeInTheDocument();
    expect(path()).toBe("/login");
    expect(a.store.getAdminToken()).toBeNull();
    expect(
      screen.queryByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeNull();
    expect(screen.queryByRole("region", { name: "Admin session" })).toBeNull();
    await a.user.type(screen.getByLabelText("Email"), "admin@example.com");
    await a.user.type(screen.getByLabelText("Password"), "correct-horse-1");
    await a.user.click(screen.getByRole("button", { name: "Log in" }));
    await screen.findByRole("heading", { name: "Company Knowledge" });
    act(() => void nav!("/admin/documents"));
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Company documents" }),
    ).toBeNull();
    a.unmount();

    for (const [who, me, email] of [
      ["plain user", ME_USER, "user@example.com"],
      ["admin", ME_ADMIN, "admin@example.com"],
    ] as const) {
      const meRef = { me: ME_ADMIN as unknown };
      const b = setup(
        adminHandler(ME_ADMIN, {
          "/api/v1/auth/me": () => json(200, meRef.me),
        }),
        "/knowledge",
      );
      await unlockFromButton(b);
      act(() => b.store.endSession());
      expect(
        await screen.findByRole("button", { name: "Log in" }),
      ).toBeInTheDocument();
      expect(path()).toBe("/login");
      expect(screen.getByTestId("notice").textContent).toBe(
        "Your session has ended. Please log in again.",
      );
      expect(screen.queryByRole("dialog")).toBeNull();
      meRef.me = me;
      await b.user.type(screen.getByLabelText("Email"), email);
      await b.user.type(screen.getByLabelText("Password"), "correct-horse-1");
      await b.user.click(screen.getByRole("button", { name: "Log in" }));
      await screen.findByRole("heading", {
        name: "Company Knowledge",
        hidden: true,
      });
      expect(screen.queryByRole("dialog"), who).toBeNull();
      expect(path()).toBe("/knowledge");
      b.unmount();
    }
  });

  it("31 An unlock that finishes after logout does not store the admin token", async () => {
    let release: (r: Response) => void = () => {};
    const held = new Promise<Response>((resolve) => {
      release = resolve;
    });
    const s = setup(
      adminHandler(ME_ADMIN, { "/api/v1/admin/unlock": () => held }),
      "/knowledge",
    );
    await openAdminMode(s);
    await typeAndUnlock(s);
    await waitFor(() => expect(s.count("/api/v1/admin/unlock")).toBe(1));
    act(() => s.store.clear());
    await act(async () => {
      release(json(200, { admin_token: "ADM1", expires_in: 900 }));
      await held;
    });
    expect(s.store.getAdminToken()).toBeNull();
    expect(path()).not.toBe("/admin/documents");
    expect(screen.queryByRole("region", { name: "Admin session" })).toBeNull();
  });

  it("32 WR-01 a stale admin_session_required signal does not wipe a newer admin token", async () => {
    const s = setup(adminHandler(ME_ADMIN), "/knowledge");
    await unlockFromButton(s);
    act(() => s.store.notifyAdminSessionRequired(null));
    expect(s.store.getAdminToken()).toBe("ADM1");
    act(() => s.store.notifyAdminSessionRequired("OLD"));
    expect(s.store.getAdminToken()).toBe("ADM1");
    expect(screen.queryByRole("dialog")).toBeNull();
    act(() => s.store.notifyAdminSessionRequired("ADM1"));
    expect(s.store.getAdminToken()).toBeNull();
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
  });

  it("33 WR-02 a session end during Set passkey sends no unlock afterwards", async () => {
    let release: (r: Response) => void = () => {};
    const held = new Promise<Response>((resolve) => {
      release = resolve;
    });
    const s = setup(
      adminHandler(ME_ADMIN_NEW, { "/api/v1/admin/passkey": () => held }),
      "/knowledge",
    );
    await openAdminMode(s);
    await screen.findByRole("dialog", { name: "Set your admin passkey" });
    await s.user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await s.user.type(screen.getByLabelText("Confirm passkey"), "pk-12345");
    await s.user.click(screen.getByRole("button", { name: "Set passkey" }));
    await waitFor(() => expect(s.count("/api/v1/admin/passkey")).toBe(1));
    act(() => s.store.clear());
    await act(async () => {
      release(new Response(null, { status: 201 }));
      await held;
    });
    expect(s.count("/api/v1/admin/unlock")).toBe(0);
    expect(s.store.getAdminToken()).toBeNull();
  });
});
