import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { ApiError } from "@/api/errors";
import type { DocumentOut } from "@/api/types";
import { chatSummary, docFor, renderMyDocs } from "@/test/myDocsShell";

const NETWORK = "Can't reach the server. Check your connection and try again.";
const DELETED = "Document deleted";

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
  del?: () => unknown;
}

function world(w: World) {
  return (path: string, init?: { method?: string }) => {
    const method = init?.method ?? "GET";
    if (path === "/chats?mode=upload") {
      return [
        {
          ...chatSummary("c1", w.chatDoc === null ? null : w.doc.status),
          document_id: w.chatDoc,
        },
      ];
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
          {
            id: "m2",
            role: "assistant",
            content: "Earlier answer",
            status: "complete",
            citations: [],
            created_at: "2026-01-01T00:00:01Z",
          },
        ],
      };
    }
    if (path === `/documents/${w.doc.id}`) {
      if (method === "DELETE") return w.del?.();
      return w.doc;
    }
    return [];
  };
}

const panel = () => screen.findByRole("complementary", { name: "Document" });
const box = () => screen.getByRole("textbox", { name: "Message" });
const main = () => within(screen.getByRole("main"));
const count = (
  request: { mock: { calls: unknown[][] } },
  match: (p: string, method: string) => boolean,
) =>
  request.mock.calls.filter(([p, i]) =>
    match(p as string, (i as { method?: string } | undefined)?.method ?? "GET"),
  ).length;
const deletes = (request: { mock: { calls: unknown[][] } }) =>
  count(request, (p, m) => m === "DELETE" && p.startsWith("/documents/"));

function readyWorld(): World {
  const w: World = { doc: docFor("d-c1", "ready"), chatDoc: "d-c1" };
  w.del = () => {
    w.chatDoc = null;
    return undefined;
  };
  return w;
}

async function openDeleteDialog(a: ReturnType<typeof renderMyDocs>) {
  const p = await panel();
  await a.user.click(
    await within(p).findByRole("button", { name: "Document actions" }),
  );
  await a.user.click(
    await screen.findByRole("menuitem", { name: "Delete document" }),
  );
  return screen.findByRole("dialog");
}

