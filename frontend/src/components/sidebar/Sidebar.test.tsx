import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router";
import { renderWithProviders } from "@/test/render";
import { AuthContext, type AuthContextValue } from "@/auth/AuthContext";
import { AdminModeProvider } from "@/auth/AdminModeProvider";
import { createTokenStore } from "@/auth/tokenStore";
import type { ApiClient } from "@/api/client";
import type { Me } from "@/api/types";
import { AppLayout } from "@/components/layout/AppLayout";
import { KnowledgePage, DocumentsPage } from "@/pages";

const ME = {
  id: "u1",
  email: "admin@example.com",
  role: "admin",
  organization_id: "o1",
  organization_name: "Org",
  passkey_set: true,
  must_change_password: false,
} as const;

function PathProbe() {
  return <div data-testid="path">{useLocation().pathname}</div>;
}

function renderShell(
  logout: AuthContextValue["logout"] = vi.fn(async () => undefined),
  me: Me = ME,
) {
  const value: AuthContextValue = {
    status: "authenticated",
    user: me,
    startSession: vi.fn(),
    logout,
  };
  const request = vi.fn(async () => undefined);
  const client = { request } as unknown as ApiClient;
  const chatRequest = vi.fn(async (path: string) =>
    path.startsWith("/chats") ? [] : undefined,
  );
  const chatClient = { request: chatRequest } as unknown as ApiClient;
  const utils = renderWithProviders(
    <AuthContext.Provider value={value}>
      <AdminModeProvider client={client} store={createTokenStore()}>
        <PathProbe />
        <Routes>
          <Route element={<AppLayout client={chatClient} />}>
            <Route path="/knowledge" element={<KnowledgePage />} />
            <Route path="/documents" element={<DocumentsPage />} />
          </Route>
        </Routes>
      </AdminModeProvider>
    </AuthContext.Provider>,
    { route: "/knowledge" },
  );
  return { ...utils, user: userEvent.setup(), logout, request, chatRequest };
}

beforeEach(() => {
  localStorage.clear();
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

describe("Sidebar", () => {
  it("23 FR-1.7-04 the sidebar has the mode switch with Knowledge and My Docs", () => {
    renderShell();
    expect(
      screen.getByRole("navigation", { name: "Sidebar" }),
    ).toBeInTheDocument();
    const kb = screen.getByRole("link", { name: "Knowledge" });
    const docs = screen.getByRole("link", { name: "My Docs" });
    expect(kb).toHaveAttribute("href", "/knowledge");
    expect(kb).toHaveAttribute("title", "Company Knowledge");
    expect(docs).toHaveAttribute("href", "/documents");
    expect(docs).toHaveAttribute("title", "My Documents");
    expect(kb).toHaveAttribute("aria-current", "page");
    expect(docs).not.toHaveAttribute("aria-current");
  });

  it("24 FR-1.7-04 the mode switch changes route", async () => {
    const { user } = renderShell();
    await user.click(screen.getByRole("link", { name: "My Docs" }));
    expect(screen.getByTestId("path")).toHaveTextContent("/documents");
    expect(screen.getByRole("link", { name: "My Docs" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(
      screen.getByRole("heading", { name: "My Documents" }),
    ).toBeInTheDocument();
  });

  it("25 FR-1.7-04 only the current mode's history list shows, empty", async () => {
    const { user } = renderShell();
    const kb = screen.getByRole("region", { name: "Company Knowledge chats" });
    expect(await within(kb).findByText("No chats yet")).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "My Documents chats" }),
    ).toBeNull();
    await user.click(screen.getByRole("link", { name: "My Docs" }));
    const docs = screen.getByRole("region", { name: "My Documents chats" });
    expect(within(docs).getByText("No chats yet")).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "Company Knowledge chats" }),
    ).toBeNull();
  });

  it("26 account row shows the user and opens a menu with the theme control and Log out", async () => {
    const { user } = renderShell();
    const trigger = screen.getByRole("button", { name: /admin@example\.com/ });
    expect(trigger).toHaveTextContent("A");
    await user.click(trigger);
    expect(
      screen.getByRole("menuitemradio", { name: "Light" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("menuitemradio", { name: "Dark" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("menuitemradio", { name: "System" }),
    ).toHaveAttribute("aria-checked", "true");
    expect(
      screen.getByRole("menuitem", { name: "Log out" }),
    ).toBeInTheDocument();
  });

  it("27 FR-1.7-07 / NFR-1.7-02 Log out shows a loading state and runs once", async () => {
    const logout = vi.fn(() => new Promise<void>(() => {}));
    const { user } = renderShell(logout);
    await user.click(
      screen.getByRole("button", { name: /admin@example\.com/ }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Log out" }));
    const item = await screen.findByRole("menuitem", { name: /Logging out/ });
    expect(item).toHaveTextContent("Logging out…");
    expect(
      item.getAttribute("aria-disabled") === "true" ||
        item.hasAttribute("data-disabled"),
    ).toBe(true);
    await user.click(item);
    expect(logout).toHaveBeenCalledTimes(1);
  });

  it("28 choosing Dark in the account menu applies and stores the theme (NFR-1.7-01)", async () => {
    const { user } = renderShell();
    await user.click(
      screen.getByRole("button", { name: /admin@example\.com/ }),
    );
    await user.click(screen.getByRole("menuitemradio", { name: "Dark" }));
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(localStorage.length).toBe(1);
    expect(localStorage.getItem("theme")).toBe("dark");
  });

  it("29 the skip link is the first focusable element and targets main", async () => {
    const { user } = renderShell();
    await user.tab();
    const skip = screen.getByRole("link", { name: "Skip to chat" });
    expect(skip).toHaveFocus();
    expect(skip).toHaveAttribute("href", "#main");
    expect(document.querySelector("main#main")).not.toBeNull();
  });

  it("15 AC-1.7-04 given a user, the Admin Mode button is hidden", async () => {
    const { user } = renderShell(undefined, { ...ME, role: "user" });
    await user.click(
      screen.getByRole("button", { name: /admin@example\.com/ }),
    );
    expect(screen.queryByRole("menuitem", { name: "Admin Mode" })).toBeNull();
    expect(
      screen.getByRole("menuitem", { name: "Log out" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Admin" })).toBeNull();
  });

  it("16 AC-1.7-04 given an admin, the Admin Mode button shows and opens the passkey dialog", async () => {
    const { user, request } = renderShell();
    await user.click(
      screen.getByRole("button", { name: /admin@example\.com/ }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Admin Mode" }));
    expect(
      await screen.findByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(request).not.toHaveBeenCalled();
  });

  it("11 New chat is the first control in Knowledge; Upload document is the first control in My Docs", async () => {
    const { user, chatRequest } = renderShell();
    await screen.findByText("No chats yet");
    screen.getByRole("link", { name: "Skip to chat" }).focus();
    await user.tab();
    expect(screen.getByRole("button", { name: "New chat" })).toHaveFocus();
    const nav = screen.getByRole("navigation", { name: "Sidebar" });
    const first = nav.querySelector("a, button");
    expect(first).toBe(screen.getByRole("button", { name: "New chat" }));
    await user.click(screen.getByRole("link", { name: "My Docs" }));
    expect(screen.queryByRole("button", { name: "New chat" })).toBeNull();
    expect(nav.querySelector("a, button")).toBe(
      screen.getByRole("button", { name: "Upload document" }),
    );
    await screen.findByText("No chats yet");
    expect(
      chatRequest.mock.calls.some(([p]) => String(p).includes("mode=upload")),
    ).toBe(true);
  });
});
