import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import {
  documentOut,
  duplicateError,
  fileOf,
  path,
  renderMyDocs,
  zoneInput,
  type Handler,
} from "@/test/myDocsShell";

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

const zone = () => screen.getByRole("region", { name: "Upload a document" });
const drop = (files: File[]) =>
  fireEvent.drop(zone(), { dataTransfer: { files } });

const okHandler =
  (chatId: string): Handler =>
  (p, init) =>
    p === "/documents" && init?.method === "POST" ? documentOut(chatId) : [];

describe("UploadDropzone", () => {
  it("22 Edge empty state", async () => {
    renderMyDocs(() => []);
    expect(
      screen.getByRole("heading", { name: "My Documents" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Upload a PDF, Word or text file to chat with it."),
    ).toBeInTheDocument();
    const z = within(zone());
    expect(
      z.getByText(/Drop a PDF, Word or text file here, or/),
    ).toBeInTheDocument();
    expect(z.getByRole("button", { name: "Browse" })).toBeInTheDocument();
    expect(z.getByText("PDF, DOCX or TXT, up to 10 MB.")).toBeInTheDocument();
  });

  it("23 AC-4.4-01 dropping a file opens the new chat", async () => {
    renderMyDocs(okHandler("c1"));
    drop([fileOf("Policy.docx")]);
    await waitFor(() => expect(path()).toBe("/documents/c1"));
  });

  it("24 drag-over state", () => {
    renderMyDocs(() => []);
    fireEvent.dragOver(zone());
    expect(zone()).toHaveAttribute("data-drag-over");
    fireEvent.dragLeave(zone());
    expect(zone()).not.toHaveAttribute("data-drag-over");
    fireEvent.dragOver(zone());
    drop([fileOf("a.pdf")]);
    expect(zone()).not.toHaveAttribute("data-drag-over");
  });

  it("25 drop checks and single file", async () => {
    const { posts, lastForm } = renderMyDocs(okHandler("c1"));
    drop([fileOf("notes.png", 10, "image/png")]);
    expect(await within(zone()).findByRole("alert")).toHaveTextContent(
      "Only PDF, DOCX and TXT files up to 10 MB are supported.",
    );
    expect(posts()).toHaveLength(0);
    drop([fileOf("first.pdf"), fileOf("second.pdf")]);
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect((lastForm().get("file") as File).name).toBe("first.pdf");
  });

  it("26 Browse uses the same flow including the duplicate dialog", async () => {
    const { user } = renderMyDocs((p, init) => {
      if (p === "/documents" && init?.method === "POST")
        throw duplicateError("duplicate_name", "Report.pdf");
      return [];
    });
    await user.upload(zoneInput(), fileOf("Report.pdf"));
    expect(
      await screen.findByRole("dialog", {
        name: "A file named Report.pdf already exists",
      }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() =>
      expect(
        within(zone()).getByRole("button", { name: "Browse" }),
      ).toHaveFocus(),
    );
  });
});
