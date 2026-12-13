import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { ApiError } from "@/api/errors";
import type { DocumentOut } from "@/api/types";
import { chatSummary, docFor, renderMyDocs } from "@/test/myDocsShell";

const NETWORK = "Can't reach the server. Check your connection and try again.";
const FAILED = "This document failed to process.";
const SCANNED =
  "This PDF has no readable text. Scanned PDFs aren't supported yet.";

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

interface World {
  doc: DocumentOut;
  chatDoc: string | null;
  post?: (path: string) => unknown;
  del?: () => unknown;
}

function world(w: World) {
  return (path: string, init?: { method?: string }) => {
    const method = init?.method ?? "GET";
    if (path === "/chats?mode=upload") {
      return [{ ...chatSummary("c1", w.doc.status), document_id: w.chatDoc }];
    }
    if (path === "/chats/c1") {
      return {
        ...chatSummary("c1", w.chatDoc === null ? null : w.doc.status),
        document_id: w.chatDoc,
        messages: [
          {
            id: "m1",
            role: "user",
            content: "Earlier question",
            status: "complete",
            citations: [],
            created_at: "2026-01-01T00:00:00Z",
          },
        ],
      };
    }
    if (path === `/documents/${w.doc.id}`) {
      if (method === "DELETE") return w.del?.();
      return w.doc;
    }
    if (path === `/documents/${w.doc.id}/retry` && method === "POST") {
      return w.post?.(path);
    }
    if (path === `/documents/${w.doc.id}/summary` && method === "POST") {
      return { summary: "S", cached: false, prompt_version: "summary-v1" };
    }
    if (path === `/documents/${w.doc.id}/key-points` && method === "POST") {
      return { points: [], cached: false, prompt_version: "keypoints-v1" };
    }
    return [];
  };
}

const panel = () => screen.findByRole("complementary", { name: "Document" });
const box = () => screen.getByRole("textbox", { name: "Message" });
const countOf = (
  request: { mock: { calls: unknown[][] } },
  match: (p: string, method: string) => boolean,
) =>
  request.mock.calls.filter(([p, i]) =>
    match(p as string, (i as { method?: string } | undefined)?.method ?? "GET"),
  ).length;

