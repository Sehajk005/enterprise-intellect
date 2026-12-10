import type { ApiClient } from "@/api/client";
import { NO_CHATS_MESSAGE } from "@/lib/chatHistory";
import { KnowledgeHistory } from "./KnowledgeHistory";

export function HistoryList({
  mode,
  client,
}: {
  mode: "knowledge" | "documents";
  client?: ApiClient;
}) {
  if (mode === "knowledge") return <KnowledgeHistory client={client} />;
  return (
    <section
      aria-label="My Documents chats"
      className="flex-1 overflow-y-auto px-3"
    >
      <ul>
        <li className="px-2 py-2 text-[12.5px] leading-[18px] text-fg-muted">
          {NO_CHATS_MESSAGE}
        </li>
      </ul>
    </section>
  );
}
