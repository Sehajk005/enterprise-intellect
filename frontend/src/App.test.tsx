import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "@/test/render";
import { AuthContext } from "@/auth/AuthContext";
import { AuthProvider } from "@/auth/AuthProvider";
import { AdminModeProvider } from "@/auth/AdminModeProvider";
import { createTokenStore } from "@/auth/tokenStore";
import { createRefresher } from "@/auth/refresh";
import { createApiClient } from "@/api/client";
import { createFakeLocks } from "@/test/fakeLocks";
import App from "./App";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status });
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

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

const paths: string[] = [];
let nav: ReturnType<typeof useNavigate> | null = null;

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

function setup(handler: Handler, route: string) {
  const store = createTokenStore();
  const calls: string[] = [];
  const fetchImpl = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push(url);
    return handler(url, init);
  }) as unknown as typeof fetch;
  const refresher = createRefresher({
    fetchImpl,
    locks: createFakeLocks(),
    store,
  });
  const client = createApiClient({ fetchImpl, store, refresher });
  const queryClient = new QueryClient();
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
  return { store, calls, queryClient, user: userEvent.setup(), ...utils };
}

const loggedIn: Handler = (url) => {
  if (url === "/api/v1/auth/refresh")
    return json(200, { access_token: "A1", expires_in: 900 });
  if (url === "/api/v1/auth/me") return json(200, ME);
  if (url === "/api/v1/auth/logout") return new Response(null, { status: 204 });
  return json(404, {});
};
const loggedOut: Handler = () =>
  json(
    401,
    errBody("unauthorized", "Your session has ended. Please log in again."),
  );
const path = () => screen.getByTestId("path").textContent;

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
afterEach(() => vi.unstubAllGlobals());

