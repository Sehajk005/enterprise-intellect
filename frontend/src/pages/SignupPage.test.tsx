import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createApiClient } from "../api/client";
import { AuthContext } from "../auth/AuthContext";
import { createTokenStore } from "../auth/tokenStore";
import { LoginPage } from "./LoginPage";
import { SignupPage } from "./SignupPage";

afterEach(() => vi.restoreAllMocks());

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status });
const errBody = (
  code: string,
  message: string,
  details: Record<string, unknown> = {},
) => ({
  error: { code, message, request_id: "r", details },
});

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

function renderSignup(handler: Handler) {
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
  const startSession = vi.fn(async () => undefined);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={["/signup"]}>
        <AuthContext.Provider
          value={{
            status: "anonymous",
            user: null,
            startSession,
            logout: vi.fn(async () => undefined),
          }}
        >
          <Routes>
            <Route path="/signup" element={<SignupPage client={client} />} />
            <Route path="/login" element={<LoginPage client={client} />} />
          </Routes>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { calls, fetchImpl, startSession, user: userEvent.setup() };
}

const invite = () => screen.getByLabelText("Invite code");
const email = () => screen.getByLabelText("Email");
const pw = () => screen.getByLabelText("Password");
const confirm = () => screen.getByLabelText("Confirm password");
const submit = () =>
  screen.getByRole("button", { name: /^Create account|^Creating account/ });
const never: Handler = () => {
  throw new Error("no request expected");
};

async function fillAll(
  user: ReturnType<typeof userEvent.setup>,
  v: { invite?: string; email?: string; pw?: string; confirm?: string } = {},
) {
  await user.type(invite(), v.invite ?? "abcd-efgh");
  await user.type(email(), v.email ?? "new@x.test");
  await user.type(pw(), v.pw ?? "0123456789");
  await user.type(confirm(), v.confirm ?? v.pw ?? "0123456789");
}

describe("SignupPage", () => {
  it("20 renders invite code, email, password with hint, confirm, button and link (AC-1.7-02)", () => {
    renderSignup(never);
    const labels = Array.from(document.querySelectorAll("label")).map(
      (l) => l.textContent,
    );
    expect(labels).toEqual([
      "Invite code",
      "Email",
      "Password",
      "Confirm password",
    ]);
    const id = pw().getAttribute("aria-describedby")!;
    expect(document.getElementById(id)).toHaveTextContent(
      "At least 10 characters",
    );
    expect(pw()).toHaveAttribute("autocomplete", "new-password");
    expect(confirm()).toHaveAttribute("autocomplete", "new-password");
    expect(
      screen.getByRole("button", { name: "Create account" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Log in" })).toHaveAttribute(
      "href",
      "/login",
    );
  });

  it("21 empty submit shows the four field messages and sends nothing (AC-1.7-02)", async () => {
    const { user, fetchImpl } = renderSignup(never);
    await user.click(submit());
    for (const m of [
      "Enter your invite code",
      "Enter your email",
      "Enter your password",
      "Confirm your password",
    ]) {
      expect(screen.getByText(m)).toBeVisible();
    }
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(invite()).toHaveFocus();
  });

  it("22 short password and mismatched confirmation show field messages (AC-1.7-02)", async () => {
    const a = renderSignup(never);
    await fillAll(a.user, { pw: "123456789" });
    await a.user.click(submit());
    const msg = screen.getByText("Password must be at least 10 characters");
    expect(
      document.getElementById(pw().getAttribute("aria-describedby")!),
    ).toBe(msg);
    expect(screen.queryByText("At least 10 characters")).toBeNull();
    expect(a.fetchImpl).not.toHaveBeenCalled();
    document.body.innerHTML = "";

    const b = renderSignup(never);
    await fillAll(b.user, { pw: "0123456789", confirm: "0123456788" });
    await b.user.click(submit());
    expect(screen.getByText("Passwords do not match")).toBeVisible();
    expect(b.fetchImpl).not.toHaveBeenCalled();
  });

  it("23 invite_invalid shows the App Flows message (AC-1.7-02)", async () => {
    const { user } = renderSignup(() =>
      json(400, errBody("invite_invalid", "x")),
    );
    await fillAll(user);
    await user.click(submit());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^This invite code is invalid or has expired$/,
    );
    expect(invite()).toHaveValue("abcd-efgh");
    expect(submit()).toBeEnabled();
  });

  it("24 email_taken shows the App Flows message (AC-1.7-02)", async () => {
    const { user } = renderSignup(() => json(409, errBody("email_taken", "x")));
    await fillAll(user);
    await user.click(submit());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^An account with this email already exists$/,
    );
  });

  it("25 server 422 maps to field messages; unknown fields fall back to the message", async () => {
    const a = renderSignup(() =>
      json(
        422,
        errBody("validation_error", "Some fields are missing or invalid.", {
          fields: [
            {
              field: "body.password_confirm",
              message: "Value error, Passwords do not match",
            },
          ],
        }),
      ),
    );
    await fillAll(a.user);
    await a.user.click(submit());
    expect(await screen.findByText("Passwords do not match")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
    document.body.innerHTML = "";

    const b = renderSignup(() =>
      json(
        422,
        errBody("validation_error", "Some fields are missing or invalid.", {
          fields: [{ field: "body", message: "x" }],
        }),
      ),
    );
    await fillAll(b.user);
    await b.user.click(submit());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Some fields are missing or invalid.",
    );
  });

  it("26 success redirects to /login with the account-created notice (AC-1.7-02)", async () => {
    const { user, calls, startSession } = renderSignup(() =>
      json(201, { id: "u2", email: "New@X.test", role: "user" }),
    );
    await fillAll(user, { invite: "abcd efgh ijkl", email: " New@X.test " });
    await user.click(submit());
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Account created, please log in.",
    );
    expect(calls[0]!.init.body).toBe(
      '{"invite_code":"abcd efgh ijkl","email":"New@X.test","password":"0123456789","password_confirm":"0123456789"}',
    );
    expect(startSession).not.toHaveBeenCalled();
  });

  it("27 shows 'Creating account…' and ignores a second submit (NFR-1.7-02)", async () => {
    let resolve!: (r: Response) => void;
    const { user, calls } = renderSignup(
      () => new Promise<Response>((r) => (resolve = r)),
    );
    await fillAll(user);
    await user.click(submit());
    const btn = await screen.findByRole("button", {
      name: "Creating account…",
    });
    expect(btn).toBeDisabled();
    await user.click(btn);
    await user.type(confirm(), "{Enter}");
    expect(calls).toHaveLength(1);
    resolve(json(409, errBody("email_taken", "x")));
    expect(
      await screen.findByRole("button", { name: "Create account" }),
    ).toBeEnabled();
  });

  it('28 network error shows "Can\'t reach the server."', async () => {
    const { user } = renderSignup(() => {
      throw new TypeError("Failed to fetch");
    });
    await fillAll(user);
    await user.click(submit());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Can't reach the server.",
    );
    expect(submit()).toBeEnabled();
  });
});
