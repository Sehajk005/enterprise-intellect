import { apiClient, type ApiClient } from "./client";
import type {
  DocumentDetailOut,
  DocumentOut,
  KeyPointsOut,
  PersonalUploadInput,
  SummaryOut,
} from "./types";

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
): Promise<DocumentDetailOut> {
  return client.request<DocumentDetailOut>(docPath(id), {
    method: "GET",
    signal,
  });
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

/** Generates (or fetches the cached) summary; regenerate=true forces a new one. */
export function generateSummary(
  id: string,
  regenerate: boolean,
  client: ApiClient = apiClient,
): Promise<SummaryOut> {
  return client.request<SummaryOut>(`${docPath(id)}/summary`, {
    method: "POST",
    json: { regenerate },
  });
}

/** Generates (or fetches the cached) key points; regenerate=true forces new ones. */
export function generateKeyPoints(
  id: string,
  regenerate: boolean,
  client: ApiClient = apiClient,
): Promise<KeyPointsOut> {
  return client.request<KeyPointsOut>(`${docPath(id)}/key-points`, {
    method: "POST",
    json: { regenerate },
  });
}
