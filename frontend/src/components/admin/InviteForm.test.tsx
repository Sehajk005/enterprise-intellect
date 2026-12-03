import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createApiClient } from "@/api/client";
import { GENERIC_ERROR_MESSAGE } from "@/api/errors";
import { createRefresher } from "@/auth/refresh";
import { createTokenStore } from "@/auth/tokenStore";
import { createFakeLocks } from "@/test/fakeLocks";
import { renderWithProviders } from "@/test/render";
import { InviteForm } from "./InviteForm";

const CODE_1 = "ABCD-EFGH-JKMN-PQRS-TVWX-YZ01-23"; // pragma: allowlist secret
const CODE_2 = "2345-6789-ABCD-EFGH-JKMN-PQRS-TV"; // pragma: allowlist secret
const EXPIRES = "2026-12-10T12:00:00Z";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status });
const errBody = (code: string, message: string) => ({
  error: { code, message, request_id: "r", details: {} },
});
const ok = (code: string) => () => json(201, { code, expires_at: EXPIRES });

type Responder = (init: RequestInit) => Response | Promise<Response>;

function setup(
  respond: Responder | Responder[],
  userOpts?: Parameters<typeof userEvent.setup>[0],
) {
  const store = createTokenStore();
  store.setAccessToken("A1");
  store.setAdminToken("ADM1");
  const calls: { url: string; init: RequestInit }[] = [];
  const queue = Array.isArray(respond) ? [...respond] : null;
  const fetchImpl = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push({ url, init });
    const r = queue ? (queue.shift() ?? queue[0]) : (respond as Responder);
    return r(init);
  }) as unknown as typeof fetch;
  const refresher = createRefresher({
    fetchImpl,
    locks: createFakeLocks(),
    store,
  });
  const client = createApiClient({ fetchImpl, store, refresher });
  const user = userEvent.setup(userOpts);
  const utils = renderWithProviders(<InviteForm client={client} />);
  return { store, client, calls, fetchImpl, user, ...utils };
}

const combo = () => screen.getByRole("combobox", { name: "Expires after" });
const generate = () => screen.getByRole("button", { name: /^Generat/ });
const region = () => screen.queryByRole("region", { name: "Invite code" });

