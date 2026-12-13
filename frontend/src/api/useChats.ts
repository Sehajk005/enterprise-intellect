import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createChat, deleteChat, listChats, renameChat } from "./chats";
import { apiClient, type ApiClient } from "./client";
import { isApiError } from "./errors";
import { documentChatsPollInterval } from "@/lib/myDocuments";
import type { ChatMode, ChatSummary } from "./types";

export const chatsKey = (mode: ChatMode) => ["chats", mode] as const;

export function useChats(mode: ChatMode, client: ApiClient = apiClient) {
  return useQuery({
    queryKey: chatsKey(mode),
    queryFn: ({ signal }) => listChats(mode, client, signal),
    retry: false,
  });
}

export function useCreateChat(client: ApiClient = apiClient) {
  const queryClient = useQueryClient();
  return useMutation<ChatSummary, unknown, void>({
    mutationFn: () => createChat(client),
    onSuccess: (chat) => {
      queryClient.setQueryData<ChatSummary[]>(chatsKey("kb"), (old) => [
        chat,
        ...(old ?? []).filter((c) => c.id !== chat.id),
      ]);
      void queryClient.invalidateQueries({ queryKey: chatsKey("kb") });
    },
  });
}

export function useRenameChat(
  client: ApiClient = apiClient,
  onRenameError?: (id: string, err: unknown) => void,
) {
  const queryClient = useQueryClient();
  return useMutation<
    ChatSummary,
    unknown,
    { id: string; title: string },
    { previous?: ChatSummary[] }
  >({
    mutationFn: ({ id, title }) => renameChat(id, title, client),
    onMutate: async ({ id, title }) => {
      await queryClient.cancelQueries({ queryKey: chatsKey("kb") });
      const previous = queryClient.getQueryData<ChatSummary[]>(chatsKey("kb"));
      queryClient.setQueryData<ChatSummary[]>(chatsKey("kb"), (old) =>
        old?.map((c) => (c.id === id ? { ...c, title } : c)),
      );
      return { previous };
    },
    onError: (err, { id }, context) => {
      // Roll back only the failed row so an overlapping rename keeps its
      // optimistic title.
      const prev = context?.previous?.find((c) => c.id === id);
      if (prev !== undefined) {
        queryClient.setQueryData<ChatSummary[]>(chatsKey("kb"), (old) =>
          old?.map((c) => (c.id === id ? { ...c, title: prev.title } : c)),
        );
      }
      // Hook-level, so it fires for every call, not only the latest mutate().
      onRenameError?.(id, err);
    },
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: chatsKey("kb") }),
  });
}

export function useDeleteChat(client: ApiClient = apiClient) {
  const queryClient = useQueryClient();
  return useMutation<void, unknown, string>({
    mutationFn: (id) => deleteChat(id, client),
    onSuccess: (_void, id) => {
      queryClient.setQueryData<ChatSummary[]>(chatsKey("kb"), (old) =>
        old?.filter((c) => c.id !== id),
      );
      void queryClient.invalidateQueries({ queryKey: chatsKey("kb") });
    },
    onError: (err) => {
      if (isApiError(err) && err.status === 404) {
        void queryClient.invalidateQueries({ queryKey: chatsKey("kb") });
      }
    },
  });
}

/** The My Documents list; polls while any document is pending or processing. */
export function useDocumentChats(client: ApiClient = apiClient) {
  return useQuery({
    queryKey: chatsKey("upload"),
    queryFn: ({ signal }) => listChats("upload", client, signal),
    retry: false,
    refetchInterval: (q) =>
      documentChatsPollInterval(q.state.data, q.state.status === "error"),
  });
}
