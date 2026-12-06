import { apiClient, type ApiClient } from "./client";
import type {
  AdminDocumentFilters,
  AdminTokenOut,
  AdminUploadInput,
  DocumentListOut,
  DocumentOut,
  InviteIn,
  InviteOut,
  PasskeyIn,
} from "./types";

/** Creates a one-time invite code (returned once, never readable again). */
export function createInvite(
  expiresInDays: number,
  client: ApiClient = apiClient,
): Promise<InviteOut> {
  return client.request<InviteOut>("/admin/invites", {
    method: "POST",
    json: { expires_in_days: expiresInDays } satisfies InviteIn,
  });
}

/** Sets the admin passkey for the first time (201, empty body). */
export function setPasskey(
  passkey: string,
  client: ApiClient = apiClient,
): Promise<void> {
  return client.request<void>("/admin/passkey", {
    method: "POST",
    json: { passkey } satisfies PasskeyIn,
  });
}

/** Unlocks Admin Mode: returns the elevated token and its lifetime in seconds. */
export function unlockAdmin(
  passkey: string,
  client: ApiClient = apiClient,
): Promise<AdminTokenOut> {
  return client.request<AdminTokenOut>("/admin/unlock", {
    method: "POST",
    json: { passkey } satisfies PasskeyIn,
  });
}

/** KB upload (multipart). 202 gives the new pending document. */
export function uploadAdminDocument(
  input: AdminUploadInput,
  client: ApiClient = apiClient,
): Promise<DocumentOut> {
  const formData = new FormData();
  formData.append("file", input.file, input.filename ?? input.file.name);
  formData.append("category", input.category);
  if (input.effectiveDate)
    formData.append("effective_date", input.effectiveDate);
  if (input.onConflict) formData.append("on_conflict", input.onConflict);
  if (input.onConflict === "keep_both" && input.newFilename !== undefined) {
    formData.append("new_filename", input.newFilename);
  }
  return client.request<DocumentOut>("/admin/documents", {
    method: "POST",
    formData,
  });
}

/** Re-runs ingestion for a failed document (202, the document is pending again). */
export function retryAdminDocument(
  id: string,
  client: ApiClient = apiClient,
): Promise<DocumentOut> {
  return client.request<DocumentOut>(
    `/admin/documents/${encodeURIComponent(id)}/retry`,
    {
      method: "POST",
    },
  );
}

/** Deletes a document (204). A repeated call resumes a half-finished delete. */
export function deleteAdminDocument(
  id: string,
  client: ApiClient = apiClient,
): Promise<void> {
  return client.request<void>(`/admin/documents/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

export const ADMIN_DOCS_PAGE_SIZE = 20;

/** Lists the organization's knowledge-base documents (Admin Mode token is added by the client). */
export function listAdminDocuments(
  filters: AdminDocumentFilters,
  client: ApiClient = apiClient,
  signal?: AbortSignal,
): Promise<DocumentListOut> {
  const params = new URLSearchParams();
  const q = filters.q?.trim();
  if (q) params.set("q", q);
  if (filters.category) params.set("category", filters.category);
  if (filters.status) params.set("status", filters.status);
  params.set("page", String(filters.page));
  params.set("page_size", String(ADMIN_DOCS_PAGE_SIZE));
  return client.request<DocumentListOut>(
    `/admin/documents?${params.toString()}`,
    {
      method: "GET",
      signal,
    },
  );
}
