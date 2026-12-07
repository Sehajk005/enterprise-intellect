import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/errors";
import type { ApiClient, ApiRequestInit } from "@/api/client";
import type {
  DocumentListOut,
  DocumentOut,
  DuplicateConflict,
} from "@/api/types";
import { renderWithProviders } from "@/test/render";
import { AdminDocumentsPage } from "./AdminDocumentsPage";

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

function nameConflict(
  over: Partial<DuplicateConflict> = {},
): DuplicateConflict {
  return {
    kind: "duplicate_name",
    existing: doc({ filename: "HR_Leave_Policy.pdf" }),
    allowed_actions: ["replace", "keep_both", "cancel"],
    suggested_filename: "HR_Leave_Policy (2).pdf",
    ...over,
  };
}
const identicalConflict = (): DuplicateConflict => ({
  kind: "duplicate_identical",
  existing: doc({ filename: "HR_Leave_Policy.pdf" }),
  allowed_actions: ["cancel"],
  suggested_filename: null,
});

const nameFn =
  (
    over: Partial<DuplicateConflict> = {},
    msg = "A file with this name already exists.",
  ) =>
  () => {
    throw new ApiError(
      409,
      "duplicate_name",
      msg,
      null,
      nameConflict(over) as unknown as Record<string, unknown>,
    );
  };
const identicalFn = () => {
  throw new ApiError(
    409,
    "duplicate_identical",
    "This file is already uploaded.",
    null,
    identicalConflict() as unknown as Record<string, unknown>,
  );
};
const created = () => CREATED;

