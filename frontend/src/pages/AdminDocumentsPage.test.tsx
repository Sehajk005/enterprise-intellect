import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/errors";
import type { ApiClient } from "@/api/client";
import type { DocumentListOut, DocumentOut } from "@/api/types";
import { renderWithProviders } from "@/test/render";
import { AdminDocumentsPage } from "./AdminDocumentsPage";

const FAILED_REASON =
  "This PDF has no readable text. Scanned PDFs aren't supported yet.";

function doc(over: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id: crypto.randomUUID(),
    filename: "HR_Leave_Policy.pdf",
    scope: "kb",
    status: "ready",
    error_message: null,
    category: "HR",
    effective_date: null,
    version: 2,
    page_count: 3,
    uploaded_by_email: "admin@example.com",
    chat_id: null,
    created_at: "2026-12-01T12:00:00Z",
    ...over,
  };
}

function list(items: DocumentOut[], total = items.length): DocumentListOut {
  return { items, total, page: 1, page_size: 20 };
}

type Handler = (path: string) => unknown;

function fakeClient(handler: Handler) {
  const request = vi.fn(async (path: string) => handler(path));
  return { client: { request } as unknown as ApiClient, request };
}

const paths = (request: { mock: { calls: unknown[][] } }) =>
  request.mock.calls.map((c) => c[0] as string);

const TWO = [
  doc(),
  doc({ filename: "IT_Security.docx", category: "IT", version: 1 }),
];

afterEach(() => {
  vi.useRealTimers();
});

