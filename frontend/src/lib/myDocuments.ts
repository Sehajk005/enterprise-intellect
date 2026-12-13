import { GENERIC_ERROR_MESSAGE, isApiError } from "@/api/errors";
import type {
  ChatSummary,
  DocumentOut,
  DocumentStatus,
  KeyPoint,
} from "@/api/types";
import { NETWORK_NEXT_STEP_MESSAGE } from "./adminDocuments";
import { DOCUMENT_COMPOSER_PLACEHOLDER } from "./chatMessages";

export const MY_DOCUMENTS_TITLE = "My Documents";
export const EMPTY_DOCUMENTS_MESSAGE =
  "Upload a PDF, Word or text file to chat with it.";
export const DROP_ZONE_TEXT = "Drop a PDF, Word or text file here, or";
export const BROWSE_LABEL = "Browse";
export const UPLOAD_DOCUMENT_LABEL = "Upload document";
export const UPLOADING_LABEL = "Uploading…";
export const FILE_INPUT_LABEL = "Choose a file to upload";
export const DOCUMENT_CHATS_POLL_MS = 2000;
export const PREPARING_DOCUMENT_MESSAGE = "Preparing your document…";
export const DOCUMENT_FAILED_MESSAGE = "This document failed to process.";
export const NO_TEXT_LAYER_MESSAGE =
  "This PDF has no readable text. Scanned PDFs aren't supported yet.";
export const GENERATE_SUMMARY_LABEL = "Generate Summary";
export const GENERATE_KEY_POINTS_LABEL = "Generate Key Points";
export const GENERATED_FROM_DOCUMENT_MESSAGE =
  "Generated from this document only";
export const REGENERATE_LABEL = "Regenerate";
export const SUMMARISING_LABEL = "Summarising…";
export const SUMMARY_TAB_LABEL = "Summary";
export const KEY_POINTS_TAB_LABEL = "Key points";
export const RESULTS_LABEL = "Results";
export const RETRY_DOCUMENT_LABEL = "Retry";
export const DELETE_DOCUMENT_LABEL = "Delete";
export const DOCUMENT_PANEL_LABEL = "Document";
export const LOADING_DOCUMENT_MESSAGE = "Loading document…";
export const DOCUMENT_DELETED_MESSAGE = "Document deleted";
export const DELETE_DOCUMENT_MENU_LABEL = "Delete document";
export const DOCUMENT_ACTIONS_LABEL = "Document actions";

export type ChatDocumentStatus = DocumentStatus | "deleted";

export const CHAT_STATUS_LABELS: Record<ChatDocumentStatus, string> = {
  pending: "Pending",
  processing: "Processing",
  ready: "Ready",
  failed: "Failed",
  deleted: DOCUMENT_DELETED_MESSAGE,
};

const KNOWN: readonly string[] = ["pending", "processing", "ready", "failed"];

export function chatDocumentStatus(status: string | null): ChatDocumentStatus {
  return status !== null && KNOWN.includes(status)
    ? (status as DocumentStatus)
    : "deleted";
}

/** True while the document is still being prepared (pending or processing). */
export function isInProgress(status: string | null | undefined): boolean {
  return status === "pending" || status === "processing";
}

/** Poll every 2 s while any document is pending or processing; stop otherwise or after a failed fetch. */
export function documentChatsPollInterval(
  data: readonly ChatSummary[] | undefined,
  failed: boolean,
): number | false {
  if (failed || data === undefined) return false;
  return data.some((c) => isInProgress(c.document_status))
    ? DOCUMENT_CHATS_POLL_MS
    : false;
}

function newFilenameFieldMessage(
  details: Record<string, unknown>,
): string | null {
  if (!Array.isArray(details.fields)) return null;
  for (const entry of details.fields as unknown[]) {
    if (typeof entry !== "object" || entry === null) continue;
    const { field, message } = entry as { field?: unknown; message?: unknown };
    if (field === "new_filename" && typeof message === "string") return message;
  }
  return null;
}

export function uploadErrorMessage(err: unknown): string {
  if (!isApiError(err)) return GENERIC_ERROR_MESSAGE;
  if (err.code === "network_error") return NETWORK_NEXT_STEP_MESSAGE;
  if (err.code === "validation_error") {
    return newFilenameFieldMessage(err.details) ?? err.message;
  }
  return err.message;
}

/** Poll a document every 2 s while pending or processing; stop when settled or after a failed fetch. */
export function documentPollInterval(
  doc: DocumentOut | undefined,
  failed: boolean,
): number | false {
  if (failed || doc === undefined) return false;
  return isInProgress(doc.status) ? DOCUMENT_CHATS_POLL_MS : false;
}

/** The composer lock text for a document status; null leaves the composer enabled. */
export function documentInputLock(
  status: ChatDocumentStatus | null,
): string | null {
  if (status === "ready") return null;
  if (status === null || isInProgress(status))
    return PREPARING_DOCUMENT_MESSAGE;
  if (status === "deleted") return DOCUMENT_DELETED_MESSAGE;
  return DOCUMENT_COMPOSER_PLACEHOLDER;
}

/** The panel menu offers Delete for ready and failed documents only (App Flows §7). */
export function canDeleteFromMenu(status: DocumentStatus): boolean {
  return status === "ready" || status === "failed";
}

export interface FailureView {
  title: string;
  reason: string | null;
  canRetry: boolean;
}

/** Title, reason and whether Retry is offered for a failed document's stored message. */
export function failureView(errorMessage: string | null): FailureView {
  const text = errorMessage?.trim() ?? "";
  if (text === NO_TEXT_LAYER_MESSAGE) {
    return { title: NO_TEXT_LAYER_MESSAGE, reason: null, canRetry: false };
  }
  if (text.startsWith(DOCUMENT_FAILED_MESSAGE)) {
    const rest = text.slice(DOCUMENT_FAILED_MESSAGE.length).trim();
    return {
      title: DOCUMENT_FAILED_MESSAGE,
      reason: rest === "" ? null : rest,
      canRetry: true,
    };
  }
  return {
    title: DOCUMENT_FAILED_MESSAGE,
    reason: text === "" ? null : text,
    canRetry: true,
  };
}

/** Shortens a long file name in the middle, keeping the extension visible. */
export function truncateMiddle(name: string, max = 36): string {
  if (name.length <= max) return name;
  const dot = name.lastIndexOf(".");
  const extLen = dot !== -1 && name.length - dot <= 8 ? name.length - dot : 0;
  const tail = name.slice(name.length - (extLen > 0 ? extLen + 5 : 8));
  const head = name.slice(0, max - 1 - tail.length);
  return `${head}…${tail}`;
}

/** The chip text for a key point: "p. N", the section, both, or null when neither is known. */
export function keyPointRefLabel(p: KeyPoint): string | null {
  const section = p.section?.trim() ?? "";
  const parts = [
    ...(p.page !== null ? [`p. ${p.page}`] : []),
    ...(section !== "" ? [section] : []),
  ];
  return parts.length === 0 ? null : parts.join(" · ");
}

/** How a failed generate call is shown: too long is a neutral note, everything else an error. */
export function generationErrorView(err: unknown): {
  text: string;
  tone: "note" | "error";
} {
  if (isApiError(err) && err.code === "document_too_long") {
    return { text: err.message, tone: "note" };
  }
  return { text: uploadErrorMessage(err), tone: "error" };
}