function setup(posts: ((init: ApiRequestInit) => unknown)[]) {
  let gets = 0;
  let n = 0;
  const request = vi.fn(async (_path: string, init: ApiRequestInit = {}) => {
    if (init.method === "POST") {
      const fn = posts[Math.min(n, posts.length - 1)];
      n += 1;
      return fn(init);
    }
    gets += 1;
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
  return { client, postCalls, getCalls };
}

type User = ReturnType<typeof userEvent.setup>;

const uploadDialog = () =>
  screen.getByRole("dialog", { name: "Upload document" });
const fd = (c: [string, ApiRequestInit]) => c[1].formData as FormData;

async function start(s: ReturnType<typeof setup>) {
  const user = userEvent.setup({ applyAccept: false });
  renderWithProviders(<AdminDocumentsPage client={s.client} />);
  await screen.findByText("IT_Security.docx");
  await user.click(screen.getByRole("button", { name: "Upload" }));
  const d = uploadDialog();
  await user.upload(
    within(d).getByLabelText("File"),
    new File(["%PDF-1.4"], "HR_Leave_Policy.pdf", { type: "application/pdf" }),
  );
  await user.click(within(d).getByRole("combobox", { name: "Category" }));
  await user.click(await screen.findByRole("option", { name: "HR" }));
  const date = within(d).getByLabelText("Effective date (optional)");
  await user.type(date, "2026-12-01");
  await user.click(within(d).getByRole("button", { name: "Upload document" }));
  return user;
}

const dupDialog = (name: string) => screen.findByRole("dialog", { name });
const NAME_TITLE = "A file named HR_Leave_Policy.pdf already exists";
const field = () => screen.getByLabelText("New file name") as HTMLInputElement;
const choose = (user: User, label: string) =>
  user.click(screen.getByRole("radio", { name: label }));
const cont = (user: User) =>
  user.click(screen.getByRole("button", { name: "Continue" }));
const noDialogs = () =>
  waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

describe("AdminDocumentsPage duplicate dialog", () => {
  it("P1 AC-2.5-03 identical 409 shows only Cancel; Cancel stores nothing", async () => {
    const s = setup([identicalFn]);
    const user = await start(s);
    const d = await dupDialog("This exact file is already uploaded");
    expect(
      screen.queryByRole("dialog", { name: "Upload document" }),
    ).toBeNull();
    const buttons = within(d).getAllByRole("button");
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveTextContent("Cancel");
    expect(within(d).queryByRole("alert")).toBeNull();
    await user.click(buttons[0]);
    await noDialogs();
    expect(s.postCalls()).toHaveLength(1);
    expect(s.getCalls()).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Upload" })).toHaveFocus();
  });

  it("P2 AC-2.5-03 name 409 shows three options", async () => {
    const s = setup([nameFn()]);
    await start(s);
    const d = await dupDialog(NAME_TITLE);
    expect(
      within(d).getByRole("radio", { name: "Replace" }),
    ).toBeInTheDocument();
    expect(
      within(d).getByRole("radio", { name: "Keep both" }),
    ).toBeInTheDocument();
    expect(
      within(d).getByRole("button", { name: "Cancel" }),
    ).toBeInTheDocument();
    expect(
      within(d).getByRole("button", { name: "Continue" }),
    ).toBeInTheDocument();
    expect(within(d).queryByRole("alert")).toBeNull();
  });

  it("P3 AC-2.5-03 / FR-2.5-04 Keep both sends the new name", async () => {
    const s = setup([nameFn(), created]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await choose(user, "Keep both");
    await user.clear(field());
    await user.type(field(), "HR_Leave_Policy_2026.pdf");
    await cont(user);
    await noDialogs();
    const posts = s.postCalls();
    expect(posts).toHaveLength(2);
    expect(posts[1][0]).toBe("/admin/documents");
    expect(fd(posts[0]).has("on_conflict")).toBe(false);
    const f = fd(posts[1]);
    expect(f.get("on_conflict")).toBe("keep_both");
    expect(f.get("new_filename")).toBe("HR_Leave_Policy_2026.pdf");
    expect((f.get("file") as File).name).toBe("HR_Leave_Policy.pdf");
    expect(f.get("category")).toBe("HR");
    expect(f.get("effective_date")).toBe("2026-12-01");
    await waitFor(() => expect(s.getCalls()).toHaveLength(2));
  });

  it("P4 FR-2.5-04 Replace re-sends with on_conflict=replace", async () => {
    const s = setup([nameFn(), created]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await choose(user, "Replace");
    await cont(user);
    await noDialogs();
    const f = fd(s.postCalls()[1]);
    expect(f.get("on_conflict")).toBe("replace");
    expect(f.has("new_filename")).toBe(false);
    expect((f.get("file") as File).name).toBe("HR_Leave_Policy.pdf");
    expect(f.get("category")).toBe("HR");
    expect(f.get("effective_date")).toBe("2026-12-01");
  });

  it("P5 Edge: Keep-both name edited to an existing name gives a new suggestion", async () => {
    const s = setup([
      nameFn(),
      nameFn({
        existing: doc({ filename: "Taken.pdf" }),
        allowed_actions: ["keep_both", "cancel"],
        suggested_filename: "Taken (2).pdf",
      }),
      created,
    ]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await choose(user, "Keep both");
    await user.clear(field());
    await user.type(field(), "Taken.pdf");
    await cont(user);
    await dupDialog("A file named Taken.pdf already exists");
    expect(screen.queryByRole("radio", { name: "Replace" })).toBeNull();
    expect(field()).toHaveValue("Taken (2).pdf");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A file with this name already exists.",
    );
    await cont(user);
    await noDialogs();
    const posts = s.postCalls();
    expect(posts).toHaveLength(3);
    expect(fd(posts[2]).get("new_filename")).toBe("Taken (2).pdf");
  });

  it("P6 FS-2.4 row: Replace refused while in flight shows only the allowed actions", async () => {
    const s = setup([
      nameFn(),
      nameFn(
        { allowed_actions: ["keep_both", "cancel"] },
        "A new version of this file is still processing.",
      ),
    ]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await choose(user, "Replace");
    await cont(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A new version of this file is still processing.",
    );
    expect(screen.queryByRole("radio", { name: "Replace" })).toBeNull();
    expect(screen.getByRole("radio", { name: "Keep both" })).toBeChecked();
    expect(field()).toHaveValue("HR_Leave_Policy (2).pdf");
    expect(s.postCalls()).toHaveLength(2);
  });

  it("P7 NFR-2.5-01 busy re-send", async () => {
    let release: (v: unknown) => void = () => undefined;
    const held = new Promise((r) => {
      release = r;
    });
    const s = setup([nameFn(), () => held]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await choose(user, "Keep both");
    await cont(user);
    const btn = await screen.findByRole("button", { name: "Uploading…" });
    expect(btn).toBeDisabled();
    await user.keyboard("{Escape}");
    await user.click(btn);
    expect(
      screen.getByRole("dialog", { name: NAME_TITLE }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    expect(s.postCalls()).toHaveLength(2);
    await act(async () => {
      release(CREATED);
    });
    await noDialogs();
    expect(s.postCalls()).toHaveLength(2);
  });

  it("P8 Error row Network or 5xx during the re-send keeps the choice and name", async () => {
    const unavailable =
      "The assistant is temporarily unavailable, please try again.";
    const a = setup([
      nameFn(),
      () => {
        throw new ApiError(503, "upstream_unavailable", unavailable);
      },
      created,
    ]);
    const user = await start(a);
    await dupDialog(NAME_TITLE);
    await choose(user, "Keep both");
    await user.clear(field());
    await user.type(field(), "X.pdf");
    await cont(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(unavailable);
    expect(screen.getByRole("radio", { name: "Keep both" })).toBeChecked();
    expect(field()).toHaveValue("X.pdf");
    expect(a.getCalls()).toHaveLength(1);
    await cont(user);
    await noDialogs();
    expect(fd(a.postCalls()[2]).get("new_filename")).toBe("X.pdf");
  });

  it("P8 (b) a network failure reads with a next step", async () => {
    const b = setup([
      nameFn(),
      () => {
        throw new ApiError(0, "network_error", "Can't reach the server.");
      },
    ]);
    const user = await start(b);
    await dupDialog(NAME_TITLE);
    await choose(user, "Replace");
    await cont(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(NETWORK_MESSAGE);
  });

  it("P9 Edge: admin session expires during the re-send", async () => {
    const s = setup([
      nameFn(),
      () => {
        throw new ApiError(
          403,
          "admin_session_required",
          "Unlock Admin Mode to continue.",
        );
      },
      created,
    ]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await choose(user, "Keep both");
    await user.clear(field());
    await user.type(field(), "Y.pdf");
    await cont(user);
    await waitFor(() => expect(s.postCalls()).toHaveLength(2));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled(),
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("radio", { name: "Keep both" })).toBeChecked();
    expect(field()).toHaveValue("Y.pdf");
    await cont(user);
    await noDialogs();
    const f = fd(s.postCalls()[2]);
    expect(f.get("on_conflict")).toBe("keep_both");
    expect(f.get("new_filename")).toBe("Y.pdf");
  });

  it("P10 a plain 409 conflict on the re-send shows its sentence; Cancel closes everything", async () => {
    const msg = "No file with this name exists any more. Upload it again.";
    const s = setup([
      nameFn(),
      () => {
        throw new ApiError(409, "conflict", msg);
      },
    ]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await choose(user, "Replace");
    await cont(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(msg);
    expect(
      screen.getByRole("dialog", { name: NAME_TITLE }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await noDialogs();
  });

  it("P11 a malformed duplicate 409 falls back to the form error", async () => {
    const s = setup([
      () => {
        throw new ApiError(
          409,
          "duplicate_name",
          "A file with this name already exists.",
          null,
          {},
        );
      },
    ]);
    await start(s);
    const d = await screen.findByRole("dialog", { name: "Upload document" });
    expect(await within(d).findByRole("alert")).toHaveTextContent(
      "A file with this name already exists.",
    );
    expect(screen.queryByRole("dialog", { name: NAME_TITLE })).toBeNull();
    expect(
      within(d).getByRole("combobox", { name: "Category" }),
    ).toHaveTextContent("HR");
  });

  it("P-WR01 a rejected Keep-both name shows the field sentence", async () => {
    const sentence = "Filename must be at most 255 characters.";
    const s = setup([
      nameFn(),
      () => {
        throw new ApiError(
          422,
          "validation_error",
          "Some fields are missing or invalid.",
          null,
          {
            fields: [{ field: "new_filename", message: sentence }],
          },
        );
      },
    ]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await choose(user, "Keep both");
    await user.clear(field());
    await user.type(field(), "Z.pdf");
    await cont(user);
    expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
    expect(
      screen.queryByText("Some fields are missing or invalid."),
    ).toBeNull();
  });

  it("P-WR01 (b) other 422 fields do not show the name sentence", async () => {
    const sentence = "Filename must be at most 255 characters.";
    const s = setup([
      nameFn(),
      () => {
        throw new ApiError(
          422,
          "validation_error",
          "Some fields are missing or invalid.",
          null,
          {
            fields: [{ field: "file", message: sentence }],
          },
        );
      },
    ]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await choose(user, "Keep both");
    await user.clear(field());
    await user.type(field(), "Z.pdf");
    await cont(user);
    expect(await screen.findByRole("alert")).not.toHaveTextContent(sentence);
  });

  it("P12 Cancel on the name dialog stores nothing and the next upload starts fresh", async () => {
    const s = setup([nameFn()]);
    const user = await start(s);
    await dupDialog(NAME_TITLE);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await noDialogs();
    expect(s.postCalls()).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Upload" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Upload" }));
    const d = uploadDialog();
    expect(
      within(d).getByRole("combobox", { name: "Category" }),
    ).toHaveTextContent("Select a category");
    expect(within(d).queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("dialog", { name: NAME_TITLE })).toBeNull();
  });
});