async function choose(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(combo());
  await user.click(await screen.findByRole("option", { name: label }));
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("InviteForm", () => {
  it("4 FR-1.7-06 shows the expiry picker set to 7 days and the Generate button, and fetches nothing", async () => {
    const s = setup(ok(CODE_1));
    expect(combo()).toHaveTextContent("7 days");
    expect(generate()).toHaveTextContent("Generate");
    expect(region()).toBeNull();
    await s.user.click(combo());
    const options = await screen.findAllByRole("option");
    expect(options).toHaveLength(30);
    expect(options[0]).toHaveTextContent("1 day");
    expect(options[29]).toHaveTextContent("30 days");
    expect(s.fetchImpl).not.toHaveBeenCalled();
  });

  it("5 FR-1.7-06 / AC-1.7-05 Generate with a chosen expiry shows the code once with Copy and the note", async () => {
    const s = setup(ok(CODE_1));
    await choose(s.user, "14 days");
    await s.user.click(generate());
    const r = await screen.findByRole("region", { name: "Invite code" });
    expect(s.calls).toHaveLength(1);
    expect(s.calls[0].url).toBe("/api/v1/admin/invites");
    expect(s.calls[0].init.body).toBe('{"expires_in_days":14}');
    expect(r.querySelector("code")?.textContent).toBe(CODE_1);
    expect(within(r).getByRole("button", { name: "Copy" })).toBeInTheDocument();
    expect(
      within(r).getByText("This code won't be shown again."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Invite code generated.",
    );
  });

  it("6 FR-1.7-06 Generate without changing the picker sends the 7-day default", async () => {
    const s = setup(ok(CODE_1));
    await s.user.click(generate());
    await screen.findByRole("region", { name: "Invite code" });
    expect(s.calls[0].init.body).toBe('{"expires_in_days":7}');
  });

  it("7 NFR-1.7-02 Generate shows a loading state and sends one request", async () => {
    let release: (r: Response) => void = () => {};
    const held = new Promise<Response>((resolve) => {
      release = resolve;
    });
    const s = setup(() => held);
    await s.user.click(generate());
    await waitFor(() => expect(generate()).toHaveTextContent("Generating…"));
    await s.user.click(generate());
    await s.user.keyboard("{Enter}");
    expect(generate()).toBeDisabled();
    expect(combo()).toBeDisabled();
    expect(s.calls).toHaveLength(1);
    await act(async () => {
      release(json(201, { code: CODE_1, expires_at: EXPIRES }));
      await held;
    });
    expect(
      await screen.findByRole("region", { name: "Invite code" }),
    ).toBeInTheDocument();
    expect(generate()).toHaveTextContent("Generate");
    expect(generate()).toBeEnabled();
    expect(s.calls).toHaveLength(1);
  });

  it("8 FR-1.7-06 Copy writes the exact code to the clipboard and confirms", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup(ok(CODE_1), { advanceTimers: vi.advanceTimersByTime });
    await s.user.click(generate());
    await screen.findByRole("region", { name: "Invite code" });
    await s.user.click(screen.getByRole("button", { name: "Copy" }));
    expect(await navigator.clipboard.readText()).toBe(CODE_1);
    expect(
      await screen.findByRole("button", { name: "Copied" }),
    ).toBeInTheDocument();
    act(() => void vi.advanceTimersByTime(2000));
    expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
  });

  it.each(["rejected", "missing"])(
    "9 Copy failure (%s) shows the fallback message and keeps the code",
    async (kind) => {
      const s = setup(ok(CODE_1));
      await s.user.click(generate());
      await screen.findByRole("region", { name: "Invite code" });
      if (kind === "rejected") {
        vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(
          new Error("denied"),
        );
      } else {
        Object.defineProperty(navigator, "clipboard", {
          value: undefined,
          configurable: true,
        });
      }
      await s.user.click(screen.getByRole("button", { name: "Copy" }));
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Couldn't copy. Select the code and copy it.",
      );
      expect(screen.getByText(CODE_1)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    },
  );

  it.each([
    [
      "422",
      () =>
        json(
          422,
          errBody("validation_error", "Some fields are missing or invalid."),
        ),
      "Some fields are missing or invalid.",
    ],
    [
      "403 forbidden",
      () => json(403, errBody("forbidden", "You don't have access to this.")),
      "You don't have access to this.",
    ],
    [
      "500 html",
      () => new Response("<html>oops</html>", { status: 500 }),
      GENERIC_ERROR_MESSAGE,
    ],
    [
      "network",
      () => Promise.reject(new TypeError("fail")) as unknown as Response,
      "Can't reach the server.",
    ],
  ])(
    "10 Error row: %s shows its message, never raw JSON",
    async (_n, respond, text) => {
      const s = setup(respond);
      await s.user.click(generate());
      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toBe(text);
      expect(alert.textContent).not.toContain("{");
      expect(region()).toBeNull();
      expect(generate()).toBeEnabled();
    },
  );

  it("11 FR-1.7-05 an admin 403 on Generate shows no inline error and keeps the chosen expiry", async () => {
    const s = setup(() =>
      json(
        403,
        errBody("admin_session_required", "Unlock Admin Mode to continue."),
      ),
    );
    const events: string[] = [];
    s.store.subscribe((e) => events.push(e.type));
    await choose(s.user, "14 days");
    await s.user.click(generate());
    await waitFor(() => expect(events).toEqual(["admin_session_required"]));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(combo()).toHaveTextContent("14 days");
    expect(generate()).toBeEnabled();
  });

  it("12 Generating again replaces the code; a failed retry keeps the last code", async () => {
    const s = setup([
      ok(CODE_1),
      ok(CODE_2),
      () =>
        json(
          500,
          errBody(
            "internal_error",
            "Something went wrong on our side. Please try again.",
          ),
        ),
    ]);
    await s.user.click(generate());
    await screen.findByText(CODE_1);
    await s.user.click(generate());
    await screen.findByText(CODE_2);
    expect(screen.queryByText(CODE_1)).toBeNull();
    await s.user.click(generate());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Something went wrong on our side. Please try again.",
    );
    expect(screen.getByText(CODE_2)).toBeInTheDocument();
    expect(s.calls).toHaveLength(3);
  });

  it("13 AC-1.7-05 the code is gone after the form remounts", async () => {
    const s = setup(ok(CODE_1));
    await s.user.click(generate());
    await screen.findByText(CODE_1);
    s.unmount();
    renderWithProviders(<InviteForm client={s.client} />);
    expect(region()).toBeNull();
    expect(document.body.textContent).not.toContain(CODE_1);
    expect(combo()).toHaveTextContent("7 days");
    expect(s.calls).toHaveLength(1);
  });
});
