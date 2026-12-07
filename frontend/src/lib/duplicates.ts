import { isApiError } from "@/api/errors";
import type { DuplicateAction, DuplicateConflict } from "@/api/types";

const KNOWN_ACTIONS: readonly string[] = ["replace", "keep_both", "cancel"];

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** The 409 duplicate details, or null when `err` is not a well-formed duplicate conflict. */
export function parseDuplicateConflict(err: unknown): DuplicateConflict | null {
  if (!isApiError(err) || err.status !== 409) return null;
  if (err.code !== "duplicate_name" && err.code !== "duplicate_identical") {
    return null;
  }
  const d = err.details;
  if (d.kind !== err.code) return null;
  if (!isRecord(d.existing) || typeof d.existing.filename !== "string")
    return null;
  if (!Array.isArray(d.allowed_actions)) return null;
  const allowed = d.allowed_actions.filter(
    (a): a is DuplicateAction =>
      typeof a === "string" && KNOWN_ACTIONS.includes(a),
  );
  return {
    kind: err.code,
    existing: d.existing as unknown as DuplicateConflict["existing"],
    allowed_actions: allowed,
    suggested_filename:
      typeof d.suggested_filename === "string" ? d.suggested_filename : null,
  };
}
