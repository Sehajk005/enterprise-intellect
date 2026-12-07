import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, GENERIC_ERROR_MESSAGE } from "@/api/errors";
import type { ApiClient, ApiRequestInit } from "@/api/client";
import type { DocumentListOut, DocumentOut } from "@/api/types";
import { renderWithProviders } from "@/test/render";
import { AdminDocumentsPage } from "./AdminDocumentsPage";

const SENTENCE = "Only PDF, DOCX and TXT files up to 10 MB are supported.";
const NETWORK_MESSAGE =
  "Can't reach the server. Check your connection and try again.";

function doc(over: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id: crypto.randomUUID(),
    filename: "IT_Security.docx",
    scope: "kb",
    status: "ready",
    error_message: null,
    category: "IT",
    effective_date: null,
    version: 1,
    page_count: 3,
    uploaded_by_email: "admin@example.com",
    chat_id: null,
    created_at: "2026-12-01T12:00:00Z",
    ...over,
  };
}

function list(items: DocumentOut[]): DocumentListOut {
  return { items, total: items.length, page: 1, page_size: 20 };
}

const EXISTING = doc();
const CREATED = doc({
  filename: "HR_Leave_Policy.pdf",
  status: "pending",
  category: "HR",
});

interface Opts {
  /** Behaviour of each POST, in order; the last entry repeats. */
  posts?: ((init: ApiRequestInit) => unknown)[];
  list?: (path: string, getIndex: number) => DocumentListOut;
}

function setup(opts: Opts = {}) {
  let gets = 0;
  let posts = 0;
  const postFns = opts.posts ?? [() => CREATED];
  const request = vi.fn(async (path: string, init: ApiRequestInit = {}) => {
    if (init.method === "POST") {
      const fn = postFns[Math.min(posts, postFns.length - 1)];
      posts += 1;
      return fn(init);
    }
    gets += 1;
    if (opts.list) return opts.list(path, gets);
    return list(gets === 1 ? [EXISTING] : [EXISTING, CREATED]);
  });
  const client = { request } as unknown as ApiClient;
  const postCalls = () =>
    request.mock.calls.filter((c) => c[1]?.method === "POST") as [
      string,
      ApiRequestInit,
    ][];
  const getCalls = () =>
    request.mock.calls.filter((c) => c[1]?.method !== "POST");
  return { client, request, postCalls, getCalls };
}

type User = ReturnType<typeof userEvent.setup>;

const pdf = (name = "HR_Leave_Policy.pdf") =>
  new File(["%PDF-1.4"], name, { type: "application/pdf" });

const dialog = () => screen.getByRole("dialog", { name: "Upload document" });
const submitButton = () =>
  within(dialog()).getByRole("button", {
    name: /^Upload(ing)?(…| document)?$/,
  });
const fileInput = () =>
  within(dialog()).getByLabelText("File") as HTMLInputElement;
const categoryTrigger = () =>
  within(dialog()).getByRole("combobox", { name: "Category" });
const dateInput = () =>
  within(dialog()).getByLabelText(
    "Effective date (optional)",
  ) as HTMLInputElement;

async function openDialog(user: User) {
  await user.click(screen.getByRole("button", { name: "Upload" }));
  return dialog();
}

async function pick(user: User, file: File) {
  await user.upload(fileInput(), file);
}

async function chooseCategory(user: User, name: string) {
  await user.click(categoryTrigger());
  await user.click(await screen.findByRole("option", { name }));
}

async function fillValid(
  user: User,
  {
    file = pdf(),
    category = "HR",
    date,
  }: { file?: File; category?: string; date?: string } = {},
) {
  await pick(user, file);
  await chooseCategory(user, category);
  if (date) fireEvent.change(dateInput(), { target: { value: date } });
}

const formDataOf = (c: [string, ApiRequestInit]) => c[1].formData as FormData;

async function renderPage(s: ReturnType<typeof setup>) {
  const user = userEvent.setup({ applyAccept: false });
  renderWithProviders(<AdminDocumentsPage client={s.client} />);
  await screen.findByText(/IT_Security\.docx|No documents|HR_Leave_Policy/);
  return user;
}

afterEach(() => {
  vi.useRealTimers();
});

