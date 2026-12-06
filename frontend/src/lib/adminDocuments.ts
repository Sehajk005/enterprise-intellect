import {
  GENERIC_ERROR_MESSAGE,
  SERVER_UNREACHABLE_MESSAGE,
  isApiError,
} from "@/api/errors";
import type {
  AdminDocumentFilters,
  DocumentListOut,
  DocumentOut,
  DocumentStatus,
  KbCategory,
} from "@/api/types";

/** Fixed list (feature spec Constraints); matches the backend KbCategory. */
export const KB_CATEGORIES: readonly KbCategory[] = [
  "HR",
  "IT",
  "Finance",
  "Legal",
  "General",
];

export const STATUS_LABELS: Record<DocumentStatus, string> = {
  pending: "Pending",
  processing: "Processing",
  ready: "Ready",
  failed: "Failed",
};

export const DOCUMENT_STATUSES: readonly DocumentStatus[] = [
  "pending",
  "processing",
  "ready",
  "failed",
];

export const EMPTY_LIST_MESSAGE = "No documents yet";
export const NO_MATCH_MESSAGE = "No documents match";
export const CLEAR_FILTERS_LABEL = "Clear filters";
export const LOADING_MESSAGE = "Loading documents…";
export const SEARCH_DEBOUNCE_MS = 300;

const dateFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
});

/** "1 Dec 2026" */
export function formatUploadDate(iso: string): string {
  return dateFormat.format(new Date(iso));
}

/** The sentence to show for a failed list load. null: show nothing (the passkey dialog handles it). */
export function adminDocumentsErrorMessage(e: unknown): string | null {
  if (isApiError(e)) {
    if (e.status === 403 && e.code === "admin_session_required") return null;
    return e.message;
  }
  return GENERIC_ERROR_MESSAGE;
}

export const ADMIN_DOCS_POLL_MS = 2000;

const IN_PROGRESS: readonly DocumentStatus[] = ["pending", "processing"];
const isInProgress = (d: DocumentOut) => IN_PROGRESS.includes(d.status);

export function hasInProgress(
  items: readonly DocumentOut[] | undefined,
): boolean {
  return items?.some(isInProgress) ?? false;
}

/** 2000 while any listed row is pending/processing and the last fetch did not fail; else false. */
export function adminDocumentsPollInterval(
  data: DocumentListOut | undefined,
  failed: boolean,
): number | false {
  if (failed) return false;
  return hasInProgress(data?.items) ? ADMIN_DOCS_POLL_MS : false;
}

/** The in-flight version replacing `doc` (same filename, higher version), or null. */
export function updatingToVersion(
  doc: DocumentOut,
  items: readonly DocumentOut[],
): number | null {
  if (isInProgress(doc)) return null;
  let best: number | null = null;
  for (const o of items) {
    if (
      o.filename !== doc.filename ||
      o.version <= doc.version ||
      !isInProgress(o)
    )
      continue;
    if (best === null || o.version > best) best = o.version;
  }
  return best;
}

export const updatingLabel = (v: number) => `Updating to v${v}`;

export const NETWORK_NEXT_STEP_MESSAGE = `${SERVER_UNREACHABLE_MESSAGE} Check your connection and try again.`;

/** null: show nothing inline (a 403 reopens the passkey dialog). */
export function actionErrorMessage(err: unknown): string | null {
  if (isApiError(err) && err.code === "network_error")
    return NETWORK_NEXT_STEP_MESSAGE;
  return adminDocumentsErrorMessage(err);
}

export const DELETE_CONFIRM_DESCRIPTION = "This can't be undone.";
export const deleteConfirmTitle = (filename: string) => `Delete ${filename}?`;

export function hasActiveFilters(
  f: Pick<AdminDocumentFilters, "q" | "category" | "status">,
): boolean {
  return Boolean(f.q?.trim() || f.category || f.status);
}