describe("Delete document", () => {
  it("4 AC-4.4-04 delete from the panel menu: input disabled, history still shows", async () => {
    const a = renderMyDocs(world(readyWorld()), "/documents/c1");
    await waitFor(() => expect(box()).toBeEnabled());
    const dialog = await openDeleteDialog(a);
    expect(within(dialog).getByText("Delete Policy.pdf?")).toBeVisible();
    expect(within(dialog).getByText("This can't be undone.")).toBeVisible();
    await a.user.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(
        screen.queryByRole("complementary", { name: "Document" }),
      ).toBeNull(),
    );
    expect(deletes(a.request)).toBe(1);
    expect(
      count(a.request, (p, m) => m === "DELETE" && p === "/documents/d-c1"),
    ).toBe(1);
    await waitFor(() => expect(box()).toBeDisabled());
    expect(box()).toHaveAttribute("placeholder", DELETED);
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
    expect(main().getByText(DELETED)).toBeVisible();
    expect(
      screen.getByRole("main").querySelector("[data-read-only-notice]"),
    ).not.toBeNull();
    expect(screen.getByText("Earlier question")).toBeVisible();
    expect(screen.getByText("Earlier answer")).toBeVisible();
    const nav = screen.getByRole("navigation", { name: "Sidebar" });
    await waitFor(() =>
      expect(nav.querySelector("[data-status='deleted']")).not.toBeNull(),
    );
  });

  it("5 FR-4.4-04 Cancel sends nothing and returns focus to the menu button", async () => {
    const a = renderMyDocs(world(readyWorld()), "/documents/c1");
    const p = await panel();
    const trigger = await within(p).findByRole("button", {
      name: "Document actions",
    });
    let dialog = await openDeleteDialog(a);
    await a.user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(deletes(a.request)).toBe(0);
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(
      screen.getByRole("complementary", { name: "Document" }),
    ).toBeVisible();
    expect(box()).toBeEnabled();

    dialog = await openDeleteDialog(a);
    expect(dialog).toBeVisible();
    await a.user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(deletes(a.request)).toBe(0);
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(box()).toBeEnabled();
  });

  it("6 NFR-4.4-02 after delete: no document polling, no 404 flash, focus to main", async () => {
    const w = readyWorld();
    let n = -1;
    const base = w.del;
    const a = renderMyDocs(world(w), "/documents/c1");
    w.del = () => {
      n = count(a.request, (p, m) => p === "/documents/d-c1" && m === "GET");
      return base?.();
    };
    const dialog = await openDeleteDialog(a);
    await a.user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(
        screen.queryByRole("complementary", { name: "Document" }),
      ).toBeNull(),
    );
    expect(n).toBeGreaterThan(0);
    await vi.advanceTimersByTimeAsync(6000);
    expect(
      count(a.request, (p, m) => p === "/documents/d-c1" && m === "GET"),
    ).toBe(n);
    expect(
      screen.queryByText("This item doesn't exist or you don't have access."),
    ).toBeNull();
    await waitFor(() => expect(document.activeElement?.id).toBe("main"));
  });

  it("7 menu availability by status (App Flows §7, UI spec §9)", async () => {
    for (const status of ["pending", "processing"] as const) {
      const a = renderMyDocs(
        world({ doc: docFor("d-c1", status), chatDoc: "d-c1" }),
        "/documents/c1",
      );
      const p = await panel();
      await within(p).findByText(
        status === "pending" ? "Pending" : "Processing",
      );
      expect(
        within(p).queryByRole("button", { name: "Document actions" }),
      ).toBeNull();
      a.unmount();
    }

    const r = renderMyDocs(world(readyWorld()), "/documents/c1");
    const p = await panel();
    const trigger = await within(p).findByRole("button", {
      name: "Document actions",
    });
    expect(trigger).toHaveAttribute("title", "Document actions");
    await r.user.click(trigger);
    const items = await screen.findAllByRole("menuitem");
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent("Delete document");
    await r.user.keyboard("{Escape}");
    r.unmount();

    const w: World = {
      doc: docFor("d-c1", "failed", { error_message: null }),
      chatDoc: "d-c1",
    };
    w.del = () => {
      w.chatDoc = null;
      return undefined;
    };
    const f = renderMyDocs(world(w), "/documents/c1");
    const fp = await panel();
    await within(fp).findByRole("button", { name: "Document actions" });
    const failedDelete = within(fp).getByRole("button", { name: "Delete" });
    await f.user.click(failedDelete);
    let dialog = await screen.findByRole("dialog");
    await f.user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(failedDelete).toHaveFocus());
    await f.user.click(failedDelete);
    dialog = await screen.findByRole("dialog");
    await f.user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(
        screen.queryByRole("complementary", { name: "Document" }),
      ).toBeNull(),
    );
    await waitFor(() => expect(box()).toBeDisabled());
    expect(box()).toHaveAttribute("placeholder", DELETED);
    expect(deletes(f.request)).toBe(1);
  });

  it("8 delete errors through the menu", async () => {
    const w = readyWorld();
    w.del = () => {
      throw new ApiError(500, "internal_error", "Something went wrong.");
    };
    const a = renderMyDocs(world(w), "/documents/c1");
    const dialog = await openDeleteDialog(a);
    await a.user.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(
      await within(dialog).findByText("Something went wrong."),
    ).toBeVisible();
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(
      screen.getByRole("complementary", { name: "Document", hidden: true }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("textbox", { name: "Message", hidden: true }),
    ).toBeEnabled();

    w.del = () => {
      throw new ApiError(0, "network_error", "x");
    };
    await a.user.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(await within(dialog).findByText(NETWORK)).toBeVisible();

    w.del = () => {
      w.chatDoc = null;
      throw new ApiError(404, "not_found", "Gone.");
    };
    const c0 = count(a.request, (p, m) => p === "/chats/c1" && m === "GET");
    await a.user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(box()).toBeDisabled());
    expect(box()).toHaveAttribute("placeholder", DELETED);
    await waitFor(() =>
      expect(
        count(a.request, (p, m) => p === "/chats/c1" && m === "GET"),
      ).toBeGreaterThan(c0),
    );
  });

  it("9 AC-4.4-04 reopening a chat whose document was deleted is read-only with its history", async () => {
    const a = renderMyDocs(
      world({ doc: docFor("d-c1", "ready"), chatDoc: null }),
      "/documents/c1",
    );
    expect(await screen.findByText("Earlier question")).toBeVisible();
    await waitFor(() => expect(box()).toBeDisabled());
    expect(box()).toHaveAttribute("placeholder", DELETED);
    expect(main().getByText(DELETED)).toBeVisible();
    expect(
      screen.getByRole("main").querySelector("[data-read-only-notice]"),
    ).not.toBeNull();
    expect(screen.getByText("Earlier answer")).toBeVisible();
    expect(
      screen.queryByRole("complementary", { name: "Document" }),
    ).toBeNull();
    expect(count(a.request, (p) => p.startsWith("/documents/"))).toBe(0);
  });
});
