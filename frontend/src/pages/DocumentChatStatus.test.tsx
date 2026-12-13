import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import { ApiError } from "@/api/errors";
import type { DocumentOut } from "@/api/types";
import { chatSummary, docFor, renderMyDocs } from "@/test/myDocsShell";

beforeEach(() => {
  localStorage.clear();
  vi.useFakeTimers({ shouldAdvanceTime: true });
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

type Step = DocumentOut | Error | "never";

/** Handler serving chats c1 (and optionally more) and a document status sequence per document id. */
function server(
  sequences: Record<string, Step[]>,
  chatStatus: Record<string, string> = { c1: "pending" },
) {
  const counts: Record<string, number> = {};
  const handler = (path: string, init?: { method?: string }) => {
    if (path === "/chats?mode=upload") {
      return Object.entries(chatStatus).map(([id, s]) => chatSummary(id, s));
    }
    const chat = /^\/chats\/([^?/]+)$/.exec(path);
    if (chat) {
      return {
        ...chatSummary(chat[1], chatStatus[chat[1]] ?? "pending"),
        messages: [],
      };
    }
    const doc = /^\/documents\/([^?/]+)$/.exec(path);
    if (doc && (init?.method ?? "GET") === "GET") {
      const id = doc[1];
      const seq = sequences[id] ?? [docFor(id, "pending")];
      const n = (counts[id] = (counts[id] ?? 0) + 1);
      const step = seq[Math.min(n, seq.length) - 1];
      if (step === "never") return new Promise(() => undefined);
      if (step instanceof Error) throw step;
      return step;
    }
    return [];
  };
  return { handler, counts };
}

const advance = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
const panel = () => screen.getByRole("complementary", { name: "Document" });
const box = () => screen.getByRole("textbox", { name: "Message" });
const gets = (request: { mock: { calls: unknown[][] } }, id: string): number =>
  request.mock.calls.filter(
    ([p, i]) =>
      p === `/documents/${id}` &&
      ((i as { method?: string } | undefined)?.method ?? "GET") === "GET",
  ).length;

describe("document chat status", () => {
  it("6 AC-4.4-02 pending -> processing -> ready enables the input", async () => {
    const s = server({
      "d-c1": [
        docFor("d-c1", "pending"),
        docFor("d-c1", "processing"),
        docFor("d-c1", "ready"),
      ],
    });
    renderMyDocs(s.handler, "/documents/c1");
    await screen.findByRole("complementary", { name: "Document" });
    await within(panel()).findByText("Pending");
    expect(box()).toBeDisabled();
    expect(box()).toHaveAttribute("placeholder", "Preparing your document…");
    const summary = () =>
      within(panel()).getByRole("button", { name: "Generate Summary" });
    const points = () =>
      within(panel()).getByRole("button", { name: "Generate Key Points" });
    expect(summary()).toBeDisabled();
    expect(points()).toBeDisabled();

    await advance(2000);
    await within(panel()).findByText("Processing");
    expect(box()).toBeDisabled();

    await advance(2000);
    await within(panel()).findByText("Ready");
    await waitFor(() => expect(box()).toBeEnabled());
    expect(box()).toHaveAttribute("placeholder", "Ask about this document…");
    expect(summary()).toBeEnabled();
    expect(points()).toBeEnabled();
  });

  it("7 NFR-4.4-02 polling stops once settled", async () => {
    const ready = server({
      "d-c1": [docFor("d-c1", "pending"), docFor("d-c1", "ready")],
    });
    const a = renderMyDocs(ready.handler, "/documents/c1");
    await within(await screen.findByRole("complementary")).findByText(
      "Pending",
    );
    await advance(2000);
    await within(panel()).findByText("Ready");
    const n = gets(a.request, "d-c1");
    await advance(6000);
    expect(gets(a.request, "d-c1")).toBe(n);
    a.unmount();

    const failed = server({ "d-c1": [docFor("d-c1", "failed")] });
    const b = renderMyDocs(failed.handler, "/documents/c1");
    await within(await screen.findByRole("complementary")).findByText("Failed");
    expect(gets(b.request, "d-c1")).toBe(1);
    await advance(6000);
    expect(gets(b.request, "d-c1")).toBe(1);
    b.unmount();

    const broken = server({
      "d-c1": [
        docFor("d-c1", "pending"),
        new ApiError(500, "internal_error", "Something went wrong."),
      ],
    });
    const c = renderMyDocs(broken.handler, "/documents/c1");
    await within(await screen.findByRole("complementary")).findByText(
      "Pending",
    );
    await advance(2000);
    await waitFor(() => expect(gets(c.request, "d-c1")).toBe(2));
    const m = gets(c.request, "d-c1");
    await advance(6000);
    expect(gets(c.request, "d-c1")).toBe(m);
  });

  it("8 AC-4.4-02 failed shows the reason", async () => {
    const s = server(
      {
        "d-c1": [
          docFor("d-c1", "failed", {
            error_message:
              "This document failed to process. The file couldn't be read.",
          }),
        ],
      },
      { c1: "failed" },
    );
    renderMyDocs(s.handler, "/documents/c1");
    const p = await screen.findByRole("complementary", { name: "Document" });
    await within(p).findByText("This document failed to process.");
    expect(within(p).getByText("The file couldn't be read.")).toBeVisible();
    expect(within(p).getByRole("button", { name: "Retry" })).toBeVisible();
    expect(within(p).getByRole("button", { name: "Delete" })).toBeVisible();
    expect(within(p).getByRole("status")).toHaveTextContent("Failed");
    expect(box()).toBeDisabled();
  });

  it("9 edge: navigating away mid-processing stops polling; reopening resumes", async () => {
    const s = server(
      { "d-c1": [docFor("d-c1", "processing")] },
      { c1: "processing" },
    );
    const a = renderMyDocs(s.handler, "/documents/c1");
    await within(await screen.findByRole("complementary")).findByText(
      "Processing",
    );
    await advance(2000);
    const mode = within(screen.getByRole("group", { name: "Mode" }));
    await a.user.click(mode.getByRole("link", { name: "Knowledge" }));
    const n = gets(a.request, "d-c1");
    await advance(6000);
    expect(gets(a.request, "d-c1")).toBe(n);

    await a.user.click(mode.getByRole("link", { name: "My Docs" }));
    const region = await screen.findByRole("region", {
      name: "My Documents chats",
    });
    await a.user.click(
      await within(region).findByRole("link", { name: /New chat/ }),
    );
    await waitFor(() => expect(gets(a.request, "d-c1")).toBe(n + 1));
    await advance(2000);
    await waitFor(() => expect(gets(a.request, "d-c1")).toBe(n + 2));
  });

  it("10 edge: two documents processing, each chat polls its own", async () => {
    const s = server(
      {
        "d-c1": [docFor("d-c1", "processing")],
        "d-c2": [docFor("d-c2", "processing")],
      },
      { c1: "processing", c2: "processing" },
    );
    const a = renderMyDocs(s.handler, "/documents/c1");
    await within(await screen.findByRole("complementary")).findByText(
      "Processing",
    );
    const c2start = gets(a.request, "d-c2");
    await advance(2000);
    expect(gets(a.request, "d-c2")).toBe(c2start);

    const region = screen.getByRole("region", { name: "My Documents chats" });
    const links = await within(region).findAllByRole("link");
    await a.user.click(links[1]);
    await waitFor(() => expect(gets(a.request, "d-c2")).toBeGreaterThan(0));
    const c1 = gets(a.request, "d-c1");
    const c2 = gets(a.request, "d-c2");
    await advance(4000);
    expect(gets(a.request, "d-c2")).toBeGreaterThan(c2);
    expect(gets(a.request, "d-c1")).toBe(c1);
  });

  it("11 the gate falls back to the chat status", async () => {
    const s = server(
      {
        "d-c1": [new ApiError(0, "network_error", "x")],
      },
      { c1: "ready" },
    );
    const a = renderMyDocs(s.handler, "/documents/c1");
    await screen.findByText(
      "Can't reach the server. Check your connection and try again.",
    );
    await waitFor(() => expect(box()).toBeEnabled());
    const before = gets(a.request, "d-c1");
    await a.user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(gets(a.request, "d-c1")).toBe(before + 1));
    a.unmount();

    const pending = server({ "d-c1": ["never"] }, { c1: "pending" });
    renderMyDocs(pending.handler, "/documents/c1");
    await waitFor(() =>
      expect(box()).toHaveAttribute("placeholder", "Preparing your document…"),
    );
    expect(box()).toBeDisabled();
  });
});
