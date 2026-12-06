import { describe, expect, it } from "vitest";
import { ApiError, GENERIC_ERROR_MESSAGE } from "@/api/errors";
import type { DocumentListOut, DocumentOut } from "@/api/types";
import {
  actionErrorMessage,
  adminDocumentsPollInterval,
  hasInProgress,
  updatingToVersion,
} from "./adminDocuments";

function doc(over: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id: crypto.randomUUID(),
    filename: "Policy.pdf",
    scope: "kb",
    status: "ready",
    error_message: null,
    category: "HR",
    effective_date: null,
    version: 1,
    page_count: 1,
    uploaded_by_email: "a@example.com",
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

describe("adminDocuments helpers", () => {
  it("L1 FR-2.5-06 hasInProgress is true only for pending or processing rows", () => {
    expect(hasInProgress([doc({ status: "pending" })])).toBe(true);
    expect(hasInProgress([doc(), doc({ status: "processing" })])).toBe(true);
    expect(hasInProgress([])).toBe(false);
    expect(hasInProgress(undefined)).toBe(false);
    expect(hasInProgress([doc(), doc({ status: "failed" })])).toBe(false);
  });

  it("L2 FR-2.5-06 / AC-2.5-04 / NFR-2.5-02 the poll interval is 2000 only while a row is in progress", () => {
    const busy = list([doc({ status: "processing" })]);
    expect(adminDocumentsPollInterval(busy, false)).toBe(2000);
    expect(adminDocumentsPollInterval(undefined, false)).toBe(false);
    expect(
      adminDocumentsPollInterval(
        list([doc(), doc({ status: "failed" })]),
        false,
      ),
    ).toBe(false);
    expect(adminDocumentsPollInterval(list([]), false)).toBe(false);
    expect(adminDocumentsPollInterval(busy, true)).toBe(false);
  });

  it("L3 Behaviour 4 updatingToVersion finds a newer in-flight version of the same file", () => {
    const v1 = doc({ version: 1 });
    expect(
      updatingToVersion(v1, [doc({ version: 2, status: "pending" }), v1]),
    ).toBe(2);
    expect(
      updatingToVersion(v1, [doc({ version: 2, status: "processing" }), v1]),
    ).toBe(2);
    expect(
      updatingToVersion(v1, [doc({ version: 2, status: "ready" }), v1]),
    ).toBeNull();
    expect(
      updatingToVersion(v1, [doc({ version: 2, status: "failed" }), v1]),
    ).toBeNull();
    expect(
      updatingToVersion(v1, [
        doc({ version: 2, status: "pending", filename: "Policy (2).pdf" }),
        v1,
      ]),
    ).toBeNull();
    const inflight = doc({ version: 2, status: "pending" });
    expect(updatingToVersion(inflight, [inflight, v1])).toBeNull();
    const v3 = doc({ version: 3 });
    expect(
      updatingToVersion(v3, [doc({ version: 2, status: "pending" }), v3]),
    ).toBeNull();
    const failed1 = doc({ version: 1, status: "failed" });
    expect(
      updatingToVersion(failed1, [
        doc({ version: 2, status: "processing" }),
        failed1,
      ]),
    ).toBe(2);
  });

  it("L4 NFR-2.5-01 actionErrorMessage gives one plain sentence or null", () => {
    expect(
      actionErrorMessage(
        new ApiError(0, "network_error", "Can't reach the server."),
      ),
    ).toBe("Can't reach the server. Check your connection and try again.");
    expect(
      actionErrorMessage(
        new ApiError(403, "admin_session_required", "Unlock."),
      ),
    ).toBeNull();
    const msg = "The assistant is temporarily unavailable, please try again.";
    expect(
      actionErrorMessage(new ApiError(503, "upstream_unavailable", msg)),
    ).toBe(msg);
    expect(actionErrorMessage(new Error("boom"))).toBe(GENERIC_ERROR_MESSAGE);
  });
});
