import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { documentPollInterval } from "@/lib/myDocuments";
import {
  deletePersonalDocument,
  generateKeyPoints,
  generateSummary,
  getPersonalDocument,
  retryPersonalDocument,
} from "./documents";
import { apiClient, type ApiClient } from "./client";
import { isApiError } from "./errors";
import { chatKey } from "./useChat";
import { chatsKey } from "./useChats";
import type { ChatDetail, DocumentDetailOut, DocumentOut } from "./types";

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
    // Read-only at once: the panel unmounts before the document query is removed.
    queryClient.setQueryData<ChatDetail>(
      chatKey(chatId),
      (old) => old && { ...old, document_id: null, document_status: null },
    );
    // Not removed: removing a query an observer still holds makes that observer refetch it (404).
    // With the panel gone it has no observers and is garbage collected.
    void queryClient.cancelQueries({ queryKey: documentKey(documentId) });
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

type GeneratedField = "summary" | "key_points";

/**
 * POST a generate call (summary or key points). On success the result replaces only its own
 * field in this document's query, so two parallel successes never overwrite each other. A 404
 * refetches the document and chat, a 409 the document (specs 4.4.3).
 */
function useGenerate<F extends GeneratedField>(
  field: F,
  documentId: string,
  chatId: string,
  send: (regenerate: boolean) => Promise<NonNullable<DocumentDetailOut[F]>>,
) {
  const queryClient = useQueryClient();
  return useMutation<
    NonNullable<DocumentDetailOut[F]>,
    unknown,
    { regenerate: boolean }
  >({
    mutationFn: ({ regenerate }) => send(regenerate),
    onSuccess: (out) => {
      queryClient.setQueryData<DocumentDetailOut>(
        documentKey(documentId),
        (old) => (old ? { ...old, [field]: out } : old),
      );
    },
    onError: (err) => {
      if (!isApiError(err)) return;
      if (err.status === 404) {
        void queryClient.invalidateQueries({
          queryKey: documentKey(documentId),
        });
        void queryClient.invalidateQueries({ queryKey: chatKey(chatId) });
      } else if (err.status === 409) {
        void queryClient.invalidateQueries({
          queryKey: documentKey(documentId),
        });
      }
    },
  });
}

export function useGenerateSummary(
  documentId: string,
  chatId: string,
  client: ApiClient = apiClient,
) {
  return useGenerate("summary", documentId, chatId, (regenerate) =>
    generateSummary(documentId, regenerate, client),
  );
}

export function useGenerateKeyPoints(
  documentId: string,
  chatId: string,
  client: ApiClient = apiClient,
) {
  return useGenerate("key_points", documentId, chatId, (regenerate) =>
    generateKeyPoints(documentId, regenerate, client),
  );
}
