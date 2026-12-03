import { useEffect, type ReactNode } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createApiClient } from "../api/client";
import { ApiError, GENERIC_ERROR_MESSAGE } from "../api/errors";
import { AuthContext } from "../auth/AuthContext";
import { AuthProvider } from "../auth/AuthProvider";
import { useAuth } from "../auth/useAuth";
import { createRefresher } from "../auth/refresh";
import { createTokenStore } from "../auth/tokenStore";
import { createFakeLocks } from "../test/fakeLocks";
import { LoginPage } from "./LoginPage";

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});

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

function makeClient(handler: Handler) {
  const calls: { url: string; init: RequestInit }[] = [];
  const fetchImpl = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push({ url, init });
    return handler(url, init);
  }) as unknown as typeof fetch;
  const refresher = { refresh: vi.fn().mockResolvedValue("X") };
  const client = createApiClient({
    fetchImpl,
    store: createTokenStore(),
    refresher,
  });
  return { calls, fetchImpl, refresher, client };
}

function PathProbe() {
  const loc = useLocation();
  return <div data-testid="path">{loc.pathname}</div>;
}

function renderLogin(
  handler: Handler,
  opts: { state?: unknown; startSession?: (t: string) => Promise<void> } = {},
) {
  const made = makeClient(handler);
  const startSession = vi.fn(opts.startSession ?? (async () => undefined));
  const qc = new QueryClient();
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter
        initialEntries={[{ pathname: "/login", state: opts.state }]}
      >
        <AuthContext.Provider
          value={{
            status: "anonymous",
            user: null,
            startSession,
            logout: vi.fn(async () => undefined),
          }}
        >
          <PathProbe />
          <Routes>
            <Route path="/login" element={<LoginPage client={made.client} />} />
            <Route path="/knowledge" element={<div>KNOWLEDGE</div>} />
          </Routes>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...made, startSession, user: userEvent.setup() };
}

const email = () => screen.getByLabelText("Email");
const password = () => screen.getByLabelText("Password");
const submit = () =>
  screen.getByRole("button", { name: /^Log in|^Logging in/ });
const never: Handler = () => {
  throw new Error("no request expected");
};
const wrong: Handler = () =>
  json(401, errBody("invalid_credentials", "anything else"));

async function fill(
  user: ReturnType<typeof userEvent.setup>,
  e: string,
  p: string,
) {
  if (e) await user.type(email(), e);
  if (p) await user.type(password(), p);
}

