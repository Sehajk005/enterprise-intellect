import { useMutation, useQueryClient } from "@tanstack/react-query";
import { uploadAdminDocument } from "./admin";
import { apiClient, type ApiClient } from "./client";
import type { AdminUploadInput } from "./types";

/** Mutations do not retry, so a 403 or 5xx is never re-sent automatically. */
export function useUploadAdminDocument(client: ApiClient = apiClient) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: AdminUploadInput) => uploadAdminDocument(input, client),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ["admin", "documents"] }),
  });
}
