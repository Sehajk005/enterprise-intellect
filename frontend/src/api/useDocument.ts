import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { documentPollInterval } from "@/lib/myDocuments";
import {
  deletePersonalDocument,
  getPersonalDocument,
  retryPersonalDocument,
} from "./documents";
import { apiClient, type ApiClient } from "./client";
import { isApiError } from "./errors";
import { chatKey } from "./useChat";
import { chatsKey } from "./useChats";
import type { DocumentOut } from "./types";

export const documentKey = (id: string) => ["document", id] as const;

/** One personal document; polls every 2 s while pending or processing. */
export function useDocument(id: string | null, client: ApiClient = apiClient) {
  return useQuery({
    queryKey: documentKey(id ?? ""),
    enabled: id !== null,
    retry: false,
    queryFn: ({ signal }) => getPersonalDocument(id as string, client, signal),
    refetchInterval: (q) =>
      documentPollInterval(q.state.data, q.state.status === "error"),
  });
}

export function useRetryPersonalDocument(client: ApiClient = apiClient) {
  const queryClient = useQueryClient();
  return useMutation<DocumentOut, unknown, string>({
    mutationFn: (id) => retryPersonalDocument(id, client),
    onSuccess: (out, id) => {
      queryClient.setQueryData(documentKey(id), out);
      void queryClient.invalidateQueries({ queryKey: documentKey(id) });
      void queryClient.invalidateQueries({ queryKey: chatsKey("upload") });
    },
    onError: (err, id) => {
      if (isApiError(err) && (err.status === 404 || err.status === 409)) {
        void queryClient.invalidateQueries({ queryKey: documentKey(id) });
      }
    },
  });
}

export function useDeletePersonalDocument(client: ApiClient = apiClient) {
  const queryClient = useQueryClient();
  const settle = ({
    documentId,
    chatId,
  }: {
    documentId: string;
    chatId: string;
  }) => {
    queryClient.removeQueries({ queryKey: documentKey(documentId) });
    void queryClient.invalidateQueries({ queryKey: chatKey(chatId) });
    void queryClient.invalidateQueries({ queryKey: chatsKey("upload") });
  };
  return useMutation<void, unknown, { documentId: string; chatId: string }>({
    mutationFn: ({ documentId }) => deletePersonalDocument(documentId, client),
    onSuccess: (_void, vars) => settle(vars),
    onError: (err, vars) => {
      if (isApiError(err) && err.status === 404) settle(vars);
    },
  });
}
