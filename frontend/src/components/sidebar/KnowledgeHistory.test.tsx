import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router";
import { renderWithProviders } from "@/test/render";
import { AuthContext, type AuthContextValue } from "@/auth/AuthContext";
import { AdminModeProvider } from "@/auth/AdminModeProvider";
import { createTokenStore } from "@/auth/tokenStore";
import type { ApiClient, ApiRequestInit } from "@/api/client";
import { ApiError } from "@/api/errors";
import type { ChatSummary } from "@/api/types";
import { AppLayout } from "@/components/layout/AppLayout";

const ME = {
  id: "u1",
  email: "user@example.com",
  role: "user",
  organization_id: "o1",
  organization_name: "Org",
  passkey_set: false,
  must_change_password: false,
} as const;

const NOT_FOUND = "This chat doesn't exist or you don't have access.";
const NETWORK = "Can't reach the server.";

const DAY = 24 * 60 * 60 * 1000;

function mk(id: string, title: string, at: Date): ChatSummary {
  return {
    id,
    mode: "kb",
    title,
    document_id: null,
    document_status: null,
    updated_at: at.toISOString(),
  };
}

function fixtures(): ChatSummary[] {
  const now = new Date();
  const startOfToday = new Date(now);
  startOfToday.setHours(0, 0, 0, 0);
  return [
    mk("c1", "Leave policy", now),
    mk(
      "c2",
      "VPN setup",
      new Date(startOfToday.getTime() - 12 * 60 * 60 * 1000),
    ),
    mk("c4", "Expense limits", new Date(now.getTime() - 20 * DAY)),
  ];
}

interface Hooks {
  get?: () => unknown;
  post?: () => unknown;
  patch?: () => unknown;
  del?: () => unknown;
}

interface Call {
  method: string;
  path: string;
  json?: unknown;
}

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function PathProbe() {
  return <div data-testid="path">{useLocation().pathname}</div>;
}

function Sentinel() {
  return <div data-testid="sentinel">page</div>;
}

function setup(route = "/knowledge", hooks: Hooks = {}, initial = fixtures()) {
  const chats = [...initial];
  const calls: Call[] = [];
  const request = vi.fn(async (path: string, init: ApiRequestInit = {}) => {
    const method = init.method ?? "GET";
    calls.push({ method, path, json: init.json });
    if (method === "GET" && path === "/chats?mode=kb") {
      await hooks.get?.();
      return chats.map((c) => ({ ...c }));
    }
    if (method === "POST" && path === "/chats") {
      await hooks.post?.();
      const created = mk("c3", "New chat", new Date());
      chats.unshift(created);
      return { ...created };
    }
    const m = /^\/chats\/([^/]+)$/.exec(path);
    if (m && method === "PATCH") {
      await hooks.patch?.();
      const row = chats.find((c) => c.id === m[1]);
      if (row) row.title = (init.json as { title: string }).title;
      return { ...row };
    }
    if (m && method === "DELETE") {
      await hooks.del?.();
      const i = chats.findIndex((c) => c.id === m[1]);
      if (i >= 0) chats.splice(i, 1);
      return undefined;
    }
    throw new Error(`unexpected ${method} ${path}`);
  });
  const client = { request } as unknown as ApiClient;
  const adminClient = {
    request: vi.fn(async () => undefined),
  } as unknown as ApiClient;
  const value: AuthContextValue = {
    status: "authenticated",
    user: ME,
    startSession: vi.fn(),
    logout: vi.fn(async () => undefined),
  };
  const utils = renderWithProviders(
    <AuthContext.Provider value={value}>
      <AdminModeProvider client={adminClient} store={createTokenStore()}>
        <PathProbe />
        <Routes>
          <Route element={<AppLayout client={client} />}>
            <Route path="/knowledge" element={<Sentinel />} />
            <Route path="/knowledge/:chatId" element={<Sentinel />} />
          </Route>
        </Routes>
      </AdminModeProvider>
    </AuthContext.Provider>,
    { route },
  );
  const count = (method: string, path?: string) =>
    calls.filter(
      (c) => c.method === method && (path === undefined || c.path === path),
    ).length;
  return { ...utils, user: userEvent.setup(), calls, chats, count };
}

const region = () =>
  screen.getByRole("region", { name: "Company Knowledge chats" });
