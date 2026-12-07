import { describe, expect, it } from "vitest";
import { ApiError } from "@/api/errors";
import type { DocumentOut } from "@/api/types";
import { parseDuplicateConflict } from "./duplicates";

function doc(over: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id: "d1",
    filename: "HR_Leave_Policy.pdf",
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

const nameDetails = () => ({
  kind: "duplicate_name",
  existing: doc(),
  allowed_actions: ["replace", "keep_both", "cancel"],
  suggested_filename: "HR_Leave_Policy (2).pdf",
});
const identicalDetails = () => ({
  kind: "duplicate_identical",
  existing: doc(),
  allowed_actions: ["cancel"],
  suggested_filename: null,
});

describe("parseDuplicateConflict", () => {
  it("D1 FR-2.5-04 parses both 409 kinds", () => {
    const n = nameDetails();
    expect(
      parseDuplicateConflict(new ApiError(409, "duplicate_name", "m", null, n)),
    ).toEqual(n);
    const i = identicalDetails();
    const parsed = parseDuplicateConflict(
      new ApiError(409, "duplicate_identical", "m", null, i),
    );
    expect(parsed).toEqual(i);
    expect(parsed?.suggested_filename).toBeNull();
  });

  it("D2 rejects anything else", () => {
    const bad: unknown[] = [
      new Error("x"),
      new ApiError(409, "conflict", "m", null, nameDetails()),
      new ApiError(422, "duplicate_name", "m", null, nameDetails()),
      new ApiError(409, "duplicate_name", "m", null, {}),
      new ApiError(409, "duplicate_name", "m", null, {
        ...nameDetails(),
        existing: {},
      }),
      new ApiError(409, "duplicate_name", "m", null, {
        ...nameDetails(),
        allowed_actions: "replace",
      }),
      new ApiError(409, "duplicate_name", "m", null, {
        ...nameDetails(),
        kind: "duplicate_identical",
      }),
    ];
    for (const e of bad) expect(parseDuplicateConflict(e)).toBeNull();
  });

  it("D3 keeps only known actions", () => {
    const parsed = parseDuplicateConflict(
      new ApiError(409, "duplicate_name", "m", null, {
        ...nameDetails(),
        allowed_actions: ["keep_both", "bogus", "cancel"],
        suggested_filename: 5,
      }),
    );
    expect(parsed?.allowed_actions).toEqual(["keep_both", "cancel"]);
    expect(parsed?.suggested_filename).toBeNull();
  });
});
