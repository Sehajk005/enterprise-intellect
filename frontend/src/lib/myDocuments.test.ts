import { describe, expect, it } from "vitest";
import { ApiError, GENERIC_ERROR_MESSAGE } from "@/api/errors";
import type { ChatSummary, DocumentOut } from "@/api/types";
import {
  CHAT_STATUS_LABELS,
  canDeleteFromMenu,
  chatDocumentStatus,
  DOCUMENT_DELETED_MESSAGE,
  documentChatsPollInterval,
  documentInputLock,
  documentPollInterval,
  failureView,
  generationErrorView,
  keyPointRefLabel,
  NO_TEXT_LAYER_MESSAGE,
  truncateMiddle,
  uploadErrorMessage,
} from "./myDocuments";

const chat = (s: string | null) =>
  ({ id: "x", document_status: s }) as unknown as ChatSummary;

describe("myDocuments", () => {
  it("1 chatDocumentStatus maps statuses (FR-4.4-01 status dots)", () => {
    for (const s of ["pending", "processing", "ready", "failed"]) {
      expect(chatDocumentStatus(s)).toBe(s);
    }
    for (const s of [null, "deleting", "superseded"]) {
      expect(chatDocumentStatus(s)).toBe("deleted");
    }
    expect(CHAT_STATUS_LABELS).toEqual({
      pending: "Pending",
      processing: "Processing",
      ready: "Ready",
      failed: "Failed",
      deleted: "Document deleted",
    });
  });

  it("2 documentChatsPollInterval (NFR-4.4-02)", () => {
    expect(
      documentChatsPollInterval([chat("ready"), chat("pending")], false),
    ).toBe(2000);
    expect(documentChatsPollInterval([chat("processing")], false)).toBe(2000);
    expect(
      documentChatsPollInterval(
        [chat("ready"), chat("failed"), chat(null)],
        false,
      ),
    ).toBe(false);
    expect(documentChatsPollInterval(undefined, false)).toBe(false);
    expect(documentChatsPollInterval([chat("pending")], true)).toBe(false);
  });

  it("3 uploadErrorMessage", () => {
    expect(uploadErrorMessage(new ApiError(0, "network_error", "x"))).toBe(
      "Can't reach the server. Check your connection and try again.",
    );
    const m = "Only PDF, DOCX and TXT files up to 10 MB are supported.";
    expect(uploadErrorMessage(new ApiError(415, "unsupported_file", m))).toBe(
      m,
    );
    expect(
      uploadErrorMessage(
        new ApiError(422, "validation_error", "Invalid.", null, {
          fields: [{ field: "new_filename", message: "Enter a file name." }],
        }),
      ),
    ).toBe("Enter a file name.");
    expect(uploadErrorMessage(new Error("boom"))).toBe(GENERIC_ERROR_MESSAGE);
  });
  it("t1 documentPollInterval (NFR-4.4-02)", () => {
    const doc = (status: string) => ({ status }) as unknown as DocumentOut;
    expect(documentPollInterval(doc("pending"), false)).toBe(2000);
    expect(documentPollInterval(doc("processing"), false)).toBe(2000);
    expect(documentPollInterval(doc("ready"), false)).toBe(false);
    expect(documentPollInterval(doc("failed"), false)).toBe(false);
    expect(documentPollInterval(undefined, false)).toBe(false);
    expect(documentPollInterval(doc("pending"), true)).toBe(false);
  });

  it("t2 documentInputLock (FR-4.4-02, FR-4.4-04)", () => {
    expect(documentInputLock("ready")).toBeNull();
    for (const s of ["pending", "processing", null] as const) {
      expect(documentInputLock(s)).toBe("Preparing your document…");
    }
    expect(documentInputLock("failed")).toBe("Ask about this document…");
    expect(documentInputLock("deleted")).toBe("Document deleted");
    expect(DOCUMENT_DELETED_MESSAGE).toBe("Document deleted");
    expect(CHAT_STATUS_LABELS.deleted).toBe(DOCUMENT_DELETED_MESSAGE);
  });

  it("canDeleteFromMenu (App Flows §7)", () => {
    expect(canDeleteFromMenu("ready")).toBe(true);
    expect(canDeleteFromMenu("failed")).toBe(true);
    expect(canDeleteFromMenu("pending")).toBe(false);
    expect(canDeleteFromMenu("processing")).toBe(false);
  });

  it("t3 failureView (Scanned PDF / Other failure rows)", () => {
    expect(failureView(NO_TEXT_LAYER_MESSAGE)).toEqual({
      title: NO_TEXT_LAYER_MESSAGE,
      reason: null,
      canRetry: false,
    });
    expect(
      failureView(
        "This document failed to process. The file couldn't be read.",
      ),
    ).toEqual({
      title: "This document failed to process.",
      reason: "The file couldn't be read.",
      canRetry: true,
    });
    expect(
      failureView("Processing was interrupted. Retry to try again."),
    ).toEqual({
      title: "This document failed to process.",
      reason: "Processing was interrupted. Retry to try again.",
      canRetry: true,
    });
    for (const blank of [null, "  "]) {
      expect(failureView(blank)).toEqual({
        title: "This document failed to process.",
        reason: null,
        canRetry: true,
      });
    }
  });

  it("t4 truncateMiddle keeps the extension", () => {
    expect(truncateMiddle("short_name_20_chars")).toBe("short_name_20_chars");
    const out = truncateMiddle(
      "Quarterly_Vendor_Contract_Final_Version_2026.pdf",
      36,
    );
    expect(out).toHaveLength(36);
    expect(out).toContain("…");
    expect(out.endsWith(".pdf")).toBe(true);
    expect(out.startsWith("Quarterly")).toBe(true);
  });

  it("t1 keyPointRefLabel (FR-4.4-03 page chips)", () => {
    expect(keyPointRefLabel({ point: "a", page: 4, section: null })).toBe(
      "p. 4",
    );
    expect(keyPointRefLabel({ point: "a", page: 4, section: "Leave" })).toBe(
      "p. 4 · Leave",
    );
    expect(keyPointRefLabel({ point: "a", page: null, section: "Intro" })).toBe(
      "Intro",
    );
    expect(keyPointRefLabel({ point: "a", page: null, section: "  " })).toBe(
      null,
    );
    expect(keyPointRefLabel({ point: "a", page: null, section: null })).toBe(
      null,
    );
  });

  it("t2 generationErrorView (error rows Too long / Upstream down)", () => {
    const TOO_LONG =
      "This document is too long to summarize in this version. You can still ask questions about it.";
    const DOWN = "The assistant is temporarily unavailable, please try again.";
    expect(
      generationErrorView(new ApiError(422, "document_too_long", TOO_LONG)),
    ).toEqual({
      text: TOO_LONG,
      tone: "note",
    });
    expect(
      generationErrorView(new ApiError(503, "upstream_unavailable", DOWN)),
    ).toEqual({
      text: DOWN,
      tone: "error",
    });
    expect(
      generationErrorView(new ApiError(0, "network_error", "offline")),
    ).toEqual({
      text: "Can't reach the server. Check your connection and try again.",
      tone: "error",
    });
    expect(generationErrorView(new Error("x"))).toEqual({
      text: GENERIC_ERROR_MESSAGE,
      tone: "error",
    });
  });
});