const path = () => screen.getByTestId("path").textContent;

async function openMenu(
  user: ReturnType<typeof userEvent.setup>,
  title: string,
  item: "Rename" | "Delete",
) {
  await user.click(
    await screen.findByRole("button", { name: `Actions for ${title}` }),
  );
  await user.click(await screen.findByRole("menuitem", { name: item }));
}

beforeEach(() => {
  localStorage.clear();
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

describe("KnowledgeHistory list", () => {
  it("8 FR-3.4-01 lists KB chats grouped by date, active row marked", async () => {
    const { count } = setup("/knowledge/c1");
    const leave = await screen.findByRole("link", { name: "Leave policy" });
    expect(count("GET", "/chats?mode=kb")).toBe(1);
    const r = region();
    expect(
      within(within(r).getByRole("region", { name: "Today" })).getByText(
        "Leave policy",
      ),
    ).toBeInTheDocument();
    expect(
      within(within(r).getByRole("region", { name: "Yesterday" })).getByText(
        "VPN setup",
      ),
    ).toBeInTheDocument();
    expect(
      within(within(r).getByRole("region", { name: "Older" })).getByText(
        "Expense limits",
      ),
    ).toBeInTheDocument();
    expect(leave).toHaveAttribute("href", "/knowledge/c1");
    expect(leave).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "VPN setup" })).not.toHaveAttribute(
      "aria-current",
    );
  });

  it("9 NFR-3.4-02 loading shows five skeleton rows", () => {
    setup("/knowledge", { get: () => new Promise(() => {}) });
    const r = region();
    expect(within(r).getByRole("status")).toHaveTextContent("Loading chats…");
    expect(r.querySelectorAll("[data-skeleton-row]")).toHaveLength(5);
    expect(r).toHaveAttribute("aria-busy", "true");
  });

  it("10 a failed list load shows the message and Try again refetches", async () => {
    let first = true;
    const { user, count } = setup("/knowledge", {
      get: () => {
        if (first) {
          first = false;
          throw new ApiError(
            503,
            "upstream_unavailable",
            "The assistant is temporarily unavailable, please try again.",
          );
        }
      },
    });
    expect(await within(region()).findByRole("alert")).toHaveTextContent(
      "The assistant is temporarily unavailable, please try again.",
    );
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(
      await screen.findByRole("link", { name: "Leave policy" }),
    ).toBeInTheDocument();
    expect(count("GET", "/chats?mode=kb")).toBe(2);
  });

  it("11 an empty list shows No chats yet", async () => {
    setup("/knowledge", {}, []);
    expect(await within(region()).findByText("No chats yet")).toBeVisible();
  });

  it("12 NFR-3.4-01 titles render as plain text", async () => {
    const title = '<img src=x onerror="alert(1)">';
    setup("/knowledge", {}, [mk("c9", title, new Date())]);
    expect(await within(region()).findByText(title)).toBeInTheDocument();
    expect(region().querySelector("img")).toBeNull();
  });
});

