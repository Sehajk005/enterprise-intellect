import { apiClient, type ApiClient } from "./client";
import type { DocumentOut, PersonalUploadInput } from "./types";

/** Uploads a personal document (202; the response carries the new chat_id). */
export function uploadPersonalDocument(
  input: PersonalUploadInput,
  client: ApiClient = apiClient,
): Promise<DocumentOut> {
  const formData = new FormData();
  formData.append("file", input.file, input.file.name);
  if (input.onConflict) formData.append("on_conflict", input.onConflict);
  if (input.onConflict === "keep_both" && input.newFilename !== undefined) {
    formData.append("new_filename", input.newFilename);
  }
  return client.request<DocumentOut>("/documents", {
    method: "POST",
    formData,
  });
}

const docPath = (id: string) => `/documents/${encodeURIComponent(id)}`;

/** The caller's own personal document (status, file name, failure reason). */
export function getPersonalDocument(
  id: string,
  client: ApiClient = apiClient,
  signal?: AbortSignal,
): Promise<DocumentOut> {
  return client.request<DocumentOut>(docPath(id), { method: "GET", signal });
}

/** Retries a failed personal document (202; the response is the pending document). */
export function retryPersonalDocument(
  id: string,
  client: ApiClient = apiClient,
): Promise<DocumentOut> {
  return client.request<DocumentOut>(`${docPath(id)}/retry`, {
    method: "POST",
  });
}

/** Deletes a personal document (204). */
export function deletePersonalDocument(
  id: string,
  client: ApiClient = apiClient,
): Promise<void> {
  return client.request<void>(docPath(id), { method: "DELETE" });
}
