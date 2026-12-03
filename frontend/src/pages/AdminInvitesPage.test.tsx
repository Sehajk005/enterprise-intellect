import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  MemoryRouter,
  Navigate,
  Route,
  Routes,
  useLocation,
} from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "@/App";
import { createApiClient } from "@/api/client";
import { AdminModeProvider } from "@/auth/AdminModeProvider";
import { AuthProvider } from "@/auth/AuthProvider";
import { RequireAdmin, RequireAuth } from "@/auth/guards";
import { createRefresher } from "@/auth/refresh";
import { createTokenStore } from "@/auth/tokenStore";
import { AppLayout } from "@/components/layout/AppLayout";
import { createFakeLocks } from "@/test/fakeLocks";
import { AdminDocumentsPage } from "./AdminDocumentsPage";
import { AdminInvitesPage } from "./AdminInvitesPage";
import { KnowledgePage } from "./KnowledgePage";

const CODE_1 = "ABCD-EFGH-JKMN-PQRS-TVWX-YZ01-23"; // pragma: allowlist secret
const EXPIRES = "2026-12-10T12:00:00Z";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status });
const errBody = (code: string, message: string) => ({
  error: { code, message, request_id: "r", details: {} },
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
const ME_USER = { ...ME_ADMIN, role: "user", email: "user@example.com" };

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;
type Calls = { url: string; init: RequestInit }[];

function Probe() {
  const loc = useLocation();
  return <span data-testid="path">{loc.pathname}</span>;
}

function handlerFor(me: unknown, over: Record<string, Handler> = {}): Handler {
  const base: Record<string, Handler> = {
    "/api/v1/auth/refresh": () =>
      json(200, { access_token: "A1", expires_in: 900 }),
    "/api/v1/auth/me": () => json(200, me),
    "/api/v1/auth/logout": () => new Response(null, { status: 204 }),
    "/api/v1/admin/unlock": () =>
      json(200, { admin_token: "ADM1", expires_in: 900 }),
    "/api/v1/admin/invites": () =>
      json(201, { code: CODE_1, expires_at: EXPIRES }),
    ...over,
  };
  return (url, init) => (base[url] ?? (() => json(404, {})))(url, init);
}

function setup(handler: Handler, route: string, real = false) {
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
  const user = userEvent.setup(
    vi.isFakeTimers() ? { advanceTimers: vi.advanceTimersByTime } : undefined,
  );
  const utils = render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[route]}>
        <AuthProvider client={client} store={store} refresher={refresher}>
          <AdminModeProvider client={client} store={store}>
            <Probe />
            {real ? (
              <App />
            ) : (
              <Routes>
                <Route element={<RequireAuth />}>
                  <Route element={<AppLayout />}>
                    <Route path="/knowledge" element={<KnowledgePage />} />
                    <Route path="/admin" element={<RequireAdmin />}>
                      <Route
                        index
                        element={<Navigate to="/admin/documents" replace />}
                      />
                      <Route
                        path="documents"
                        element={<AdminDocumentsPage />}
                      />
                      <Route
                        path="invites"
                        element={<AdminInvitesPage client={client} />}
                      />
                    </Route>
                  </Route>
                </Route>
              </Routes>
            )}
          </AdminModeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const invitesCalls = () =>
    calls.filter((c) => c.url === "/api/v1/admin/invites");
  return { store, client, calls, user, invitesCalls, ...utils };
}

type S = ReturnType<typeof setup>;
const path = () => screen.getByTestId("path").textContent;
const adminGroup = () => screen.getByRole("group", { name: "Admin" });

async function unlockFromButton(s: S) {
  await s.user.click(
    await screen.findByRole("button", { name: /@example\.com/ }),
  );
  await s.user.click(screen.getByRole("menuitem", { name: "Admin Mode" }));
  await s.user.type(await screen.findByLabelText("Passkey"), "pk-12345");
  await s.user.click(screen.getByRole("button", { name: "Unlock" }));
  await screen.findByRole("heading", { name: "Company documents" });
}
async function openInvites(s: S) {
  await s.user.click(
    within(adminGroup()).getByRole("link", { name: "Invites" }),
  );
  await screen.findByRole("heading", { name: "Invite users" });
}
async function choose(s: S, label: string) {
  await s.user.click(screen.getByRole("combobox", { name: "Expires after" }));
  await s.user.click(await screen.findByRole("option", { name: label }));
}
const generate = () => screen.getByRole("button", { name: "Generate" });

const consoleSpies = () =>
  (["log", "info", "warn", "error", "debug"] as const).map((m) =>
    vi.spyOn(console, m).mockImplementation(() => undefined),
  );

beforeEach(() => {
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
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Admin invites page", () => {
  it("14 FR-1.7-06 admin navigation has Invites, which opens the invites page", async () => {
    const s = setup(handlerFor(ME_ADMIN), "/knowledge");
    await unlockFromButton(s);
    const group = adminGroup();
    expect(
      within(group)
        .getAllByRole("link")
        .map((l) => l.textContent),
    ).toEqual(["Documents", "Invites"]);
    const all = within(group).getAllByRole("link", { hidden: false });
    expect(all).toHaveLength(2);
    const exit = within(group).getByRole("button", { name: "Exit Admin Mode" });
    expect(group.lastElementChild).toBe(exit);
    await s.user.click(within(group).getByRole("link", { name: "Invites" }));
    expect(path()).toBe("/admin/invites");
    expect(
      within(adminGroup()).getByRole("link", { name: "Invites" }),
    ).toHaveAttribute("aria-current", "page");
    expect(
      screen.getByRole("heading", { name: "Invite users" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("combobox", { name: "Expires after" }),
    ).toBeInTheDocument();
    expect(generate()).toBeInTheDocument();
    expect(
      screen.getByRole("region", { name: "Admin session" }),
    ).toBeInTheDocument();
    expect(s.invitesCalls()).toHaveLength(0);
  });

  it("15 AC-1.7-05 a generated code shows once and is gone after reload", async () => {
    const spies = consoleSpies();
    const handler = handlerFor(ME_ADMIN);
    const a = setup(handler, "/knowledge");
    await unlockFromButton(a);
    await openInvites(a);
    await a.user.click(generate());
    await screen.findByText(CODE_1);
    expect(
      new Headers(a.invitesCalls()[0].init.headers).get("X-Admin-Token"),
    ).toBe("ADM1");
    const dump = JSON.stringify([
      ...Object.entries(localStorage),
      ...Object.entries(sessionStorage),
    ]);
    for (const secret of [CODE_1, "ADM1", "A1"])
      expect(dump).not.toContain(secret);
    for (const spy of spies) {
      expect(JSON.stringify(spy.mock.calls)).not.toContain(CODE_1);
    }
    a.unmount();

    const b = setup(handler, "/admin/invites");
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Invite users" })).toBeNull();
    await b.user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await b.user.click(screen.getByRole("button", { name: "Unlock" }));
    expect(
      await screen.findByRole("heading", { name: "Invite users" }),
    ).toBeInTheDocument();
    expect(path()).toBe("/admin/invites");
    expect(screen.queryByRole("region", { name: "Invite code" })).toBeNull();
    expect(document.body.textContent).not.toContain(CODE_1);
    expect(b.invitesCalls()).toHaveLength(0);
  });

  it("16 AC-1.7-05 leaving the page and coming back clears the code", async () => {
    const s = setup(handlerFor(ME_ADMIN), "/knowledge");
    await unlockFromButton(s);
    await openInvites(s);
    await choose(s, "14 days");
    await s.user.click(generate());
    await screen.findByText(CODE_1);
    await s.user.click(
      within(adminGroup()).getByRole("link", { name: "Documents" }),
    );
    await screen.findByRole("heading", { name: "Company documents" });
    await s.user.click(
      within(adminGroup()).getByRole("link", { name: "Invites" }),
    );
    await screen.findByRole("heading", { name: "Invite users" });
    expect(screen.queryByRole("region", { name: "Invite code" })).toBeNull();
    expect(document.body.textContent).not.toContain(CODE_1);
    expect(
      screen.getByRole("combobox", { name: "Expires after" }),
    ).toHaveTextContent("7 days");
    expect(s.invitesCalls()).toHaveLength(1);
  });

  it("17 FR-1.7-05 an admin 403 on Generate reopens the passkey dialog, keeps the page, and Generate works after unlock", async () => {
    let n = 0;
    const s = setup(
      handlerFor(ME_ADMIN, {
        "/api/v1/admin/unlock": () => {
          n += 1;
          return json(200, {
            admin_token: n === 1 ? "ADM1" : "ADM2",
            expires_in: 900,
          });
        },
        "/api/v1/admin/invites": (_u, init) =>
          new Headers(init.headers).get("X-Admin-Token") === "ADM2"
            ? json(201, { code: CODE_1, expires_at: EXPIRES })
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
    await openInvites(s);
    await choose(s, "14 days");
    await s.user.click(generate());
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(s.store.getAdminToken()).toBeNull();
    expect(
      screen.getByRole("heading", { name: "Invite users", hidden: true }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("combobox", { name: "Expires after", hidden: true }),
    ).toHaveTextContent("14 days");
    await s.user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await s.user.click(screen.getByRole("button", { name: "Unlock" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(path()).toBe("/admin/invites");
    expect(
      screen.getByRole("region", { name: "Admin session" }),
    ).toBeInTheDocument();
    await s.user.click(generate());
    await screen.findByText(CODE_1);
    const last = s.invitesCalls().at(-1)!;
    expect(last.init.body).toBe('{"expires_in_days":14}');
    expect(new Headers(last.init.headers).get("X-Admin-Token")).toBe("ADM2");
  });

  it("18 Edge: after the countdown reaches zero, Generate reopens the passkey dialog", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup(
      handlerFor(ME_ADMIN, {
        "/api/v1/admin/unlock": () =>
          json(200, { admin_token: "ADM1", expires_in: 120 }),
        "/api/v1/admin/invites": (_u, init) =>
          new Headers(init.headers).get("X-Admin-Token")
            ? json(201, { code: CODE_1, expires_at: EXPIRES })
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
    await openInvites(s);
    act(() => void vi.advanceTimersByTime(121_000));
    expect(screen.queryByRole("region", { name: "Admin session" })).toBeNull();
    expect(
      screen.getByRole("heading", { name: "Invite users" }),
    ).toBeInTheDocument();
    await s.user.click(generate());
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(
      new Headers(s.invitesCalls()[0].init.headers).get("X-Admin-Token"),
    ).toBeNull();
    expect(screen.queryByText(CODE_1)).toBeNull();
  });

  it("19 NFR-1.7-03 / TRD §11 guard on /admin/invites (real App routes)", async () => {
    const a = setup(handlerFor(ME_USER), "/admin/invites", true);
    await screen.findByRole("heading", { name: "Company Knowledge" });
    expect(path()).toBe("/knowledge");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(
      a.calls.filter((c) => c.url.startsWith("/api/v1/admin/")),
    ).toHaveLength(0);
    await a.user.click(screen.getByRole("button", { name: /@example\.com/ }));
    expect(screen.queryByRole("menuitem", { name: "Admin Mode" })).toBeNull();
    a.unmount();

    const b = setup(handlerFor(ME_ADMIN), "/admin/invites", true);
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    await b.user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(path()).toBe("/knowledge"));
    b.unmount();

    const c = setup(handlerFor(ME_ADMIN), "/admin/invites", true);
    await c.user.type(await screen.findByLabelText("Passkey"), "pk-12345");
    await c.user.click(screen.getByRole("button", { name: "Unlock" }));
    expect(
      await screen.findByRole("heading", { name: "Invite users" }),
    ).toBeInTheDocument();
    expect(path()).toBe("/admin/invites");
    expect(
      screen.getByRole("region", { name: "Admin session" }),
    ).toBeInTheDocument();
  });

  it("20 AC-1.7-05 Exit Admin Mode while Generate is pending leaves no code behind", async () => {
    const spies = consoleSpies();
    let release: (r: Response) => void = () => {};
    const held = new Promise<Response>((resolve) => {
      release = resolve;
    });
    const s = setup(
      handlerFor(ME_ADMIN, { "/api/v1/admin/invites": () => held }),
      "/knowledge",
    );
    await unlockFromButton(s);
    await openInvites(s);
    await s.user.click(generate());
    await waitFor(() => expect(s.invitesCalls()).toHaveLength(1));
    await s.user.click(
      within(adminGroup()).getByRole("button", { name: "Exit Admin Mode" }),
    );
    await waitFor(() => expect(path()).toBe("/knowledge"));
    await act(async () => {
      release(json(201, { code: CODE_1, expires_at: EXPIRES }));
      await held;
    });
    expect(path()).toBe("/knowledge");
    expect(document.body.textContent).not.toContain(CODE_1);
    await s.user.click(
      await screen.findByRole("button", { name: /@example\.com/ }),
    );
    await s.user.click(screen.getByRole("menuitem", { name: "Admin Mode" }));
    await s.user.type(await screen.findByLabelText("Passkey"), "pk-12345");
    await s.user.click(screen.getByRole("button", { name: "Unlock" }));
    await screen.findByRole("heading", { name: "Company documents" });
    await s.user.click(
      within(adminGroup()).getByRole("link", { name: "Invites" }),
    );
    expect(
      await screen.findByRole("heading", { name: "Invite users" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Invite code" })).toBeNull();
    expect(document.body.textContent).not.toContain(CODE_1);
    expect(spies[3]).not.toHaveBeenCalled();
  });
});
