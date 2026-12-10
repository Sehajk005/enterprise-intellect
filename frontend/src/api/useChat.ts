import { useQuery } from "@tanstack/react-query";
import { apiClient, type ApiClient } from "./client";
import { getChat } from "./messages";

export const chatKey = (id: string) => ["chat", id] as const;

export function useChat(id: string, client: ApiClient = apiClient) {
  return useQuery({
    queryKey: chatKey(id),
    queryFn: ({ signal }) => getChat(id, client, signal),
    retry: false,
  });
}