describe("AdminDocumentsPage", () => {
  it("F1 FR-2.5-02 renders the six columns and one row per document", async () => {
    const f = fakeClient(() => list(TWO));
    renderWithProviders(<AdminDocumentsPage client={f.client} />);
    await screen.findByText("IT_Security.docx");
    const table = screen.getByRole("table", { name: "Documents" });
    expect(
      screen.getByRole("heading", { name: "Company documents" }),
    ).toBeInTheDocument();
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((h) => h.textContent);
    expect(headers).toEqual([
      "File",
      "Category",
      "Uploaded by",
      "Date",
      "Status",
      "Version",
      "Actions",
    ]);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    const cells = within(rows[0]).getAllByRole("cell");
    expect(cells.map((c) => c.textContent)).toEqual([
      "HR_Leave_Policy.pdf",
      "HR",
      "admin@example.com",
      "1 Dec 2026",
      "Ready",
      "v2",
      "",
    ]);
    expect(paths(f.request)[0]).toBe("/admin/documents?page=1&page_size=20");
  });

  it("F2 AC-2.5-01 status badges show the word for each status; a failed row shows its reason", async () => {
    const f = fakeClient(() =>
      list([
        doc({ filename: "a.txt", status: "pending" }),
        doc({ filename: "b.txt", status: "processing" }),
        doc({ filename: "c.txt", status: "ready" }),
        doc({
          filename: "d.txt",
          status: "failed",
          error_message: FAILED_REASON,
        }),
      ]),
    );
    renderWithProviders(<AdminDocumentsPage client={f.client} />);
    await screen.findByText("d.txt");
    const table = screen.getByRole("table", { name: "Documents" });
    const badges = Array.from(table.querySelectorAll("[data-status]"));
    expect(
      badges.map((b) => [b.getAttribute("data-status"), b.textContent]),
    ).toEqual([
      ["pending", "Pending"],
      ["processing", "Processing"],
      ["ready", "Ready"],
      ["failed", "Failed"],
    ]);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(within(rows[3]).getByText(FAILED_REASON)).toBeInTheDocument();
    for (const r of rows.slice(0, 3)) {
      expect(within(r).queryByText(FAILED_REASON)).toBeNull();
    }
    expect(screen.getAllByText(FAILED_REASON)).toHaveLength(1);
  });

  it('F3 AC-2.5-01 empty list without filters shows "No documents yet"', async () => {
    const f = fakeClient(() => list([]));
    renderWithProviders(<AdminDocumentsPage client={f.client} />);
    expect(await screen.findByText("No documents yet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Clear filters" })).toBeNull();
    expect(screen.queryByText("Page 1 of 1")).toBeNull();
    expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
    const table = screen.getByRole("table", { name: "Documents" });
    expect(within(table).queryAllByRole("row")).toHaveLength(2); // header + message row
    expect(screen.queryByText("HR_Leave_Policy.pdf")).toBeNull();
  });

  it("F4 AC-2.5-01 / Edge: a filter with no results shows 'No documents match' and Clear filters resets", async () => {
    const user = userEvent.setup();
    const f = fakeClient((p) =>
      p.includes("status=failed") ? list([]) : list(TWO),
    );
    renderWithProviders(<AdminDocumentsPage client={f.client} />);
    await screen.findByText("IT_Security.docx");
    await user.click(screen.getByRole("combobox", { name: "Status" }));
    await user.click(await screen.findByRole("option", { name: "Failed" }));
    expect(await screen.findByText("No documents match")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(await screen.findByText("IT_Security.docx")).toBeInTheDocument();
    expect(paths(f.request).at(-1)).toBe(
      "/admin/documents?page=1&page_size=20",
    );
    expect(screen.getByRole("combobox", { name: "Status" })).toHaveTextContent(
      "All statuses",
    );
    expect(
      screen.getByRole("textbox", { name: "Search documents" }),
    ).toHaveValue("");
    expect(screen.queryByText("No documents match")).toBeNull();
  });

  it("F5 FR-2.5-01 filters send the right params and reset the page", async () => {
    const user = userEvent.setup();
    const f = fakeClient(() => list(TWO, 45));
    renderWithProviders(<AdminDocumentsPage client={f.client} />);
    await screen.findByText("IT_Security.docx");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(f.request).toHaveBeenCalledTimes(2));
    await user.click(screen.getByRole("combobox", { name: "Category" }));
    const options = (await screen.findAllByRole("option")).map(
      (o) => o.textContent,
    );
    expect(options).toEqual([
      "All categories",
      "HR",
      "IT",
      "Finance",
      "Legal",
      "General",
    ]);
    await user.click(screen.getByRole("option", { name: "HR" }));
    await waitFor(() => expect(f.request).toHaveBeenCalledTimes(3));
    await user.type(
      screen.getByRole("textbox", { name: "Search documents" }),
      "leave",
    );
    await waitFor(() => expect(f.request).toHaveBeenCalledTimes(4));
    expect(paths(f.request)).toEqual([
      "/admin/documents?page=1&page_size=20",
      "/admin/documents?page=2&page_size=20",
      "/admin/documents?category=HR&page=1&page_size=20",
      "/admin/documents?q=leave&category=HR&page=1&page_size=20",
    ]);
    expect(paths(f.request).some((p) => p.includes("q=l&"))).toBe(false);
  });

  it("F6 FR-2.5-01 pager shows only when there is more than one page", async () => {
    const user = userEvent.setup();
    const f = fakeClient((p) => {
      const page = Number(/page=(\d+)/.exec(p)?.[1]);
      return { ...list(TWO, 45), page };
    });
    const a = renderWithProviders(<AdminDocumentsPage client={f.client} />);
    expect(await screen.findByText("Page 1 of 3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Page 2 of 3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Page 3 of 3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    a.unmount();

    const g = fakeClient(() => list(TWO, 20));
    renderWithProviders(<AdminDocumentsPage client={g.client} />);
    await screen.findByText("IT_Security.docx");
    expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
    expect(screen.queryByText(/^Page \d+ of \d+$/)).toBeNull();
  });

  it("F7 NFR-2.5-01 first load shows the loading state", async () => {
    let release: (v: DocumentListOut) => void = () => undefined;
    const held = new Promise<DocumentListOut>((r) => {
      release = r;
    });
    const f = fakeClient(() => held);
    renderWithProviders(<AdminDocumentsPage client={f.client} />);
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent("Loading documents…");
    expect(screen.queryByText("No documents yet")).toBeNull();
    expect(screen.queryByText("No documents match")).toBeNull();
    expect(screen.queryByText("HR_Leave_Policy.pdf")).toBeNull();
    await act(async () => {
      release(list(TWO));
    });
    expect(await screen.findByText("IT_Security.docx")).toBeInTheDocument();
    expect(screen.queryByText("Loading documents…")).toBeNull();
  });

  it("F8 NFR-2.5-01 / Error row: a 5xx or network failure shows the plain message and keeps the list", async () => {
    const user = userEvent.setup();
    const msg = "The assistant is temporarily unavailable, please try again.";
    let broken = true;
    const f = fakeClient(() => {
      if (broken) throw new ApiError(503, "upstream_unavailable", msg);
      return list(TWO);
    });
    const a = renderWithProviders(<AdminDocumentsPage client={f.client} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(msg);
    broken = false;
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("IT_Security.docx")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    a.unmount();

    let fail = false;
    const g = fakeClient(() => {
      if (fail)
        throw new ApiError(0, "network_error", "Can't reach the server.");
      return list(TWO);
    });
    const b = renderWithProviders(<AdminDocumentsPage client={g.client} />);
    await screen.findByText("IT_Security.docx");
    fail = true;
    await act(async () => {
      await b.queryClient.invalidateQueries({ queryKey: ["admin"] });
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Can't reach the server.",
    );
    expect(screen.getByText("HR_Leave_Policy.pdf")).toBeInTheDocument();
    expect(screen.getByText("IT_Security.docx")).toBeInTheDocument();
  });

  it("F9 Edge: a 403 admin_session_required shows no inline error; the list refetches after unlock invalidation", async () => {
    let n = 0;
    const f = fakeClient(() => {
      n += 1;
      if (n === 1) {
        throw new ApiError(
          403,
          "admin_session_required",
          "Unlock Admin Mode to continue.",
        );
      }
      return list(TWO);
    });
    const a = renderWithProviders(<AdminDocumentsPage client={f.client} />);
    await waitFor(() => expect(f.request).toHaveBeenCalledTimes(1));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("No documents yet")).toBeNull();
    expect(screen.queryByText("No documents match")).toBeNull();
    await act(async () => {
      await a.queryClient.invalidateQueries({ queryKey: ["admin"] });
    });
    expect(f.request).toHaveBeenCalledTimes(2);
    expect(await screen.findByText("IT_Security.docx")).toBeInTheDocument();
  });

  it("F10 AC-2.5-04 / NFR-2.5-02 no polling while every row is settled", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const f = fakeClient(() =>
      list([
        doc({ filename: "done.txt", status: "ready" }),
        doc({
          filename: "bad.txt",
          status: "failed",
          error_message: FAILED_REASON,
        }),
      ]),
    );
    renderWithProviders(<AdminDocumentsPage client={f.client} />);
    await screen.findByText("done.txt");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(f.request).toHaveBeenCalledTimes(1);
  });

  it("F11 FR-2.5-02 missing uploader or category shows a dash", async () => {
    const f = fakeClient(() =>
      list([doc({ uploaded_by_email: null, category: null })]),
    );
    renderWithProviders(<AdminDocumentsPage client={f.client} />);
    await screen.findByText("HR_Leave_Policy.pdf");
    const table = screen.getByRole("table", { name: "Documents" });
    const cells = within(within(table).getAllByRole("row")[1]).getAllByRole(
      "cell",
    );
    expect(cells[1]).toHaveTextContent("—");
    expect(cells[2]).toHaveTextContent("—");
  });
});
