import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { listAdminDocuments } from "./admin";
import { apiClient, type ApiClient } from "./client";
import type { AdminDocumentFilters } from "./types";
import { adminDocumentsPollInterval } from "@/lib/adminDocuments";

/** Starts with "admin" so the post-unlock invalidation of ["admin"] refetches it. */
export const adminDocumentsKey = (f: AdminDocumentFilters) =>
  ["admin", "documents", f] as const;

/** Polls every 2 s only while a listed row is pending or processing (FR-2.5-06). */
export function useAdminDocuments(
  filters: AdminDocumentFilters,
  client: ApiClient = apiClient,
) {
  return useQuery({
    queryKey: adminDocumentsKey(filters),
    queryFn: ({ signal }) => listAdminDocuments(filters, client, signal),
    placeholderData: keepPreviousData,
    retry: false,
    refetchInterval: (query) =>
      adminDocumentsPollInterval(
        query.state.data,
        query.state.status === "error",
      ),
  });
}
