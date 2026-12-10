import { apiClient, type ApiClient } from "./client";
import type { ChatMode, ChatSummary } from "./types";

/** The caller's chats of one mode, newest activity first (server order). */
export function listChats(
  mode: ChatMode,
  client: ApiClient = apiClient,
  signal?: AbortSignal,
): Promise<ChatSummary[]> {
  return client.request<ChatSummary[]>(`/chats?mode=${mode}`, {
    method: "GET",
    signal,
  });
}

/** Creates an empty Company Knowledge chat (201). */
export function createChat(
  client: ApiClient = apiClient,
): Promise<ChatSummary> {
  return client.request<ChatSummary>("/chats", {
    method: "POST",
    json: { mode: "kb" },
  });
}

export function renameChat(
  id: string,
  title: string,
  client: ApiClient = apiClient,
): Promise<ChatSummary> {
  return client.request<ChatSummary>(`/chats/${encodeURIComponent(id)}`, {
    method: "PATCH",
    json: { title },
  });
}

export function deleteChat(
  id: string,
  client: ApiClient = apiClient,
): Promise<void> {
  return client.request<void>(`/chats/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}
