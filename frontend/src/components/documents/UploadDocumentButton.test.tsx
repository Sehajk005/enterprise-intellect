import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { ApiError } from "@/api/errors";
import {
  chatSummary,
  documentOut,
  duplicateError,
  fileOf,
  path,
  renderMyDocs,
  sidebarInput,
  type Handler,
} from "@/test/myDocsShell";

const UNSUPPORTED = "Only PDF, DOCX and TXT files up to 10 MB are supported.";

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

/** Handler: list is empty; POST outcomes come from the queue in order. */
function withPosts(outcomes: unknown[]): Handler {
  let i = 0;
  return (p, init) => {
    if (p === "/documents" && init?.method === "POST") {
      const o = outcomes[Math.min(i, outcomes.length - 1)];
      i += 1;
      if (o instanceof Error) throw o;
      return o;
    }
    if (p === "/chats?mode=upload") return [chatSummary("c-new", "pending")];
    return [];
  };
}

describe("UploadDocumentButton", () => {
  it("12 AC-4.4-01 an upload opens the new document chat", async () => {
    const { user, posts, listGets } = renderMyDocs(
      withPosts([documentOut("c-new")]),
    );
    await waitFor(() => expect(listGets()).toBe(1));
    await user.upload(sidebarInput(), fileOf("Policy.pdf"));
    await waitFor(() => expect(path()).toBe("/documents/c-new"));
    expect(posts()).toHaveLength(1);
    await waitFor(() => expect(listGets()).toBe(2));
  });

  it("13 FR-4.4-01 client-side checks", async () => {
    const { user, posts } = renderMyDocs(withPosts([documentOut("c-new")]));
    for (const f of [
      fileOf("image.png", 1024, "image/png"),
      fileOf("big.pdf", 11 * 1024 * 1024),
      fileOf("empty.txt", 0, "text/plain"),
    ]) {
      await user.upload(sidebarInput(), f);
      expect(await screen.findByRole("alert")).toHaveTextContent(UNSUPPORTED);
    }
    expect(posts()).toHaveLength(0);
    await user.upload(sidebarInput(), fileOf("ok.pdf"));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("14 AC-4.4-01 same name shows the duplicate dialog; Replace re-sends", async () => {
    const { user, posts, lastForm } = renderMyDocs(
      withPosts([duplicateError("duplicate_name"), documentOut("c-old")]),
    );
    await user.upload(sidebarInput(), fileOf("Policy.pdf"));
    expect(
      await screen.findByRole("dialog", {
        name: "A file named Policy.pdf already exists",
      }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Replace" }));
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(path()).toBe("/documents/c-old"));
    expect(posts()).toHaveLength(2);
    expect(lastForm().get("on_conflict")).toBe("replace");
    expect(lastForm().has("new_filename")).toBe(false);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("15 duplicate Keep both", async () => {
    const { user, lastForm } = renderMyDocs(
      withPosts([duplicateError("duplicate_name"), documentOut("c-two")]),
    );
    await user.upload(sidebarInput(), fileOf("Policy.pdf"));
    await screen.findByRole("dialog");
    await user.click(screen.getByRole("radio", { name: "Keep both" }));
    expect(screen.getByLabelText("New file name")).toHaveValue(
      "Policy (2).pdf",
    );
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(path()).toBe("/documents/c-two"));
    expect(lastForm().get("on_conflict")).toBe("keep_both");
    expect(lastForm().get("new_filename")).toBe("Policy (2).pdf");
  });

  it("16 duplicate identical", async () => {
    const { user, posts } = renderMyDocs(
      withPosts([duplicateError("duplicate_identical")]),
    );
    await user.upload(sidebarInput(), fileOf("Policy.pdf"));
    const dialog = await screen.findByRole("dialog", {
      name: "This exact file is already uploaded",
    });
    expect(within(dialog).getAllByRole("button")).toHaveLength(1);
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(posts()).toHaveLength(1);
    expect(path()).toBe("/documents");
  });

  it("17 duplicate Cancel sends nothing and returns focus", async () => {
    const { user, posts } = renderMyDocs(
      withPosts([duplicateError("duplicate_name")]),
    );
    await user.upload(sidebarInput(), fileOf("Policy.pdf"));
    await screen.findByRole("dialog");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(posts()).toHaveLength(1);
    expect(path()).toBe("/documents");
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Upload document" }),
      ).toHaveFocus(),
    );
  });

  it("18 a refused re-send keeps the dialog open with the reason", async () => {
    const a = renderMyDocs(
      withPosts([
        duplicateError("duplicate_name"),
        duplicateError(
          "duplicate_identical",
          "Policy.pdf",
          "This file is already uploaded.",
        ),
      ]),
    );
    await a.user.upload(sidebarInput(), fileOf("Policy.pdf"));
    await screen.findByRole("dialog");
    await a.user.click(screen.getByRole("radio", { name: "Replace" }));
    await a.user.click(screen.getByRole("button", { name: "Continue" }));
    expect(
      await screen.findByRole("dialog", {
        name: "This exact file is already uploaded",
      }),
    ).toBeInTheDocument();
    expect(path()).toBe("/documents");
    a.unmount();

    const b = renderMyDocs(
      withPosts([
        duplicateError("duplicate_name"),
        new ApiError(422, "validation_error", "Invalid input.", null, {
          fields: [{ field: "new_filename", message: "Enter a file name." }],
        }),
      ]),
    );
    await b.user.upload(sidebarInput(), fileOf("Policy.pdf"));
    await screen.findByRole("dialog");
    await b.user.click(screen.getByRole("radio", { name: "Keep both" }));
    await b.user.click(screen.getByRole("button", { name: "Continue" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Enter a file name.",
    );
  });

  it("19 server and network errors on the first send", async () => {
    const cases: [ApiError, string][] = [
      [new ApiError(415, "unsupported_file", UNSUPPORTED), UNSUPPORTED],
      [
        new ApiError(0, "network_error", "Can't reach the server."),
        "Can't reach the server. Check your connection and try again.",
      ],
      [
        new ApiError(500, "internal_error", "Something broke."),
        "Something broke.",
      ],
    ];
    for (const [err, text] of cases) {
      const t = renderMyDocs(withPosts([err]));
      await t.user.upload(sidebarInput(), fileOf("Policy.pdf"));
      expect(await screen.findByRole("alert")).toHaveTextContent(text);
      expect(path()).toBe("/documents");
      t.unmount();
    }
  });

  it("20 busy state guards a double submit", async () => {
    const { user, posts } = renderMyDocs((p, init) => {
      if (p === "/documents" && init?.method === "POST")
        return new Promise(() => {});
      return [];
    });
    await user.upload(sidebarInput(), fileOf("Policy.pdf"));
    const btn = await screen.findByRole("button", { name: "Uploading…" });
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute("aria-busy", "true");
    await user.upload(sidebarInput(), fileOf("Other.pdf"));
    expect(posts()).toHaveLength(1);
  });
});