describe("DocumentPanel", () => {
  it("12 FR-4.4-02 shows the file name and status badge", async () => {
    const name = "Quarterly_Vendor_Contract_Final_Version_2026.pdf";
    renderMyDocs(
      world({
        doc: docFor("d-c1", "processing", { filename: name }),
        chatDoc: "d-c1",
      }),
      "/documents/c1",
    );
    const p = await panel();
    const h = await within(p).findByRole("heading", { level: 2 });
    expect(h).toHaveAttribute("title", name);
    expect(h.textContent).toContain("…");
    expect(h.textContent?.endsWith(".pdf")).toBe(true);
    const status = within(p).getByRole("status");
    expect(status).toHaveTextContent("Processing");
    expect(status.querySelector("[data-status='processing']")).not.toBeNull();
  });

  it("13 error row Scanned PDF: message and Delete only", async () => {
    renderMyDocs(
      world({
        doc: docFor("d-c1", "failed", { error_message: SCANNED }),
        chatDoc: "d-c1",
      }),
      "/documents/c1",
    );
    const p = await panel();
    await within(p).findByText(SCANNED);
    expect(within(p).getByRole("button", { name: "Delete" })).toBeVisible();
    expect(within(p).queryByRole("button", { name: "Retry" })).toBeNull();
    expect(within(p).queryByText(FAILED)).toBeNull();
  });

  it("14 error row Other failure: message, reason, Retry and Delete", async () => {
    const a = renderMyDocs(
      world({
        doc: docFor("d-c1", "failed", {
          error_message:
            "This document failed to process. The AI service was temporarily unavailable. Retry to try again.",
        }),
        chatDoc: "d-c1",
      }),
      "/documents/c1",
    );
    let p = await panel();
    await within(p).findByText(FAILED);
    expect(
      within(p).getByText(
        "The AI service was temporarily unavailable. Retry to try again.",
      ),
    ).toBeVisible();
    expect(within(p).getByRole("button", { name: "Retry" })).toBeVisible();
    expect(within(p).getByRole("button", { name: "Delete" })).toBeVisible();
    a.unmount();

    renderMyDocs(
      world({
        doc: docFor("d-c1", "failed", { error_message: null }),
        chatDoc: "d-c1",
      }),
      "/documents/c1",
    );
    p = await panel();
    await within(p).findByText(FAILED);
    expect(p.querySelectorAll("[data-failed] p")).toHaveLength(1);
    expect(within(p).getByRole("button", { name: "Retry" })).toBeVisible();
    expect(within(p).getByRole("button", { name: "Delete" })).toBeVisible();
  });

  it("15 edge: Retry returns the badge to Pending and polling restarts", async () => {
    const w: World = {
      doc: docFor("d-c1", "failed", { error_message: null }),
      chatDoc: "d-c1",
    };
    w.post = () => {
      w.doc = docFor("d-c1", "pending");
      return w.doc;
    };
    const a = renderMyDocs(world(w), "/documents/c1");
    const p = await panel();
    await a.user.click(await within(p).findByRole("button", { name: "Retry" }));
    await within(p).findByText("Pending");
    expect(
      countOf(
        a.request,
        (path, m) => path === "/documents/d-c1/retry" && m === "POST",
      ),
    ).toBe(1);
    expect(within(p).queryByText(FAILED)).toBeNull();
    expect(box()).toHaveAttribute("placeholder", "Preparing your document…");
    const lists = a.listGets();
    await waitFor(() => expect(a.listGets()).toBeGreaterThan(1));
    expect(lists).toBeGreaterThan(0);
    const before = countOf(
      a.request,
      (path, m) => path === "/documents/d-c1" && m === "GET",
    );
    await vi.advanceTimersByTimeAsync(2100);
    await waitFor(() =>
      expect(
        countOf(
          a.request,
          (path, m) => path === "/documents/d-c1" && m === "GET",
        ),
      ).toBeGreaterThan(before),
    );
  });

  it("16 Retry errors and busy guard", async () => {
    const w: World = {
      doc: docFor("d-c1", "failed", { error_message: null }),
      chatDoc: "d-c1",
    };
    w.post = () => {
      throw new ApiError(
        409,
        "conflict",
        "Only failed documents can be retried.",
      );
    };
    const a = renderMyDocs(world(w), "/documents/c1");
    let p = await panel();
    const gets = () =>
      countOf(
        a.request,
        (path, m) => path === "/documents/d-c1" && m === "GET",
      );
    const retry = await within(p).findByRole("button", { name: "Retry" });
    const g0 = gets();
    await a.user.click(retry);
    expect(
      await within(p).findByText("Only failed documents can be retried."),
    ).toBeVisible();
    expect(within(p).getByRole("alert")).toBeVisible();
    await waitFor(() => expect(gets()).toBeGreaterThan(g0));

    w.post = () => {
      throw new ApiError(0, "network_error", "x");
    };
    await a.user.click(within(p).getByRole("button", { name: "Retry" }));
    expect(await within(p).findByText(NETWORK)).toBeVisible();
    a.unmount();

    const hang: World = {
      doc: docFor("d-c1", "failed", { error_message: null }),
      chatDoc: "d-c1",
    };
    hang.post = () => new Promise(() => undefined);
    const b = renderMyDocs(world(hang), "/documents/c1");
    p = await panel();
    const btn = await within(p).findByRole("button", { name: "Retry" });
    await b.user.click(btn);
    await waitFor(() => expect(btn).toBeDisabled());
    expect(btn).toHaveAttribute("aria-busy", "true");
    await b.user.click(btn);
    expect(
      countOf(b.request, (path, m) => path.endsWith("/retry") && m === "POST"),
    ).toBe(1);
  });

  it("17 Delete from the failed state", async () => {
    const w: World = {
      doc: docFor("d-c1", "failed", { error_message: null }),
      chatDoc: "d-c1",
    };
    w.del = () => {
      w.chatDoc = null;
      return undefined;
    };
    const a = renderMyDocs(world(w), "/documents/c1");
    const p = await panel();
    const del = await within(p).findByRole("button", { name: "Delete" });
    await a.user.click(del);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Delete Policy.pdf?")).toBeVisible();
    expect(within(dialog).getByText("This can't be undone.")).toBeVisible();
    await a.user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(
      countOf(
        a.request,
        (path, m) => m === "DELETE" && path.startsWith("/documents/"),
      ),
    ).toBe(0);
    await waitFor(() => expect(del).toHaveFocus());

    const chatGets = () =>
      countOf(a.request, (path, m) => path === "/chats/c1" && m === "GET");
    const c0 = chatGets();
    const l0 = a.listGets();
    await a.user.click(del);
    const dialog2 = await screen.findByRole("dialog");
    await a.user.click(within(dialog2).getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(
        screen.queryByRole("complementary", { name: "Document" }),
      ).toBeNull(),
    );
    expect(
      countOf(
        a.request,
        (path, m) => m === "DELETE" && path === "/documents/d-c1",
      ),
    ).toBe(1);
    expect(chatGets()).toBeGreaterThan(c0);
    expect(a.listGets()).toBeGreaterThan(l0);
    expect(box()).toBeDisabled();
    expect(screen.getByText("Earlier question")).toBeVisible();
  });

  it("18 Delete errors", async () => {
    const w: World = {
      doc: docFor("d-c1", "failed", { error_message: null }),
      chatDoc: "d-c1",
    };
    w.del = () => {
      throw new ApiError(500, "internal_error", "Something went wrong.");
    };
    const a = renderMyDocs(world(w), "/documents/c1");
    const p = await panel();
    await a.user.click(
      await within(p).findByRole("button", { name: "Delete" }),
    );
    let dialog = await screen.findByRole("dialog");
    await a.user.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(
      await within(dialog).findByText("Something went wrong."),
    ).toBeVisible();
    expect(screen.getByRole("dialog")).toBeVisible();
    await a.user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    w.del = () => {
      throw new ApiError(404, "not_found", "Gone.");
    };
    const c0 = countOf(
      a.request,
      (path, m) => path === "/chats/c1" && m === "GET",
    );
    await a.user.click(within(p).getByRole("button", { name: "Delete" }));
    dialog = await screen.findByRole("dialog");
    await a.user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() =>
      expect(
        countOf(a.request, (path, m) => path === "/chats/c1" && m === "GET"),
      ).toBeGreaterThan(c0),
    );
  });

  it("19 buttons gated until ready; clicking sends the generate calls", async () => {
    const buttons = (p: HTMLElement) => [
      within(p).getByRole("button", { name: "Generate Summary" }),
      within(p).getByRole("button", { name: "Generate Key Points" }),
    ];
    const a = renderMyDocs(
      world({ doc: docFor("d-c1", "pending"), chatDoc: "d-c1" }),
      "/documents/c1",
    );
    let p = await panel();
    await within(p).findByText("Pending");
    for (const b of buttons(p)) {
      expect(b).toBeDisabled();
      const id = b.getAttribute("aria-describedby");
      expect(id).not.toBeNull();
      expect(document.getElementById(id as string)).toHaveTextContent(
        "Preparing your document…",
      );
    }
    a.unmount();

    const f = renderMyDocs(
      world({
        doc: docFor("d-c1", "failed", { error_message: null }),
        chatDoc: "d-c1",
      }),
      "/documents/c1",
    );
    p = await panel();
    await within(p).findByText(FAILED);
    for (const b of buttons(p)) expect(b).toBeDisabled();
    expect(within(p).queryByText("Preparing your document…")).toBeNull();
    f.unmount();

    const r = renderMyDocs(
      world({ doc: docFor("d-c1", "ready"), chatDoc: "d-c1" }),
      "/documents/c1",
    );
    p = await panel();
    await within(p).findByText("Ready");
    for (const b of buttons(p)) expect(b).toBeEnabled();
    expect(within(p).queryByText("Preparing your document…")).toBeNull();
    const before = r.request.mock.calls.length;
    for (const b of buttons(p)) await r.user.click(b);
    const sent = r.request.mock.calls.slice(before).filter(([path, i]) => {
      return (
        /summary|key-points/.test(path as string) &&
        (i as { method?: string } | undefined)?.method === "POST"
      );
    });
    expect(sent.map(([path]) => path).sort()).toEqual([
      "/documents/d-c1/key-points",
      "/documents/d-c1/summary",
    ]);
  });
});
