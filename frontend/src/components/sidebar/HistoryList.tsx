import type { ApiClient } from "@/api/client";
import { DocumentHistory } from "./DocumentHistory";
import { KnowledgeHistory } from "./KnowledgeHistory";

export function HistoryList({
  mode,
  client,
}: {
  mode: "knowledge" | "documents";
  client?: ApiClient;
}) {
  if (mode === "knowledge") return <KnowledgeHistory client={client} />;
  return <DocumentHistory client={client} />;
}