describe("LoginPage", () => {
  it("7 renders its fields, button and signup link (AC-1.7-02)", () => {
    renderLogin(never);
    expect(
      screen.getByRole("heading", { name: "Enterprise Intellect" }),
    ).toBeInTheDocument();
    expect(email()).toHaveAttribute("type", "email");
    expect(password()).toHaveAttribute("type", "password");
    expect(password()).toHaveAttribute("autocomplete", "current-password");
    expect(screen.getByRole("button", { name: "Log in" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sign up" })).toHaveAttribute(
      "href",
      "/signup",
    );
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("8 empty submit shows both field messages and sends nothing (AC-1.7-02)", async () => {
    const { user, fetchImpl, startSession } = renderLogin(never);
    await user.click(submit());
    expect(screen.getByText("Enter your email")).toBeVisible();
    expect(screen.getByText("Enter your password")).toBeVisible();
    for (const [input, msg] of [
      [email(), "Enter your email"],
      [password(), "Enter your password"],
    ] as const) {
      expect(input).toHaveAttribute("aria-invalid", "true");
      const id = input.getAttribute("aria-describedby")!;
      expect(document.getElementById(id)).toHaveTextContent(msg);
    }
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(startSession).not.toHaveBeenCalled();
    expect(email()).toHaveFocus();
  });

  it("9 malformed email shows 'Enter a valid email address' (AC-1.7-02)", async () => {
    const { user, fetchImpl } = renderLogin(never);
    await fill(user, "not-an-email", "pw");
    await user.click(submit());
    const msg = screen.getByText("Enter a valid email address");
    expect(
      document.getElementById(email().getAttribute("aria-describedby")!),
    ).toBe(msg);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("10 does not apply the 10-character rule", async () => {
    const { user, calls } = renderLogin(wrong);
    await fill(user, "a@b.test", "abc");
    await user.click(submit());
    await screen.findByRole("alert");
    expect(calls).toHaveLength(1);
    expect(calls[0]!.url).toBe("/api/v1/auth/login");
    expect(JSON.parse(calls[0]!.init.body as string).password).toBe("abc");
    expect(password()).not.toHaveAttribute("aria-invalid", "true");
  });

  it("11 wrong credentials show the App Flows message under the button (AC-1.7-02)", async () => {
    const { user, refresher } = renderLogin(wrong);
    await fill(user, "a@b.test", "longenoughpw");
    await user.click(submit());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^Email or password is incorrect$/,
    );
    expect(submit()).toBeEnabled();
    expect(email()).toHaveValue("a@b.test");
    expect(refresher.refresh).not.toHaveBeenCalled();
    expect(screen.getByTestId("path")).toHaveTextContent("/login");
  });

  it("12 successful login starts the session and lands on /knowledge (AC-1.7-02)", async () => {
    const { user, calls, startSession } = renderLogin(() =>
      json(200, { access_token: "T1", expires_in: 900 }),
    );
    await fill(user, " Admin@Example.com ", "secret-pw");
    await user.click(submit());
    expect(await screen.findByText("KNOWLEDGE")).toBeInTheDocument();
    expect(JSON.parse(calls[0]!.init.body as string).email).toBe(
      "Admin@Example.com",
    );
    expect(startSession).toHaveBeenCalledTimes(1);
    expect(startSession).toHaveBeenCalledWith("T1");
  });

  function realProvider() {
    const store = createTokenStore();
    const calls: { url: string; headers: Headers }[] = [];
    const fetchImpl = vi.fn(async (url: string, init: RequestInit = {}) => {
      calls.push({ url, headers: new Headers(init.headers) });
      if (url.endsWith("/auth/refresh"))
        return json(401, errBody("unauthorized", "no"));
      if (url.endsWith("/auth/login")) {
        return json(200, { access_token: "L1", expires_in: 900 });
      }
      if (url.endsWith("/auth/me")) return json(200, ME);
      return json(404, errBody("not_found", "x"));
    }) as unknown as typeof fetch;
    const refresher = createRefresher({
      fetchImpl,
      locks: createFakeLocks(),
      store,
    });
    const client = createApiClient({ fetchImpl, store, refresher });
    function Knowledge(): ReactNode {
      const auth = useAuth();
      useEffect(() => undefined);
      return (
        <div>
          <span data-testid="status">{auth.status}</span>
          <span data-testid="who">{auth.user?.email}</span>
        </div>
      );
    }
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={["/login"]}>
          <AuthProvider client={client} store={store} refresher={refresher}>
            <Routes>
              <Route path="/login" element={<LoginPage client={client} />} />
              <Route path="/knowledge" element={<Knowledge />} />
            </Routes>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    return { store, calls, user: userEvent.setup() };
  }

  it("13 real AuthProvider: token, /auth/me, authenticated on /knowledge (AC-1.7-02)", async () => {
    const { store, calls, user } = realProvider();
    await waitFor(() =>
      expect(calls.some((c) => c.url.endsWith("/auth/refresh"))).toBe(true),
    );
    await new Promise((r) => setTimeout(r, 20));
    await fill(user, "admin@example.com", "secret-pw");
    await user.click(submit());
    expect(await screen.findByTestId("status")).toHaveTextContent(
      "authenticated",
    );
    expect(screen.getByTestId("who")).toHaveTextContent("admin@example.com");
    const me = calls.find((c) => c.url.endsWith("/auth/me"))!;
    expect(me.headers.get("Authorization")).toBe("Bearer L1");
    expect(store.getAccessToken()).toBe("L1");
  });

  it("29 a successful login writes nothing to Web Storage (NFR-1.7-01)", async () => {
    localStorage.clear();
    sessionStorage.clear();
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const { user, calls } = realProvider();
    await waitFor(() =>
      expect(calls.some((c) => c.url.endsWith("/auth/refresh"))).toBe(true),
    );
    await new Promise((r) => setTimeout(r, 20));
    await fill(user, "admin@example.com", "secret-pw");
    await user.click(submit());
    await screen.findByTestId("status");
    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("14 shows a loading state and ignores a second submit (NFR-1.7-02)", async () => {
    let resolve!: (r: Response) => void;
    const { user, calls } = renderLogin(
      () => new Promise<Response>((r) => (resolve = r)),
    );
    await fill(user, "a@b.test", "pw-long-enough");
    await user.click(submit());
    const btn = await screen.findByRole("button", { name: "Logging in…" });
    expect(btn).toBeDisabled();
    await user.click(btn);
    await user.type(password(), "{Enter}");
    expect(calls).toHaveLength(1);
    resolve(json(401, errBody("invalid_credentials", "x")));
    const again = await screen.findByRole("button", { name: "Log in" });
    expect(again).toBeEnabled();
  });

  it("15 session-ended notice shows on /login above the form", () => {
    renderLogin(never, {
      state: { notice: "Your session has ended. Please log in again." },
    });
    const notice = screen.getByRole("status");
    expect(notice).toHaveTextContent(
      "Your session has ended. Please log in again.",
    );
    expect(
      notice.compareDocumentPosition(email()) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("15b no status element without a notice", () => {
    renderLogin(never);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("16 other API errors show their message, never raw JSON or HTML", async () => {
    const cases: [Handler, string][] = [
      [
        () => new Response("<html>oops</html>", { status: 500 }),
        GENERIC_ERROR_MESSAGE,
      ],
      [
        () => {
          throw new TypeError("Failed to fetch");
        },
        "Can't reach the server.",
      ],
      [
        () =>
          json(
            429,
            errBody("rate_limited", "Too many attempts, try again shortly."),
          ),
        "Too many attempts, try again shortly.",
      ],
    ];
    for (const [handler, text] of cases) {
      const { user } = renderLogin(handler);
      await fill(user, "a@b.test", "pw-long-enough");
      await user.click(submit());
      expect(await screen.findByRole("alert")).toHaveTextContent(text);
      expect(document.body.textContent).not.toContain("<html>");
      expect(document.body.textContent).not.toContain('{"error"');
      expect(document.body.textContent).not.toContain("request_id");
      document.body.innerHTML = "";
    }
  });

  it("17 password show/hide toggle", async () => {
    const { user, fetchImpl } = renderLogin(never);
    await user.type(password(), "secret");
    const show = screen.getByRole("button", { name: "Show password" });
    expect(show).toHaveAttribute("aria-pressed", "false");
    await user.click(show);
    expect(password()).toHaveAttribute("type", "text");
    const hide = screen.getByRole("button", { name: "Hide password" });
    expect(hide).toHaveAttribute("aria-pressed", "true");
    await user.click(hide);
    expect(password()).toHaveAttribute("type", "password");
    expect(
      screen.getByRole("button", { name: "Show password" }),
    ).toHaveAttribute("aria-pressed", "false");
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("18 editing a field clears that field's error and the form error", async () => {
    const { user } = renderLogin(wrong);
    await user.click(submit());
    expect(screen.getByText("Enter your email")).toBeInTheDocument();
    await user.type(email(), "a");
    expect(screen.queryByText("Enter your email")).toBeNull();
    expect(screen.getByText("Enter your password")).toBeInTheDocument();
    await user.clear(email());
    await fill(user, "a@b.test", "pw-long-enough");
    await user.click(submit());
    await screen.findByRole("alert");
    await user.type(password(), "x");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("19 login succeeds but /auth/me fails: message shown, no navigation", async () => {
    const { user } = renderLogin(
      () => json(200, { access_token: "T1", expires_in: 900 }),
      {
        startSession: () =>
          Promise.reject(
            new ApiError(500, "internal_error", GENERIC_ERROR_MESSAGE),
          ),
      },
    );
    await fill(user, "a@b.test", "pw-long-enough");
    await user.click(submit());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      GENERIC_ERROR_MESSAGE,
    );
    expect(screen.queryByText("KNOWLEDGE")).toBeNull();
    expect(screen.getByTestId("path")).toHaveTextContent("/login");
    expect(submit()).toBeEnabled();
  });

  it("19b failed /auth/me after login: logout is sent with the issued bearer, form stays busy until it returns (WR-03, WR-04)", async () => {
    let releaseLogout: () => void = () => undefined;
    const logoutGate = new Promise<void>((r) => {
      releaseLogout = r;
    });
    const { user, calls } = renderLogin(
      async (url) => {
        if (url.endsWith("/auth/logout")) {
          await logoutGate;
          return new Response(null, { status: 204 });
        }
        return json(200, { access_token: "T1", expires_in: 900 });
      },
      {
        startSession: () =>
          Promise.reject(
            new ApiError(500, "internal_error", GENERIC_ERROR_MESSAGE),
          ),
      },
    );
    await fill(user, "a@b.test", "pw-long-enough");
    await user.click(submit());
    await waitFor(() =>
      expect(calls.some((c) => c.url.endsWith("/auth/logout"))).toBe(true),
    );
    const logout = calls.find((c) => c.url.endsWith("/auth/logout"))!;
    expect(logout.init.method).toBe("POST");
    expect(new Headers(logout.init.headers).get("Authorization")).toBe(
      "Bearer T1",
    );
    expect(submit()).toBeDisabled();
    expect(screen.queryByRole("alert")).toBeNull();
    releaseLogout();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      GENERIC_ERROR_MESSAGE,
    );
    expect(submit()).toBeEnabled();
  });

  it("19c a failing logout does not replace the original error", async () => {
    const { user } = renderLogin(
      (url) =>
        url.endsWith("/auth/logout")
          ? Promise.reject(new TypeError("network down"))
          : json(200, { access_token: "T1", expires_in: 900 }),
      {
        startSession: () =>
          Promise.reject(
            new ApiError(500, "internal_error", GENERIC_ERROR_MESSAGE),
          ),
      },
    );
    await fill(user, "a@b.test", "pw-long-enough");
    await user.click(submit());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      GENERIC_ERROR_MESSAGE,
    );
    expect(submit()).toBeEnabled();
  });
});