describe("AdminDocumentsPage upload", () => {
  it("U1 FR-2.5-03 the title-row Upload button opens the dialog with File, Category and Effective date", async () => {
    const s = setup();
    const user = await renderPage(s);
    await openDialog(user);
    expect(fileInput().type).toBe("file");
    const accept = fileInput().getAttribute("accept") ?? "";
    for (const ext of [".pdf", ".docx", ".txt"]) expect(accept).toContain(ext);
    expect(
      within(dialog()).getByText("PDF, DOCX or TXT, up to 10 MB."),
    ).toBeVisible();
    expect(categoryTrigger()).toHaveTextContent("Select a category");
    await user.click(categoryTrigger());
    const options = (await screen.findAllByRole("option")).map(
      (o) => o.textContent,
    );
    expect(options).toEqual(["HR", "IT", "Finance", "Legal", "General"]);
    await user.keyboard("{Escape}");
    expect(dateInput().type).toBe("date");
    expect(dateInput()).toHaveValue("");
    expect(
      within(dialog()).getByRole("button", { name: "Cancel" }),
    ).toBeInTheDocument();
    expect(
      within(dialog()).getByRole("button", { name: "Upload document" }),
    ).toBeInTheDocument();
  });

  it("U2 UI §8 the empty list shows a secondary Upload document button that opens the same dialog; the no-match state does not", async () => {
    const a = setup({ list: () => list([]) });
    const user = await renderPage(a);
    const emptyBtn = screen.getByRole("button", { name: "Upload document" });
    expect(emptyBtn.className).not.toMatch(/(^|\s)bg-primary(\s|$)/);
    await user.click(emptyBtn);
    expect(dialog()).toBeInTheDocument();
  });

  it("WR-01 Cancel from the empty-state opener returns focus to that button", async () => {
    const a = setup({ list: () => list([]) });
    const user = await renderPage(a);
    const emptyBtn = screen.getByRole("button", { name: "Upload document" });
    await user.click(emptyBtn);
    await user.click(within(dialog()).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(
      screen.getByRole("button", { name: "Upload document" }),
    ).toHaveFocus();
  });

  it("U2 (b) no Upload document button in the no-match state", async () => {
    const b = setup({
      list: (path) =>
        path.includes("status=failed")
          ? list([])
          : list([doc({ status: "failed", error_message: "x" })]),
    });
    const user = await renderPage(b);
    await user.click(screen.getByRole("combobox", { name: "Status" }));
    await user.click(await screen.findByRole("option", { name: "Failed" }));
    await screen.findByText("No documents match");
    expect(
      screen.getByRole("button", { name: "Clear filters" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Upload document" }),
    ).toBeNull();
    expect(screen.getByRole("button", { name: "Upload" })).toBeInTheDocument();
  });

  it("U3 AC-2.5-02 a wrong file type is blocked before sending", async () => {
    const s = setup();
    const user = await renderPage(s);
    await openDialog(user);
    await pick(user, new File(["x"], "notes.png", { type: "image/png" }));
    const msg = within(dialog()).getByText(SENTENCE);
    expect(fileInput()).toHaveAttribute("aria-invalid", "true");
    expect(fileInput().getAttribute("aria-describedby")).toContain(msg.id);
    await chooseCategory(user, "HR");
    await user.click(submitButton());
    expect(s.postCalls()).toHaveLength(0);
    expect(within(dialog()).getByText(SENTENCE)).toBeInTheDocument();
    await pick(user, pdf());
    expect(within(dialog()).queryByText(SENTENCE)).toBeNull();
  });

  it("U4 AC-2.5-02 / Error row: a file over 10 MB is blocked before sending", async () => {
    const s = setup();
    const user = await renderPage(s);
    await openDialog(user);
    const big = pdf("big.pdf");
    Object.defineProperty(big, "size", { value: 10 * 1024 * 1024 + 1 });
    await pick(user, big);
    expect(within(dialog()).getByText(SENTENCE)).toBeInTheDocument();
    await chooseCategory(user, "HR");
    await user.click(submitButton());
    expect(s.postCalls()).toHaveLength(0);
  });

  it("U5 AC-2.5-02 a missing category shows 'Choose a category' under the field and nothing is sent", async () => {
    const s = setup();
    const user = await renderPage(s);
    await openDialog(user);
    await pick(user, pdf());
    await user.click(submitButton());
    const msg = within(dialog()).getByText("Choose a category");
    expect(categoryTrigger()).toHaveAttribute("aria-invalid", "true");
    expect(categoryTrigger().getAttribute("aria-describedby")).toContain(
      msg.id,
    );
    expect(s.postCalls()).toHaveLength(0);
    await chooseCategory(user, "IT");
    expect(within(dialog()).queryByText("Choose a category")).toBeNull();
  });

  it("U6 submitting an empty form shows both field messages and sends nothing", async () => {
    const s = setup();
    const user = await renderPage(s);
    await openDialog(user);
    await user.click(submitButton());
    expect(within(dialog()).getByText("Choose a file")).toBeInTheDocument();
    expect(within(dialog()).getByText("Choose a category")).toBeInTheDocument();
    expect(s.postCalls()).toHaveLength(0);
    expect(fileInput()).toHaveFocus();
  });

  it("U7 FR-2.5-03 / Behaviour 2 a valid upload sends multipart, closes the dialog and the new pending row appears and polling starts (FR-2.5-06)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = setup();
    const user = userEvent.setup({
      applyAccept: false,
      advanceTimers: vi.advanceTimersByTime,
    });
    renderWithProviders(<AdminDocumentsPage client={s.client} />);
    await screen.findByText("IT_Security.docx");
    await openDialog(user);
    await fillValid(user, { date: "2026-12-01" });
    await user.click(submitButton());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const posts = s.postCalls();
    expect(posts).toHaveLength(1);
    expect(posts[0][0]).toBe("/admin/documents");
    expect(posts[0][1].method).toBe("POST");
    const fd = formDataOf(posts[0]);
    expect((fd.get("file") as File).name).toBe("HR_Leave_Policy.pdf");
    expect(fd.get("category")).toBe("HR");
    expect(fd.get("effective_date")).toBe("2026-12-01");
    const table = screen.getByRole("table", { name: "Documents" });
    expect(
      await within(table).findByText("HR_Leave_Policy.pdf"),
    ).toBeInTheDocument();
    expect(within(table).getByText("Pending")).toBeInTheDocument();
    expect(s.getCalls()).toHaveLength(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    // GET 1 initial, GET 2 the upload's invalidation, GET 3 and 4 the 2 s polls.
    expect(s.getCalls()).toHaveLength(4);
    for (const call of s.getCalls()) {
      expect(call[0]).toBe("/admin/documents?page=1&page_size=20");
    }
    expect(screen.getByRole("button", { name: "Upload" })).toHaveFocus();
  });

  it("U8 FR-2.5-03 the effective date is optional", async () => {
    const s = setup();
    const user = await renderPage(s);
    await openDialog(user);
    await fillValid(user, {
      file: new File(["hello"], "notes.txt", { type: "text/plain" }),
      category: "General",
    });
    await user.click(submitButton());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(formDataOf(s.postCalls()[0]).has("effective_date")).toBe(false);
  });

  it("U9 NFR-2.5-01 the upload shows a loading state and cannot be sent twice or closed mid-request", async () => {
    let release: (v: unknown) => void = () => undefined;
    const held = new Promise((r) => {
      release = r;
    });
    const s = setup({ posts: [() => held] });
    const user = await renderPage(s);
    await openDialog(user);
    await fillValid(user);
    await user.click(submitButton());
    const btn = await within(dialog()).findByRole("button", {
      name: "Uploading…",
    });
    expect(btn).toBeDisabled();
    await user.click(btn);
    await user.keyboard("{Escape}");
    expect(dialog()).toBeInTheDocument();
    expect(fileInput()).toBeDisabled();
    expect(categoryTrigger()).toBeDisabled();
    expect(dateInput()).toBeDisabled();
    expect(
      within(dialog()).getByRole("button", { name: "Cancel" }),
    ).toBeDisabled();
    expect(s.postCalls()).toHaveLength(1);
    await act(async () => {
      release(CREATED);
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(s.postCalls()).toHaveLength(1);
  });

  it("U10 NFR-2.5-01 / Error row Network or 5xx: the failure shows the plain message, keeps the dialog and its values, and the list is unchanged", async () => {
    const unavailable =
      "The assistant is temporarily unavailable, please try again.";
    const a = setup({
      posts: [
        () => {
          throw new ApiError(503, "upstream_unavailable", unavailable);
        },
        () => CREATED,
      ],
    });
    const user = await renderPage(a);
    await openDialog(user);
    await fillValid(user, { date: "2026-12-01" });
    await user.click(submitButton());
    expect(await within(dialog()).findByRole("alert")).toHaveTextContent(
      unavailable,
    );
    expect(categoryTrigger()).toHaveTextContent("HR");
    expect(dateInput()).toHaveValue("2026-12-01");
    expect(submitButton()).toBeEnabled();
    expect(a.getCalls()).toHaveLength(1);
    await user.click(submitButton());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const posts = a.postCalls();
    expect(posts).toHaveLength(2);
    for (const p of posts) {
      const fd = formDataOf(p);
      expect((fd.get("file") as File).name).toBe("HR_Leave_Policy.pdf");
      expect(fd.get("category")).toBe("HR");
      expect(fd.get("effective_date")).toBe("2026-12-01");
    }
  });

  it("U10 (b) a network failure reads with a next step and keeps the values", async () => {
    const b = setup({
      posts: [
        () => {
          throw new ApiError(0, "network_error", "Can't reach the server.");
        },
      ],
    });
    const user = await renderPage(b);
    await openDialog(user);
    await fillValid(user, { date: "2026-12-01" });
    await user.click(submitButton());
    expect(await within(dialog()).findByRole("alert")).toHaveTextContent(
      NETWORK_MESSAGE,
    );
    expect(categoryTrigger()).toHaveTextContent("HR");
    expect(dateInput()).toHaveValue("2026-12-01");
  });

  it("U11 D4: a server rejection shows the server's message inline; a non-ApiError shows the generic message", async () => {
    const a = setup({
      posts: [
        () => {
          throw new ApiError(415, "unsupported_file", SENTENCE);
        },
      ],
    });
    const user = await renderPage(a);
    await openDialog(user);
    await fillValid(user);
    await user.click(submitButton());
    expect(await within(dialog()).findByRole("alert")).toHaveTextContent(
      SENTENCE,
    );
    expect(dialog()).toBeInTheDocument();
  });

  it("U11 (b) a plain Error shows GENERIC_ERROR_MESSAGE, not its text", async () => {
    const b = setup({
      posts: [
        () => {
          throw new Error("boom");
        },
      ],
    });
    const user = await renderPage(b);
    await openDialog(user);
    await fillValid(user);
    await user.click(submitButton());
    const alert = await within(dialog()).findByRole("alert");
    expect(alert).toHaveTextContent(GENERIC_ERROR_MESSAGE);
    expect(alert).not.toHaveTextContent("boom");
  });

  it("U12 Edge: admin session expires mid-upload: a 403 shows no inline error and the form keeps its values", async () => {
    const s = setup({
      posts: [
        () => {
          throw new ApiError(
            403,
            "admin_session_required",
            "Unlock Admin Mode to continue.",
          );
        },
        () => CREATED,
      ],
    });
    const user = await renderPage(s);
    await openDialog(user);
    await fillValid(user, { category: "Finance", date: "2026-12-01" });
    await user.click(submitButton());
    await waitFor(() => expect(s.postCalls()).toHaveLength(1));
    await waitFor(() => expect(submitButton()).toBeEnabled());
    expect(within(dialog()).queryByRole("alert")).toBeNull();
    expect(dialog()).toBeInTheDocument();
    expect(categoryTrigger()).toHaveTextContent("Finance");
    expect(dateInput()).toHaveValue("2026-12-01");
    await user.click(submitButton());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const posts = s.postCalls();
    expect(posts).toHaveLength(2);
    const fd = formDataOf(posts[1]);
    expect((fd.get("file") as File).name).toBe("HR_Leave_Policy.pdf");
    expect(fd.get("category")).toBe("Finance");
    expect(fd.get("effective_date")).toBe("2026-12-01");
  });

  it("U13 Cancel closes without sending and a reopened dialog starts empty", async () => {
    const s = setup();
    const user = await renderPage(s);
    await openDialog(user);
    await pick(user, new File(["x"], "x.png", { type: "image/png" }));
    await fillValid(user, { date: "2026-12-01" });
    await user.click(within(dialog()).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(s.postCalls()).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Upload" })).toHaveFocus();
    await openDialog(user);
    expect(categoryTrigger()).toHaveTextContent("Select a category");
    expect(dateInput()).toHaveValue("");
    expect(within(dialog()).queryByRole("alert")).toBeNull();
    expect(within(dialog()).queryByText(SENTENCE)).toBeNull();
    expect(within(dialog()).queryByText("Choose a file")).toBeNull();
    expect(within(dialog()).queryByText("Choose a category")).toBeNull();
  });
});
