import {
  useMutation,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { deleteAdminDocument, retryAdminDocument } from "./admin";
import { apiClient, type ApiClient } from "./client";
import { isApiError } from "./errors";
import type { DocumentOut } from "./types";

const listKey = ["admin", "documents"] as const;

/** 404 or 409: the row changed elsewhere, so reload. Network, 5xx and 403 leave the list as it is. */
function refetchIfStale(queryClient: QueryClient, err: unknown) {
  if (isApiError(err) && (err.status === 404 || err.status === 409)) {
    void queryClient.invalidateQueries({ queryKey: listKey });
  }
}

/** Mutations do not retry, so a 403 or 5xx is never re-sent automatically. */
export function useRetryAdminDocument(client: ApiClient = apiClient) {
  const queryClient = useQueryClient();
  return useMutation<DocumentOut, unknown, string>({
    mutationFn: (id) => retryAdminDocument(id, client),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: listKey }),
    onError: (err) => refetchIfStale(queryClient, err),
  });
}

export function useDeleteAdminDocument(client: ApiClient = apiClient) {
  const queryClient = useQueryClient();
  return useMutation<void, unknown, string>({
    mutationFn: (id) => deleteAdminDocument(id, client),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: listKey }),
    onError: (err) => refetchIfStale(queryClient, err),
  });
}