describe("New chat", () => {
  it("13 FR-3.4-01 creates a chat once and opens it", async () => {
    const gate = deferred();
    const { user, count, calls } = setup("/knowledge", {
      post: () => gate.promise,
    });
    await screen.findByRole("link", { name: "Leave policy" });
    const btn = screen.getByRole("button", { name: "New chat" });
    await user.click(btn);
    await user.click(btn);
    await waitFor(() => expect(btn).toBeDisabled());
    expect(btn).toHaveAttribute("aria-busy", "true");
    gate.resolve();
    await waitFor(() => expect(path()).toBe("/knowledge/c3"));
    expect(count("POST", "/chats")).toBe(1);
    expect(calls.find((c) => c.method === "POST")?.json).toEqual({
      mode: "kb",
    });
    const today = within(region()).getByRole("region", { name: "Today" });
    const links = await within(today).findAllByRole("link");
    expect(links[0]).toHaveTextContent("New chat");
    expect(links[0]).toHaveAttribute("aria-current", "page");
  });

  it("14 failure shows one sentence and stays put", async () => {
    const { user } = setup("/knowledge", {
      post: () => {
        throw new ApiError(0, "network_error", NETWORK);
      },
    });
    await user.click(screen.getByRole("button", { name: "New chat" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(NETWORK);
    expect(path()).toBe("/knowledge");
    expect(screen.getByRole("button", { name: "New chat" })).toBeEnabled();
  });
});

describe("rename", () => {
  it("15 AC-3.4-01 updates the list without reload", async () => {
    const gate = deferred();
    const { user, calls } = setup("/knowledge/c1", {
      patch: () => gate.promise,
    });
    const sentinel = await screen.findByTestId("sentinel");
    await openMenu(user, "VPN setup", "Rename");
    const input = await screen.findByRole("textbox", { name: "Chat title" });
    await waitFor(() => expect(input).toHaveFocus());
    expect(input).toHaveValue("VPN setup");
    await user.clear(input);
    await user.type(input, "VPN on Windows{Enter}");
    const patch = calls.find((c) => c.method === "PATCH");
    expect(patch?.path).toBe("/chats/c2");
    expect(patch?.json).toEqual({ title: "VPN on Windows" });
    expect(
      await screen.findByRole("link", { name: "VPN on Windows" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Actions for VPN on Windows" }),
    ).toHaveAttribute("aria-busy", "true");
    gate.resolve();
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Actions for VPN on Windows" }),
      ).not.toHaveAttribute("aria-busy"),
    );
    expect(
      screen.getByRole("link", { name: "VPN on Windows" }),
    ).toBeInTheDocument();
    expect(path()).toBe("/knowledge/c1");
    expect(screen.getByTestId("sentinel")).toBe(sentinel);
  });

  it("16 Escape cancels without a request", async () => {
    const { user, count } = setup("/knowledge/c1");
    await openMenu(user, "VPN setup", "Rename");
    const input = await screen.findByRole("textbox", { name: "Chat title" });
    await user.type(input, "x{Escape}");
    expect(count("PATCH")).toBe(0);
    const link = await screen.findByRole("link", { name: "VPN setup" });
    await waitFor(() => expect(link).toHaveFocus());
  });

  it("17 whitespace-only or unchanged sends nothing", async () => {
    const { user, count } = setup("/knowledge/c1");
    await openMenu(user, "VPN setup", "Rename");
    let input = await screen.findByRole("textbox", { name: "Chat title" });
    await user.clear(input);
    await user.type(input, "   {Enter}");
    expect(
      await screen.findByRole("link", { name: "VPN setup" }),
    ).toBeVisible();
    await openMenu(user, "VPN setup", "Rename");
    input = await screen.findByRole("textbox", { name: "Chat title" });
    await user.clear(input);
    await user.type(input, "VPN setup{Enter}");
    expect(
      await screen.findByRole("link", { name: "VPN setup" }),
    ).toBeVisible();
    expect(count("PATCH")).toBe(0);
  });

  it("18 the input caps titles at 200 characters", async () => {
    const { user, calls } = setup("/knowledge/c1");
    await openMenu(user, "VPN setup", "Rename");
    const input = await screen.findByRole("textbox", { name: "Chat title" });
    expect(input).toHaveAttribute("maxlength", "200");
    await user.clear(input);
    await user.type(input, `${"a".repeat(205)}{Enter}`);
    await waitFor(() =>
      expect(calls.some((c) => c.method === "PATCH")).toBe(true),
    );
    const sent = calls.find((c) => c.method === "PATCH")?.json as {
      title: string;
    };
    expect(sent.title).toHaveLength(200);
  });

  it("19 FS-3.1 422 restores the old title with an inline message", async () => {
    const { user } = setup("/knowledge/c1", {
      patch: () => {
        throw new ApiError(
          422,
          "validation_error",
          "Some fields are missing or invalid.",
        );
      },
    });
    await openMenu(user, "VPN setup", "Rename");
    const input = await screen.findByRole("textbox", { name: "Chat title" });
    await user.clear(input);
    await user.type(input, "Other{Enter}");
    expect(await within(region()).findByRole("alert")).toHaveTextContent(
      "Some fields are missing or invalid.",
    );
    expect(
      await screen.findByRole("link", { name: "VPN setup" }),
    ).toBeVisible();
    expect(screen.queryByRole("link", { name: "Other" })).toBeNull();
  });

  it("19b FS-3.1 404 restores the title, shows the sentence and refetches", async () => {
    const { user, count } = setup("/knowledge/c1", {
      patch: () => {
        throw new ApiError(404, "not_found", NOT_FOUND);
      },
    });
    await screen.findByRole("link", { name: "VPN setup" });
    const before = count("GET", "/chats?mode=kb");
    await openMenu(user, "VPN setup", "Rename");
    const input = await screen.findByRole("textbox", { name: "Chat title" });
    await user.clear(input);
    await user.type(input, "Other{Enter}");
    expect(await within(region()).findByRole("alert")).toHaveTextContent(
      NOT_FOUND,
    );
    expect(
      await screen.findByRole("link", { name: "VPN setup" }),
    ).toBeVisible();
    await waitFor(() =>
      expect(count("GET", "/chats?mode=kb")).toBe(before + 1),
    );
  });
});

describe("delete", () => {
  it("20 AC-3.4-01 deleting the open chat removes it and opens a new chat", async () => {
    const { user, calls, count } = setup("/knowledge/c1");
    await openMenu(user, "Leave policy", "Delete");
    const dialog = await screen.findByRole("dialog", {
      name: "Delete this chat?",
    });
    expect(within(dialog).getByText("This can't be undone.")).toBeVisible();
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(path()).toBe("/knowledge/c3"));
    expect(screen.queryByRole("dialog")).toBeNull();
    const order = calls
      .filter((c) => c.method === "DELETE" || c.method === "POST")
      .map((c) => `${c.method} ${c.path}`);
    expect(order).toEqual(["DELETE /chats/c1", "POST /chats"]);
    expect(count("POST", "/chats")).toBe(1);
    expect(screen.queryByRole("link", { name: "Leave policy" })).toBeNull();
    const row = await screen.findByRole("link", { name: "New chat" });
    expect(row).toHaveAttribute("aria-current", "page");
  });

  it("21 NFR-3.4-02 delete shows a busy state", async () => {
    const gate = deferred();
    const { user } = setup("/knowledge/c1", { del: () => gate.promise });
    await openMenu(user, "VPN setup", "Delete");
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    const busy = await within(dialog).findByRole("button", {
      name: /Deleting…/,
    });
    expect(busy).toBeDisabled();
    expect(
      within(dialog).getByRole("button", { name: "Cancel" }),
    ).toBeDisabled();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    gate.resolve();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("22 deleting a chat that is not open creates no chat", async () => {
    const { user, count } = setup("/knowledge/c1");
    await openMenu(user, "VPN setup", "Delete");
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(count("DELETE", "/chats/c2")).toBe(1);
    expect(count("POST")).toBe(0);
    expect(path()).toBe("/knowledge/c1");
    await waitFor(() =>
      expect(screen.queryByRole("link", { name: "VPN setup" })).toBeNull(),
    );
  });

  it("23 Cancel sends nothing", async () => {
    const { user, count } = setup("/knowledge/c1");
    await openMenu(user, "VPN setup", "Delete");
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(count("DELETE")).toBe(0);
    expect(screen.getByRole("link", { name: "VPN setup" })).toBeVisible();
  });

  it("24 FS-3.1 404 on delete shows the sentence and refetches", async () => {
    const { user, count } = setup("/knowledge/c1", {
      del: () => {
        throw new ApiError(404, "not_found", NOT_FOUND);
      },
    });
    await screen.findByRole("link", { name: "VPN setup" });
    const before = count("GET", "/chats?mode=kb");
    await openMenu(user, "VPN setup", "Delete");
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      NOT_FOUND,
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(
      within(dialog).getByRole("button", { name: "Delete" }),
    ).toBeEnabled();
    await waitFor(() =>
      expect(count("GET", "/chats?mode=kb")).toBe(before + 1),
    );
  });

  it("25 delete of the open chat succeeds but the new chat fails", async () => {
    const { user } = setup("/knowledge/c1", {
      post: () => {
        throw new ApiError(0, "network_error", NETWORK);
      },
    });
    await openMenu(user, "Leave policy", "Delete");
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(path()).toBe("/knowledge"));
    expect(await within(region()).findByRole("alert")).toHaveTextContent(
      NETWORK,
    );
    expect(screen.queryByRole("link", { name: "Leave policy" })).toBeNull();
  });
});
