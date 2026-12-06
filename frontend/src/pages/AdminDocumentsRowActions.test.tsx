import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/errors";
import type { ApiClient, ApiRequestInit } from "@/api/client";
import type {
  DocumentListOut,
  DocumentOut,
  DuplicateConflict,
} from "@/api/types";
import { renderWithProviders } from "@/test/render";
import { AdminDocumentsPage } from "./AdminDocumentsPage";

const NETWORK = "Can't reach the server. Check your connection and try again.";
const UNAVAILABLE =
  "The assistant is temporarily unavailable, please try again.";
const FAILED_REASON =
  "This PDF has no readable text. Scanned PDFs aren't supported yet.";
const HR = "HR_Leave_Policy.pdf";

function doc(over: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id: crypto.randomUUID(),
    filename: HR,
    scope: "kb",
    status: "ready",
    error_message: null,
    category: "HR",
    effective_date: null,
    version: 1,
    page_count: 3,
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

type Fn = (init: ApiRequestInit) => unknown;
const net = () => {
  throw new ApiError(0, "network_error", "Can't reach the server.");
};
const unavailable = () => {
  throw new ApiError(503, "upstream_unavailable", UNAVAILABLE);
};
const forbidden = () => {
  throw new ApiError(
    403,
    "admin_session_required",
    "Unlock Admin Mode to continue.",
  );
};
const apiErr = (status: number, code: string, msg: string) => () => {
  throw new ApiError(status, code, msg);
};

interface Script {
  gets: (DocumentListOut | Error)[];
  retry?: Fn[];
  del?: Fn[];
  post?: Fn[];
}

function setup(s: Script) {
  let g = 0;
  const n = { retry: 0, del: 0, post: 0 };
  const pick = (
    fns: Fn[] | undefined,
    key: keyof typeof n,
    init: ApiRequestInit,
  ) => {
    const fn = (fns ?? [() => undefined])[
      Math.min(n[key], (fns ?? [0]).length - 1)
    ];
    n[key] += 1;
    return fn(init);
  };
  const request = vi.fn(async (path: string, init: ApiRequestInit = {}) => {
    if (init.method === "POST" && path.endsWith("/retry"))
      return pick(s.retry, "retry", init);
    if (init.method === "POST") return pick(s.post, "post", init);
    if (init.method === "DELETE") return pick(s.del, "del", init);
    const r = s.gets[Math.min(g, s.gets.length - 1)];
    g += 1;
    if (r instanceof Error) throw r;
    return r;
  });
  const calls = (m: string, suffix?: string) =>
    request.mock.calls.filter(
      (c) =>
        (c[1]?.method ?? "GET") === m &&
        (suffix === undefined
          ? m !== "POST" || !(c[0] as string).endsWith("/retry")
          : (c[0] as string).endsWith(suffix)),
    ) as [string, ApiRequestInit][];
  return { client: { request } as unknown as ApiClient, request, calls };
}

const gets = (s: ReturnType<typeof setup>) => s.calls("GET");
const held = <T,>() => {
  let release: (v: T) => void = () => undefined;
  const p = new Promise<T>((r) => {
    release = r;
  });
  return { p, release };
};

const A = () => doc({ filename: "a.pdf" });
const B = () =>
  doc({ filename: "b.pdf", status: "failed", error_message: FAILED_REASON });

async function open(
  s: ReturnType<typeof setup>,
  filename: string,
  item: string,
) {
  const user = userEvent.setup({ applyAccept: false });
  renderWithProviders(<AdminDocumentsPage client={s.client} />);
  await screen.findByText(filename);
  await user.click(
    screen.getByRole("button", { name: `Actions for ${filename}` }),
  );
  await user.click(await screen.findByRole("menuitem", { name: item }));
  return user;
}

const deleteDialog = () =>
  screen.findByRole("dialog", { name: `Delete ${HR}?` });
const fdOf = (c: [string, ApiRequestInit]) => c[1].formData as FormData;

afterEach(() => {
  vi.useRealTimers();
});

describe("AdminDocumentsPage row actions", () => {
  it("R1 FR-2.5-05 menu items follow the status", async () => {
    const s = setup({
      gets: [
        list([
          A(),
          B(),
          doc({ filename: "c.pdf", status: "pending" }),
          doc({ filename: "d.pdf", status: "processing" }),
        ]),
      ],
    });
    const user = userEvent.setup();
    renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("a.pdf");
    const table = screen.getByRole("table", { name: "Documents" });
    const headers = within(table).getAllByRole("columnheader");
    expect(headers.at(-1)).toHaveTextContent("Actions");
    await user.click(screen.getByRole("button", { name: "Actions for a.pdf" }));
    let items = await screen.findAllByRole("menuitem");
    expect(items.map((i) => i.textContent)).toEqual(["Replace", "Delete"]);
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
    await user.click(screen.getByRole("button", { name: "Actions for b.pdf" }));
    items = await screen.findAllByRole("menuitem");
    expect(items.map((i) => i.textContent)).toEqual(["Retry", "Delete"]);
    expect(
      screen.queryByRole("button", { name: "Actions for c.pdf" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Actions for d.pdf" }),
    ).toBeNull();
  });

  it("R2 Error row: a failed row shows badge, reason and Retry, Delete", async () => {
    const s = setup({ gets: [list([B()])] });
    const user = userEvent.setup();
    renderWithProviders(<AdminDocumentsPage client={s.client} />);
    const reason = await screen.findByText(FAILED_REASON);
    const row = reason.closest("tr") as HTMLElement;
    expect(within(row).getByText("Failed")).toBeInTheDocument();
    await user.click(
      within(row).getByRole("button", { name: "Actions for b.pdf" }),
    );
    const items = await screen.findAllByRole("menuitem");
    expect(items.map((i) => i.textContent)).toEqual(["Retry", "Delete"]);
  });

  it("R3 FR-2.5-05 / NFR-2.5-01 Retry re-runs ingestion with a loading state", async () => {
    const b = B();
    const h = held<DocumentOut>();
    const s = setup({
      gets: [
        list([b]),
        list([{ ...b, status: "pending", error_message: null }]),
      ],
      retry: [() => h.p],
    });
    await open(s, "b.pdf", "Retry");
    await waitFor(() => expect(s.calls("POST", "/retry")).toHaveLength(1));
    expect(s.calls("POST", "/retry")[0][0]).toBe(
      `/admin/documents/${b.id}/retry`,
    );
    const btn = screen.getByRole("button", { name: "Actions for b.pdf" });
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute("aria-busy", "true");
    await act(async () => {
      h.release({ ...b, status: "pending", error_message: null });
    });
    await waitFor(() => expect(gets(s)).toHaveLength(2));
    const table = screen.getByRole("table", { name: "Documents" });
    await waitFor(() =>
      expect(within(table).getByText("Pending")).toBeInTheDocument(),
    );
    expect(
      screen.queryByRole("button", { name: "Actions for b.pdf" }),
    ).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("R4 Error row: a 5xx or network failure on Retry shows one sentence and keeps the list", async () => {
    const s = setup({ gets: [list([B()])], retry: [unavailable] });
    const user = await open(s, "b.pdf", "Retry");
    expect(await screen.findByRole("alert")).toHaveTextContent(UNAVAILABLE);
    expect(gets(s)).toHaveLength(1);
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Actions for b.pdf" }),
    ).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("R4b Error row: a network failure on Retry shows the connection sentence", async () => {
    const s = setup({ gets: [list([B()])], retry: [net] });
    await open(s, "b.pdf", "Retry");
    expect(await screen.findByRole("alert")).toHaveTextContent(NETWORK);
    expect(gets(s)).toHaveLength(1);
  });

  it("R5 FS-2.4 retry on a non-failed document (409) shows the sentence and refetches", async () => {
    const msg = "Only failed documents can be retried.";
    const s = setup({
      gets: [list([B()]), list([doc({ filename: "b.pdf" })])],
      retry: [apiErr(409, "conflict", msg)],
    });
    await open(s, "b.pdf", "Retry");
    expect(await screen.findByRole("alert")).toHaveTextContent(msg);
    await waitFor(() => expect(gets(s)).toHaveLength(2));
  });

  it("R6 Edge: a 403 during Retry shows nothing inline and the row can retry again", async () => {
    const s = setup({ gets: [list([B()])], retry: [forbidden, forbidden] });
    const user = await open(s, "b.pdf", "Retry");
    await waitFor(() => expect(s.calls("POST", "/retry")).toHaveLength(1));
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Actions for b.pdf" }),
      ).toBeEnabled(),
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(gets(s)).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Actions for b.pdf" }));
    await user.click(await screen.findByRole("menuitem", { name: "Retry" }));
    await waitFor(() => expect(s.calls("POST", "/retry")).toHaveLength(2));
  });

  it("R7 AC-2.5-04 the Delete confirmation names the file", async () => {
    const s = setup({ gets: [list([doc()])] });
    await open(s, HR, "Delete");
    const d = await deleteDialog();
    expect(within(d).getByText("This can't be undone.")).toBeInTheDocument();
    expect(
      within(d)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["Cancel", "Delete"]);
    expect(s.calls("DELETE")).toHaveLength(0);
  });

  it("R8 FR-2.5-05 / NFR-2.5-01 Delete removes the row", async () => {
    const d1 = doc();
    const h = held<undefined>();
    const s = setup({ gets: [list([d1]), list([])], del: [() => h.p] });
    const user = await open(s, HR, "Delete");
    const d = await deleteDialog();
    await user.click(within(d).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(s.calls("DELETE")).toHaveLength(1));
    expect(s.calls("DELETE")[0][0]).toBe(`/admin/documents/${d1.id}`);
    const busy = within(d).getByRole("button", { name: "Deleting…" });
    expect(busy).toBeDisabled();
    await user.keyboard("{Escape}");
    expect(
      screen.getByRole("dialog", { name: `Delete ${HR}?` }),
    ).toBeInTheDocument();
    await user.click(busy);
    expect(s.calls("DELETE")).toHaveLength(1);
    await act(async () => {
      h.release(undefined);
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(gets(s)).toHaveLength(2));
    await waitFor(() => expect(screen.queryByText(HR)).toBeNull());
    expect(screen.getByRole("button", { name: "Upload" })).toHaveFocus();
  });

  it("R9 Delete Cancel sends nothing and returns focus to the row", async () => {
    const s = setup({ gets: [list([doc()])] });
    const user = await open(s, HR, "Delete");
    const d = await deleteDialog();
    await user.click(within(d).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(s.calls("DELETE")).toHaveLength(0);
    expect(
      screen.getByRole("button", { name: `Actions for ${HR}` }),
    ).toHaveFocus();
  });

  it("R10 Error row: a 5xx on Delete keeps the dialog and Delete can be repeated", async () => {
    const s = setup({
      gets: [list([doc()]), list([])],
      del: [unavailable, () => undefined],
    });
    const user = await open(s, HR, "Delete");
    const d = await deleteDialog();
    await user.click(within(d).getByRole("button", { name: "Delete" }));
    expect(await within(d).findByRole("alert")).toHaveTextContent(UNAVAILABLE);
    expect(gets(s)).toHaveLength(1);
    await user.click(within(d).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(s.calls("DELETE")).toHaveLength(2));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(gets(s)).toHaveLength(2));
  });

  it("R10b Error row: a network failure on Delete shows the connection sentence", async () => {
    const s = setup({ gets: [list([doc()])], del: [net] });
    const user = await open(s, HR, "Delete");
    const d = await deleteDialog();
    await user.click(within(d).getByRole("button", { name: "Delete" }));
    expect(await within(d).findByRole("alert")).toHaveTextContent(NETWORK);
  });

  it("R11 Edge: a 403 during Delete shows nothing inline and Delete can be repeated", async () => {
    const s = setup({
      gets: [list([doc()]), list([])],
      del: [forbidden, () => undefined],
    });
    const user = await open(s, HR, "Delete");
    const d = await deleteDialog();
    await user.click(within(d).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(s.calls("DELETE")).toHaveLength(1));
    await waitFor(() =>
      expect(within(d).getByRole("button", { name: "Delete" })).toBeEnabled(),
    );
    expect(within(d).queryByRole("alert")).toBeNull();
    expect(
      screen.getByRole("dialog", { name: `Delete ${HR}?` }),
    ).toBeInTheDocument();
    await user.click(within(d).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(s.calls("DELETE")).toHaveLength(2));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("R12 404 on Delete shows the sentence and refetches the list", async () => {
    const msg = "This item doesn't exist or you don't have access.";
    const s = setup({
      gets: [list([doc()]), list([])],
      del: [apiErr(404, "not_found", msg)],
    });
    const user = await open(s, HR, "Delete");
    const d = await deleteDialog();
    await user.click(within(d).getByRole("button", { name: "Delete" }));
    expect(await within(d).findByRole("alert")).toHaveTextContent(msg);
    await waitFor(() => expect(gets(s)).toHaveLength(2));
  });

  async function replaceSetup(
    post: Fn[],
    row: Partial<DocumentOut> = {
      category: "HR",
      effective_date: "2026-11-01",
    },
  ) {
    const s = setup({ gets: [list([doc(row)]), list([doc(row)])], post });
    const user = await open(s, HR, "Replace");
    const d = await screen.findByRole("dialog", { name: "Replace document" });
    return { s, user, d };
  }
  const pickFile = (
    user: ReturnType<typeof userEvent.setup>,
    d: HTMLElement,
    name = "new-draft.pdf",
    type = "application/pdf",
  ) =>
    user.upload(
      within(d).getByLabelText("File"),
      new File(["%PDF-1.4"], name, { type }),
    );
  const submit = (user: ReturnType<typeof userEvent.setup>, d: HTMLElement) =>
    user.click(within(d).getByRole("button", { name: "Replace document" }));

  it("R13 FR-2.5-05 / Behaviour 4 Replace opens the form pre-set to that file", async () => {
    const { s, user, d } = await replaceSetup([
      () => doc({ status: "pending", version: 2 }),
    ]);
    expect(
      within(d).getByText("Replacing HR_Leave_Policy.pdf (v1)."),
    ).toBeInTheDocument();
    expect(
      within(d).getByRole("combobox", { name: "Category" }),
    ).toHaveTextContent("HR");
    expect(within(d).getByLabelText("Effective date (optional)")).toHaveValue(
      "2026-11-01",
    );
    expect(
      (within(d).getByLabelText("File") as HTMLInputElement).files,
    ).toHaveLength(0);
    await pickFile(user, d);
    await submit(user, d);
    await waitFor(() => expect(s.calls("POST")).toHaveLength(1));
    const [path] = s.calls("POST")[0];
    expect(path).toBe("/admin/documents");
    const fd = fdOf(s.calls("POST")[0]);
    expect((fd.get("file") as File).name).toBe(HR);
    expect(fd.get("category")).toBe("HR");
    expect(fd.get("effective_date")).toBe("2026-11-01");
    expect(fd.get("on_conflict")).toBe("replace");
    expect(fd.has("new_filename")).toBe(false);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(gets(s)).toHaveLength(2));
  });

  it("R14 Behaviour 4 'Updating to v2' shows until the new version is ready", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const v2 = doc({ version: 2, status: "pending" });
    const v1 = doc({ version: 1 });
    const other = doc({ filename: "Other.pdf" });
    const s = setup({
      gets: [list([v2, v1, other]), list([{ ...v2, status: "ready" }, other])],
    });
    renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("Other.pdf");
    const rows = within(screen.getByRole("table", { name: "Documents" }))
      .getAllByRole("row")
      .slice(1);
    expect(within(rows[0]).queryByText("Updating to v2")).toBeNull();
    expect(within(rows[1]).getByText("Updating to v2")).toBeInTheDocument();
    expect(within(rows[2]).queryByText(/Updating/)).toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    const table = screen.getByRole("table", { name: "Documents" });
    expect(within(table).getAllByText("v2")).toHaveLength(1);
    expect(within(table).queryByText(/Updating to/)).toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(gets(s)).toHaveLength(2);
  });

  it("R15 FR-2.5-03 the file and category checks still apply in Replace mode", async () => {
    const { s, user, d } = await replaceSetup([() => undefined]);
    await pickFile(user, d, "notes.png", "image/png");
    expect(
      within(d).getByText(
        "Only PDF, DOCX and TXT files up to 10 MB are supported.",
        {
          selector: "#upload-file-error",
        },
      ),
    ).toBeInTheDocument();
    await submit(user, d);
    expect(s.calls("POST")).toHaveLength(0);
  });

  it("R15b a row without a category starts empty and requires one", async () => {
    const { s, user, d } = await replaceSetup([() => undefined], {
      category: null,
      effective_date: null,
    });
    expect(
      within(d).getByRole("combobox", { name: "Category" }),
    ).toHaveTextContent("Select a category");
    await pickFile(user, d);
    await submit(user, d);
    expect(await within(d).findByText("Choose a category")).toBeInTheDocument();
    expect(s.calls("POST")).toHaveLength(0);
  });

  it("R16a Replace on an identical file shows the duplicate dialog with Cancel only", async () => {
    const existing = doc();
    const conflict: DuplicateConflict = {
      kind: "duplicate_identical",
      existing,
      allowed_actions: ["cancel"],
      suggested_filename: null,
    };
    const { user, d } = await replaceSetup([
      () => {
        throw new ApiError(
          409,
          "duplicate_identical",
          "This file is already uploaded.",
          null,
          conflict as unknown as Record<string, unknown>,
        );
      },
    ]);
    await pickFile(user, d);
    await submit(user, d);
    const dup = await screen.findByRole("dialog", {
      name: "This exact file is already uploaded",
    });
    expect(
      within(dup)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["Cancel"]);
  });

  it("R16b Replace while a newer version is in flight offers Keep both and re-sends under the row name", async () => {
    const msg = "A new version of this file is still processing.";
    const conflict: DuplicateConflict = {
      kind: "duplicate_name",
      existing: doc(),
      allowed_actions: ["keep_both", "cancel"],
      suggested_filename: "HR_Leave_Policy (2).pdf",
    };
    const { s, user, d } = await replaceSetup([
      () => {
        throw new ApiError(
          409,
          "duplicate_name",
          msg,
          null,
          conflict as unknown as Record<string, unknown>,
        );
      },
      () => doc({ status: "pending", filename: "HR_Leave_Policy (2).pdf" }),
    ]);
    await pickFile(user, d);
    await submit(user, d);
    const dup = await screen.findByRole("dialog", {
      name: `A file named ${HR} already exists`,
    });
    expect(within(dup).queryByRole("radio", { name: "Replace" })).toBeNull();
    expect(within(dup).getByRole("radio", { name: "Keep both" })).toBeChecked();
    expect(within(dup).getByRole("alert")).toHaveTextContent(msg);
    await user.click(within(dup).getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(s.calls("POST")).toHaveLength(2));
    const fd = fdOf(s.calls("POST")[1]);
    expect((fd.get("file") as File).name).toBe(HR);
    expect(fd.get("on_conflict")).toBe("keep_both");
    expect(fd.get("new_filename")).toBe("HR_Leave_Policy (2).pdf");
  });

  it("R17 Replace when the original is gone keeps the form open with the sentence", async () => {
    const msg = "No file with this name exists any more. Upload it again.";
    const { user, d } = await replaceSetup([apiErr(409, "conflict", msg)]);
    await pickFile(user, d);
    await submit(user, d);
    expect(await within(d).findByRole("alert")).toHaveTextContent(msg);
    expect(
      within(d).getByRole("combobox", { name: "Category" }),
    ).toHaveTextContent("HR");
    expect(within(d).getByLabelText("Effective date (optional)")).toHaveValue(
      "2026-11-01",
    );
  });

  it("R18 Upload after Replace starts fresh", async () => {
    const { s, user, d } = await replaceSetup([
      () => doc({ status: "pending" }),
    ]);
    await user.click(within(d).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await user.click(screen.getByRole("button", { name: "Upload" }));
    const u = await screen.findByRole("dialog", { name: "Upload document" });
    expect(
      within(u).getByRole("combobox", { name: "Category" }),
    ).toHaveTextContent("Select a category");
    expect(within(u).getByLabelText("Effective date (optional)")).toHaveValue(
      "",
    );
    expect(within(u).queryByText(/Replacing/)).toBeNull();
    await pickFile(user, u, "fresh.pdf");
    await user.click(within(u).getByRole("combobox", { name: "Category" }));
    await user.click(await screen.findByRole("option", { name: "IT" }));
    await user.click(
      within(u).getByRole("button", { name: "Upload document" }),
    );
    await waitFor(() => expect(s.calls("POST")).toHaveLength(1));
    const fd = fdOf(s.calls("POST")[0]);
    expect(fd.has("on_conflict")).toBe(false);
    expect((fd.get("file") as File).name).toBe("fresh.pdf");
  });

  it("R19 Replace Cancel returns focus to the row's actions button", async () => {
    const { user, d } = await replaceSetup([() => undefined]);
    await user.click(within(d).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(
      screen.getByRole("button", { name: `Actions for ${HR}` }),
    ).toHaveFocus();
  });

  it("R20 Edge: a 403 during Replace shows nothing inline and keeps the form", async () => {
    const { s, user, d } = await replaceSetup([
      forbidden,
      () => doc({ status: "pending" }),
    ]);
    await pickFile(user, d);
    await submit(user, d);
    await waitFor(() => expect(s.calls("POST")).toHaveLength(1));
    await waitFor(() =>
      expect(
        within(d).getByRole("button", { name: "Replace document" }),
      ).toBeEnabled(),
    );
    expect(within(d).queryByRole("alert")).toBeNull();
    expect(
      within(d).getByRole("combobox", { name: "Category" }),
    ).toHaveTextContent("HR");
    expect(within(d).getByLabelText("Effective date (optional)")).toHaveValue(
      "2026-11-01",
    );
    await submit(user, d);
    await waitFor(() => expect(s.calls("POST")).toHaveLength(2));
    const fd = fdOf(s.calls("POST")[1]);
    expect((fd.get("file") as File).name).toBe(HR);
    expect(fd.get("on_conflict")).toBe("replace");
  });
});