describe("App routing and guards", () => {
  it("13 routes /login and /signup to their pages for an anonymous visitor", () => {
    const anon = {
      status: "anonymous" as const,
      user: null,
      startSession: vi.fn(),
      logout: vi.fn(async () => undefined),
    };
    const { unmount } = renderWithProviders(
      <AuthContext.Provider value={anon}>
        <App />
      </AuthContext.Provider>,
      { route: "/login" },
    );
    expect(screen.getByRole("button", { name: "Log in" })).toBeInTheDocument();
    unmount();
    renderWithProviders(
      <AuthContext.Provider value={anon}>
        <App />
      </AuthContext.Provider>,
      { route: "/signup" },
    );
    expect(
      screen.getByRole("button", { name: "Create account" }),
    ).toBeInTheDocument();
  });

  it("14 AC-1.7-03 a logged-out visitor on /knowledge reaches /login", async () => {
    const s = setup(loggedOut, "/knowledge");
    expect(
      await screen.findByRole("button", { name: "Log in" }),
    ).toBeInTheDocument();
    expect(path()).toBe("/login");
    expect(screen.getByTestId("notice").textContent).toBe("");
    expect(screen.queryByRole("navigation", { name: "Sidebar" })).toBeNull();
    expect(s.calls).not.toContain("/api/v1/auth/me");
  });

  it("15 AC-1.7-03 a reload while logged in keeps the session on /knowledge", async () => {
    setup(loggedIn, "/knowledge");
    expect(screen.getByRole("status")).toHaveTextContent("Loading…");
    expect(await screen.findByText("admin@example.com")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Company Knowledge" }),
    ).toBeInTheDocument();
    expect(paths).not.toContain("/login");
  });

  it("16 AC-1.7-03 a reload on /documents stays on /documents", async () => {
    setup(loggedIn, "/documents");
    expect(
      await screen.findByRole("heading", { name: "My Documents" }),
    ).toBeInTheDocument();
    expect(path()).toBe("/documents");
    expect(screen.getByRole("link", { name: "My Docs" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("31 AC-4.4-01 a reload on /documents/:chatId stays there", async () => {
    setup(loggedIn, "/documents/c1");
    expect(
      await screen.findByRole("link", { name: "My Docs" }),
    ).toHaveAttribute("aria-current", "page");
    expect(path()).toBe("/documents/c1");
    expect(paths).not.toContain("/knowledge");
  });

  it.each(["/login", "/signup"])(
    "17 a logged-in user on %s is sent to /knowledge",
    async (r) => {
      setup(loggedIn, r);
      expect(
        await screen.findByRole("heading", { name: "Company Knowledge" }),
      ).toBeInTheDocument();
      expect(path()).toBe("/knowledge");
      expect(screen.queryByRole("button", { name: "Log in" })).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Create account" }),
      ).toBeNull();
    },
  );

  it.each(["/documents", "/", "/nope"])(
    "18 anonymous on %s goes to /login",
    async (r) => {
      setup(loggedOut, r);
      expect(
        await screen.findByRole("button", { name: "Log in" }),
      ).toBeInTheDocument();
      expect(path()).toBe("/login");
    },
  );

  it.each(["/", "/nope"])(
    "18 authenticated on %s goes to /knowledge",
    async (r) => {
      setup(loggedIn, r);
      expect(
        await screen.findByRole("heading", { name: "Company Knowledge" }),
      ).toBeInTheDocument();
      expect(path()).toBe("/knowledge");
    },
  );

  it.each(["/knowledge", "/login"])(
    "19 NFR-1.7-02 while the bootstrap refresh is pending, %s shows the loader and does not redirect",
    (r) => {
      setup(() => new Promise<Response>(() => {}), r);
      expect(screen.getByRole("status")).toHaveTextContent("Loading…");
      expect(screen.queryByRole("button", { name: "Log in" })).toBeNull();
      expect(screen.queryByRole("navigation", { name: "Sidebar" })).toBeNull();
      expect(path()).toBe(r);
    },
  );

  it.each(["/knowledge", "/login"])(
    "20 backend unreachable on load shows the full page with Reload (%s)",
    async (r) => {
      setup(() => {
        throw new TypeError("down");
      }, r);
      expect(
        await screen.findByRole("heading", { name: "Can't reach the server." }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Reload" }),
      ).toBeInTheDocument();
      expect(path()).toBe(r);
      expect(screen.queryByRole("button", { name: "Log in" })).toBeNull();
    },
  );

  it("22 a session that ends mid-use shows /login with the session-ended notice", async () => {
    const s = setup(loggedIn, "/knowledge");
    await screen.findByText("admin@example.com");
    act(() => s.store.endSession());
    expect(
      await screen.findByRole("button", { name: "Log in" }),
    ).toBeInTheDocument();
    expect(path()).toBe("/login");
    expect(screen.getByTestId("notice").textContent).toBe(
      "Your session has ended. Please log in again.",
    );
    expect(screen.queryByRole("navigation", { name: "Sidebar" })).toBeNull();
  });

  it("30 FR-1.7-07 Log out from the account menu lands on /login and the shell stays locked", async () => {
    const s = setup(loggedIn, "/knowledge");
    await screen.findByText("admin@example.com");
    s.store.setAdminToken("ADM");
    s.queryClient.setQueryData(["x"], 1);
    await s.user.click(
      screen.getByRole("button", { name: /admin@example\.com/ }),
    );
    await s.user.click(screen.getByRole("menuitem", { name: "Log out" }));
    expect(
      await screen.findByRole("button", { name: "Log in" }),
    ).toBeInTheDocument();
    expect(s.calls.filter((c) => c === "/api/v1/auth/logout")).toHaveLength(1);
    expect(path()).toBe("/login");
    expect(screen.getByTestId("notice").textContent).toBe("");
    expect(s.store.getAccessToken()).toBeNull();
    expect(s.store.getAdminToken()).toBeNull();
    expect(s.queryClient.getQueryCache().getAll().length).toBe(0);
    expect(Object.keys(localStorage).filter((k) => k !== "theme")).toEqual([]);
    expect(sessionStorage.length).toBe(0);
    act(() => void nav!("/knowledge"));
    await waitFor(() => expect(path()).toBe("/login"));
    expect(screen.getByRole("button", { name: "Log in" })).toBeInTheDocument();
  });
});
