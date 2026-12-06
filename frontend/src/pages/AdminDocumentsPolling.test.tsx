import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/errors";
import type { ApiClient, ApiRequestInit } from "@/api/client";
import type { DocumentListOut, DocumentOut } from "@/api/types";
import { renderWithProviders } from "@/test/render";
import { AdminDocumentsPage } from "./AdminDocumentsPage";

function doc(over: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id: crypto.randomUUID(),
    filename: "busy.txt",
    scope: "kb",
    status: "processing",
    error_message: null,
    category: "HR",
    effective_date: null,
    version: 1,
    page_count: 1,
    uploaded_by_email: "admin@example.com",
    chat_id: null,
    created_at: "2026-12-01T12:00:00Z",
    ...over,
  };
}

const list = (items: DocumentOut[]): DocumentListOut => ({
  items,
  total: items.length,
  page: 1,
  page_size: 20,
});

/** gets[n] answers the n-th GET (the last one repeats). A function result is thrown when it is an Error. */
function setup(
  gets: (DocumentListOut | Error)[],
  post: (init: ApiRequestInit) => unknown = () => doc({ status: "pending" }),
) {
  let g = 0;
  const request = vi.fn(async (_path: string, init: ApiRequestInit = {}) => {
    if (init.method === "POST") return post(init);
    const r = gets[Math.min(g, gets.length - 1)];
    g += 1;
    if (r instanceof Error) throw r;
    return r;
  });
  const client = { request } as unknown as ApiClient;
  const getPaths = () =>
    request.mock.calls
      .filter((c) => c[1]?.method !== "POST")
      .map((c) => c[0] as string);
  return { client, request, getPaths };
}

const tick = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

afterEach(() => {
  vi.useRealTimers();
});

describe("AdminDocumentsPage polling", () => {
  it("PL1 FR-2.5-06 polls every 2 s while a row is processing", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup([list([doc()])]);
    renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("busy.txt");
    expect(s.getPaths()).toHaveLength(1);
    await tick(2000);
    expect(s.getPaths()).toHaveLength(2);
    await tick(2000);
    expect(s.getPaths()).toHaveLength(3);
    expect(new Set(s.getPaths()).size).toBe(1);
    expect(s.getPaths()[0]).toBe("/admin/documents?page=1&page_size=20");
  });

  it("PL2 AC-2.5-04 polling stops when all rows settle", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup([
      list([doc()]),
      list([doc()]),
      list([doc({ status: "ready" })]),
    ]);
    renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("busy.txt");
    await tick(2000);
    await tick(2000);
    await tick(10_000);
    expect(s.getPaths()).toHaveLength(3);
    const table = screen.getByRole("table", { name: "Documents" });
    expect(within(table).getByText("Ready")).toBeInTheDocument();
  });

  it("PL3 AC-2.5-04 / NFR-2.5-02 no polling when nothing is in progress", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup([
      list([
        doc({ status: "ready" }),
        doc({ status: "failed", filename: "f.txt" }),
      ]),
    ]);
    const a = renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("f.txt");
    await tick(10_000);
    expect(s.getPaths()).toHaveLength(1);
    a.unmount();

    const e = setup([list([])]);
    renderWithProviders(<AdminDocumentsPage client={e.client} />);
    await screen.findByText("No documents yet");
    await tick(10_000);
    expect(e.getPaths()).toHaveLength(1);
  });

  it("PL4 Behaviour 2 an upload adds a pending row and polling starts", async () => {
    const existing = doc({ status: "ready", filename: "old.txt" });
    const created = doc({ status: "pending", filename: "new.txt" });
    const s = setup(
      [list([existing]), list([created, existing])],
      () => created,
    );
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({
      applyAccept: false,
      advanceTimers: (ms) => vi.advanceTimersByTime(ms),
    });
    renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("old.txt");
    await user.click(screen.getByRole("button", { name: "Upload" }));
    const d = screen.getByRole("dialog", { name: "Upload document" });
    await user.upload(
      within(d).getByLabelText("File"),
      new File(["x"], "new.txt", { type: "text/plain" }),
    );
    await user.click(within(d).getByRole("combobox", { name: "Category" }));
    await user.click(await screen.findByRole("option", { name: "HR" }));
    await user.click(
      within(d).getByRole("button", { name: "Upload document" }),
    );
    await waitFor(() => expect(s.getPaths()).toHaveLength(2));
    await tick(2000);
    expect(s.getPaths()).toHaveLength(3);
  });

  it("PL5a Q6 polling pauses after a failed poll and resumes after Try again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const msg = "The assistant is temporarily unavailable, please try again.";
    const s = setup([
      list([doc()]),
      new ApiError(503, "upstream_unavailable", msg),
      list([doc({ status: "ready" })]),
    ]);
    renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("busy.txt");
    await tick(2000);
    expect(await screen.findByRole("alert")).toHaveTextContent(msg);
    expect(screen.getByText("busy.txt")).toBeInTheDocument();
    await tick(10_000);
    expect(s.getPaths()).toHaveLength(2);
    const user = userEvent.setup({
      advanceTimers: (ms) => vi.advanceTimersByTime(ms),
    });
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(s.getPaths()).toHaveLength(3));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    await tick(10_000);
    expect(s.getPaths()).toHaveLength(3);
  });

  it("PL5b Q6 a 403 pauses polling; an admin invalidation resumes it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup([
      list([doc()]),
      new ApiError(
        403,
        "admin_session_required",
        "Unlock Admin Mode to continue.",
      ),
      list([doc()]),
    ]);
    const a = renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("busy.txt");
    await tick(2000);
    await tick(10_000);
    expect(s.getPaths()).toHaveLength(2);
    expect(screen.queryByRole("alert")).toBeNull();
    await act(async () => {
      await a.queryClient.invalidateQueries({ queryKey: ["admin"] });
    });
    expect(s.getPaths()).toHaveLength(3);
    await tick(2000);
    expect(s.getPaths()).toHaveLength(4);
  });

  it("PL6 FR-2.5-06 polls with the current filters", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup([list([doc()])]);
    renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("busy.txt");
    const user = userEvent.setup({
      advanceTimers: (ms) => vi.advanceTimersByTime(ms),
    });
    await user.click(screen.getByRole("combobox", { name: "Category" }));
    await user.click(await screen.findByRole("option", { name: "HR" }));
    await waitFor(() => expect(s.getPaths()).toHaveLength(2));
    expect(s.getPaths()[1]).toBe(
      "/admin/documents?category=HR&page=1&page_size=20",
    );
    await tick(2000);
    expect(s.getPaths()).toHaveLength(3);
    expect(s.getPaths()[2]).toBe(
      "/admin/documents?category=HR&page=1&page_size=20",
    );
  });
});
