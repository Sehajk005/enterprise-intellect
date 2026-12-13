import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { ApiError } from "@/api/errors";
import { EXAMPLES_LABEL } from "@/lib/emptyChat";
import { chatSummary, docFor, renderMyDocs } from "@/test/myDocsShell";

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

describe("DocumentsPage", () => {
  it("27 AC-4.4-01/AC-4.4-02 the document chat opens with the right composer state", async () => {
    const handler = (status: "ready" | "pending") => (p: string) => {
      if (p === "/chats/c1")
        return { ...chatSummary("c1", status), messages: [] };
      if (p === "/documents/d-c1") return docFor("d-c1", status);
      return [chatSummary("c1", status)];
    };
    const a = renderMyDocs(handler("ready"), "/documents/c1");
    expect(
      await screen.findByRole("heading", { name: "New chat" }),
    ).toBeInTheDocument();
    const header = screen.getByRole("main");
    expect(header).toHaveTextContent("My Documents");
    expect(header).not.toHaveTextContent("Company Knowledge");
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Message" })).toBeEnabled(),
    );
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveAttribute(
      "placeholder",
      "Ask about this document…",
    );
    expect(screen.queryByText(/Ask about company policies/)).toBeNull();
    expect(screen.queryByRole("list", { name: EXAMPLES_LABEL })).toBeNull();
    a.unmount();

    renderMyDocs(handler("pending"), "/documents/c1");
    await screen.findByRole("heading", { name: "New chat" });
    const box = screen.getByRole("textbox", { name: "Message" });
    expect(box).toBeDisabled();
    expect(box).toHaveAttribute("placeholder", "Preparing your document…");
  });

  it("28 not found at /documents/:chatId", async () => {
    const a = renderMyDocs((p) => {
      if (p === "/chats/x") throw new ApiError(404, "not_found", "Not found.");
      return [];
    }, "/documents/x");
    expect(
      await screen.findByText(
        "This chat doesn't exist or you don't have access.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to chats" })).toHaveAttribute(
      "href",
      "/documents",
    );
    expect(
      screen.queryByRole("complementary", { name: "Document" }),
    ).toBeNull();
    expect(
      a.request.mock.calls.some(([p]) => /^\/documents\//.test(p as string)),
    ).toBe(false);
  });
});
